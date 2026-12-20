"""Check an already signed distribution APK against the operator's release certificate."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess


def validate_manifest(tree, *, previous=False):
    apps = re.findall(r"^ *E: application(?: |$)[^\n]*\n((?: +A: [^\n]*\n)*)",
                      tree + "\n", re.MULTILINE)
    if len(apps) != 1:
        raise ValueError("Expected one application manifest")
    if not previous and not re.search(
            r"^ +A: android:allowBackup\(0x01010280\)=\(type 0x12\)0x0+\s*$", apps[0], re.MULTILINE):
        raise ValueError("Candidate must explicitly disable Android backup")
    if "android:versionCodeMajor" in tree:
        raise ValueError("Extended version codes are unsupported")
    for line in tree.splitlines():
        if re.search(r"A: android:(?:debuggable|testOnly)\b", line):
            if not re.search(r"=\(type 0x12\)0x0+\s*$", line):
                raise ValueError("Debug or test-only application")


def validate(badging, certificates, fingerprint, version=None, version_code=None):
    fields = dict(re.findall(r"(\w+)='([^']*)'", badging.split("\n", 1)[0]))
    code = fields.get("versionCode", "")
    if (not badging.startswith("package: ") or fields.get("name") != "com.codinglossy.prismtrader"
            or not fields.get("versionName") or not re.fullmatch("[1-9][0-9]*", code)
            or (version is not None and fields["versionName"] != version)
            or (version_code is not None and code != str(version_code))
            or "application-debuggable" in badging or "application-testOnly" in badging):
        raise ValueError("Unexpected application ID, version, debug or test flags")
    expected = fingerprint.replace(":", "").lower()
    # Build Tools 37 labels the signer by signature scheme instead of number.
    lines = [line for line in certificates.splitlines() if "certificate SHA-256 digest:" in line]
    if (not re.fullmatch("[0-9a-f]{64}", expected) or len(lines) != 1
            or not re.fullmatch(r"(?:Signer #1|V2 Signer:|V3\.0 Signer:) certificate SHA-256 digest: " + expected,
                                lines[0].strip(), re.IGNORECASE)):
        raise ValueError("Expected a single matching release certificate")
    if re.search(r"CN\s*=\s*(Android Debug|Prism Preview)", certificates, re.I):
        raise ValueError("Preview or debug signing certificate")
    return int(code)


def inspect_apk(apk, tools, fingerprint, *, previous=False, version=None, version_code=None):
    apk = apk.resolve(strict=True)
    if apk.suffix.lower() != ".apk" or not apk.is_file():
        raise ValueError("expected an APK")
    signer = (["java", "-jar", tools / "lib/apksigner.jar"] if os.name == "nt"
              else [tools / "apksigner"])
    aapt = tools / ("aapt.exe" if os.name == "nt" else "aapt")
    certs = subprocess.check_output([*signer, "verify", "--print-certs", apk],
                                    encoding="utf8", errors="replace")
    info = subprocess.check_output([aapt, "dump", "badging", apk], encoding="utf8", errors="replace")
    validate_manifest(subprocess.check_output([aapt, "dump", "xmltree", apk, "AndroidManifest.xml"],
                                              encoding="utf8", errors="replace"), previous=previous)
    code = validate(info, certs, fingerprint, version, version_code)
    with apk.open("rb") as file:
        return code, hashlib.file_digest(file, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--previous-apk", type=Path, help="check upgrade from an archived release")
    parser.add_argument("--build-tools", required=True, type=Path)
    parser.add_argument("--certificate-sha256", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--version-code", type=int, required=True)
    args = parser.parse_args()
    try:
        tools = args.build_tools.resolve(strict=True)
        code, digest = inspect_apk(args.apk, tools, args.certificate_sha256,
                                   version=args.version, version_code=args.version_code)
        if args.previous_apk:
            old, prior_digest = inspect_apk(args.previous_apk, tools, args.certificate_sha256, previous=True)
            if code <= old:
                parser.error("candidate versionCode must increase")
            print(f"Upgrade {old} -> {code}, previous APK SHA-256 {prior_digest}")
        print("Verified APK SHA-256", digest)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
