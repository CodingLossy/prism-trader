"""Build inert APK fixtures using an installed Android SDK. Never installs an app."""
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import pytest


@pytest.mark.skipif(not os.environ.get("ANDROID_HOME"), reason="Android SDK required")
def test_signed_upgrade(tmp_path):
    with tempfile.TemporaryDirectory(dir=tmp_path) as scratch:
        exercise_upgrade(Path(scratch))


def exercise_upgrade(tmp_path):
    sdk = Path(os.environ["ANDROID_HOME"])
    tools = max((d for d in (sdk / "build-tools").iterdir() if d.name.replace(".", "").isdigit()
                 and (d / "lib/apksigner.jar").is_file()), key=lambda d: tuple(map(int, d.name.split("."))))
    platform = max((p for p in (sdk / "platforms").glob("android-*/android.jar")
                    if p.parent.name[8:].isdigit()), key=lambda p: int(p.parent.name[8:]))
    env = dict(os.environ, FIXTURE_PASSWORD=secrets.token_hex(20))

    def run(*args):
        return subprocess.check_output(args, cwd=tmp_path, env=env, timeout=60)

    for key in ("original", "different"):
        run("keytool", "-genkeypair", "-storetype", "PKCS12", "-keystore", key + ".p12",
            "-alias", "fixture", "-storepass:env", "FIXTURE_PASSWORD", "-keyalg", "RSA",
            "-dname", "CN=Offline Fixture", "-validity", "2")
    der = run("keytool", "-exportcert", "-keystore", "original.p12", "-alias", "fixture",
              "-storepass:env", "FIXTURE_PASSWORD")
    digest = hashlib.sha256(der).hexdigest()

    def build(name, code, key="original", backup="false"):
        manifest = tmp_path / "AndroidManifest.xml"
        manifest.write_text(f"""<manifest xmlns:android="http://schemas.android.com/apk/res/android"
            package="com.codinglossy.prismtrader" android:versionCode="{code}" android:versionName="1.0">
            <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="34"/>
            <application android:hasCode="false" android:allowBackup="{backup}"/>
            </manifest>""", encoding="utf8")
        apk = tmp_path / (name + ".apk")
        run(tools / ("aapt2.exe" if os.name == "nt" else "aapt2"), "link", "-I", platform,
            "--manifest", manifest, "-o", name + "-unsigned.apk")
        run("java", "-jar", tools / "lib/apksigner.jar", "sign", "--ks", key + ".p12",
            "--ks-pass", "env:FIXTURE_PASSWORD", "--out", apk, name + "-unsigned.apk")
        return apk

    def verify(candidate, code, previous, error=None):
        result = subprocess.run([sys.executable, "scripts/verify_android_release.py", candidate,
                                 "--build-tools", tools, "--certificate-sha256", digest,
                                 "--version", "1.0", "--version-code", str(code), "--previous-apk", previous],
                                capture_output=True, text=True, timeout=60)
        if error:
            assert result.returncode != 0 and error in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr
            assert "Upgrade 41 -> 42" in result.stdout
            for path in (candidate, previous):
                assert hashlib.sha256(path.read_bytes()).hexdigest() in result.stdout

    old = build("old", 41)
    new = build("new", 42)
    verify(new, 42, old)
    verify(old, 41, new, "must increase")
    verify(new, 42, new, "must increase")
    verify(new, 42, build("other", 41, "different"), "matching release certificate")
    verify(build("unsafe", 42, backup="true"), 42, old, "disable Android backup")
