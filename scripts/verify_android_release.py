"""Check an already signed distribution APK against the operator's release certificate."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess


def validate_manifest(tree):
    if not re.search(r"^\s*E: application\b", tree, re.MULTILINE):
        raise ValueError("Missing application manifest")
    for line in tree.splitlines():
        if re.search(r"A: android:(?:debuggable|testOnly)\b", line):
            if not re.search(r"=\(type 0x12\)0x0+\s*$", line):
                raise ValueError("Debug or test-only application")


def validate(badging, certificates, fingerprint, version, version_code):
    fields = dict(re.findall(r"(\w+)='([^']*)'", badging.split("\n", 1)[0]))
    if (not badging.startswith("package: ") or fields.get("name") != "com.codinglossy.prismtrader"
            or fields.get("versionName") != version or fields.get("versionCode") != str(version_code)
            or version_code < 1 or "application-debuggable" in badging or "application-testOnly" in badging):
        raise ValueError("Unexpected application ID, version, debug or test flags")
    expected = fingerprint.replace(":", "").lower()
    actual = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([a-fA-F0-9]+)\s*$",
                        certificates, re.MULTILINE)
    if (not re.fullmatch("[0-9a-f]{64}", expected) or len(actual) != 1
            or actual[0].lower() != expected):
        raise ValueError("Expected a single matching release certificate")
    if re.search(r"CN\s*=\s*(Android Debug|Prism Preview)", certificates, re.I):
        raise ValueError("Preview or debug signing certificate")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--build-tools", required=True, type=Path)
    parser.add_argument("--certificate-sha256", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--version-code", type=int, required=True)
    args = parser.parse_args()
    apk = args.apk.resolve(strict=True)
    if apk.suffix.lower() != ".apk":
        parser.error("expected an APK")
    tools = args.build_tools.resolve(strict=True)
    signer = (["java", "-jar", tools / "lib/apksigner.jar"] if os.name == "nt"
              else [tools / "apksigner"])
    aapt = tools / ("aapt.exe" if os.name == "nt" else "aapt")
    certs = subprocess.check_output([*signer, "verify", "--print-certs", apk],
                                    encoding="utf8", errors="replace")
    info = subprocess.check_output([aapt, "dump", "badging", apk], encoding="utf8", errors="replace")
    validate_manifest(subprocess.check_output([aapt, "dump", "xmltree", apk, "AndroidManifest.xml"],
                                              encoding="utf8", errors="replace"))
    validate(info, certs, args.certificate_sha256, args.version, args.version_code)
    with apk.open("rb") as file:
        print("Verified APK SHA-256", hashlib.file_digest(file, "sha256").hexdigest())


if __name__ == "__main__":
    main()
