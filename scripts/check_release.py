"""Check tracked paths and release archives without printing private values."""

import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

PRIVATE_SUFFIXES = (".key", ".pem", ".p8", ".p12", ".pfx", ".jks", ".keystore", ".mobileprovision",
                    ".duckdb", ".duckdb.wal", ".apk", ".ipa", ".prism.json")
RETIRED = {"coast-bg.jpg", "caveat-latin.woff2"}


def excluded(name):
    path = PurePosixPath(name.lower())
    file = path.name
    return (str(path).startswith(("data/", "results/", "logs/"))
            or file in RETIRED or file in {"watch.toml", "watch.toml.tmp", ".env"}
            or (file.startswith("prism-journal-backup") and file.endswith(".json"))
            or (file.startswith(".env.") and file != ".env.example")
            or file.endswith(PRIVATE_SUFFIXES) or ".sqlite" in file)


def check_archive(path):
    if path.name.endswith(".whl"):
        with zipfile.ZipFile(path) as wheel:
            names = wheel.namelist()
    else:
        with tarfile.open(path) as source:
            names = [item.name.partition("/")[2] for item in source if item.isfile()]
    for name in names:
        if excluded(name):
            raise SystemExit(f"Unexpected release file: {name}")
    for suffix in ("LICENSE", "THIRD_PARTY.md", "dashboard/static/assets/prism.png", "mobile_desk.html"):
        if not any(name.endswith(suffix) for name in names):
            raise SystemExit(f"Missing {suffix} in {path.name}")


def main():
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, tracked):
        if excluded(name):
            raise SystemExit(f"Private or retired file is tracked: {name}")
        path = Path(name)
        if path.suffix.lower() in {".png", ".jpg", ".woff2"}:
            continue
        raw = path.read_bytes()
        if path.suffix.lower() == ".json" and b"prism.journal.backup.v1" in raw:
            raise SystemExit(f"Journal backup in {name}")
        if re.search(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", raw):
            raise SystemExit(f"Private key marker in {name}")
        if re.search(rb"(?m)^\s*(?:LONGBRIDGE_(?:PAPER_)?(?:APP_KEY|APP_SECRET|ACCESS_TOKEN)|"
                     rb"PRISM_(?:MOBILE_TOKEN|WECOM_WEBHOOK|SERVERCHAN_KEY|PUSHPLUS_TOKEN)|FRED_API_KEY)"
                     rb"[ \t]*=[ \t]*['\"]?(?:[A-Za-z0-9_-]{16,}|https?://\S+)", raw):
            raise SystemExit(f"Check credential assignment in {name}")
    if len(sys.argv) > 1:
        out = Path(sys.argv[1])
        for pattern in ("*.whl", "*.tar.gz"):
            archives = list(out.glob(pattern))
            if len(archives) != 1:
                raise SystemExit(f"Expected one {pattern} in {out}")
            check_archive(archives[0])
    print("Release file checks passed")


if __name__ == "__main__":
    main()
