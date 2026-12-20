"""Check tracked paths and release archives without printing private values."""

import re
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

PRIVATE_SUFFIXES = (".key", ".pem", ".p8", ".p12", ".pfx", ".jks", ".keystore", ".mobileprovision",
                    ".duckdb", ".duckdb.wal", ".apk", ".ipa", ".prism.json",
                    ".prism-node.zip", ".prism-node.enc")
RETIRED = {"coast-bg.jpg", "caveat-latin.woff2"}
MAX_MEMBER = 32 * 1024 * 1024


def excluded(name):
    path = PurePosixPath(name.lower().replace("\\", "/"))
    file = path.name
    return (path.is_absolute() or bool(PureWindowsPath(name).drive) or ".." in path.parts
            or str(path).startswith(("data/", "results/", "logs/"))
            or file in {"agent-us.toml", "agent-hk.toml", "key.properties", "keystore.properties"}
            or file in RETIRED or file in {"watch.toml", "watch.toml.tmp", ".env"}
            or (file.startswith("prism-journal-backup") and file.endswith(".json"))
            or (file.startswith(".env.") and file != ".env.example")
            or file.endswith(PRIVATE_SUFFIXES) or ".sqlite" in file)


def check_content(name, raw):
    if Path(name).suffix.lower() == ".json" and b"prism.journal.backup.v1" in raw:
        raise SystemExit(f"Journal backup in {name}")
    if re.search(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", raw):
        raise SystemExit(f"Private key marker in {name}")
    if re.search(rb"(?m)^\s*(?:export[ \t]+)?(?:LONGBRIDGE_(?:PAPER_)?(?:APP_KEY|APP_SECRET|ACCESS_TOKEN)|"
                 rb"PRISM_(?:DAILY_KEY|MOBILE_TOKEN|WECOM_WEBHOOK|SERVERCHAN_KEY|PUSHPLUS_TOKEN)|"
                 rb"FRED_API_KEY|RESEND_(?:API_)?KEY|AUTH_SECRET|CLOUDFLARE_API_TOKEN|TUNNEL_TOKEN)"
                 rb"[ \t]*=[ \t]*['\"]?(?:[A-Za-z0-9_-]{16,}|https?://\S+)", raw):
        raise SystemExit(f"Check credential assignment in {name}")


def archive_files(path):
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as wheel:
            for item in wheel.infolist():
                if excluded(item.filename) or stat.S_ISLNK(item.external_attr >> 16) or item.file_size > MAX_MEMBER:
                    raise SystemExit(f"Unexpected release file: {item.filename}")
                if not item.is_dir():
                    yield item.filename, wheel.read(item)
    else:
        prefix = path.name.removesuffix(".tar.gz") + "/"
        with tarfile.open(path) as source:
            for item in source:
                if excluded(item.name) or item.size > MAX_MEMBER:
                    raise SystemExit(f"Unexpected release file: {item.name}")
                if item.isdir():
                    continue
                if not item.isfile() or not item.name.startswith(prefix):
                    raise SystemExit(f"Unexpected release file: {item.name}")
                with source.extractfile(item) as stream:
                    yield item.name[len(prefix):], stream.read()


def check_archive(path):
    wheel = path.suffix == ".whl"
    licenses = "-".join(path.name.split("-")[:2]) + ".dist-info/licenses/" if wheel else ""
    package = "prism_trader/" if wheel else "src/prism_trader/"
    root = Path(__file__).resolve().parents[1]
    required = {licenses + file: root / file for file in ("LICENSE", "THIRD_PARTY.md")}
    for file in ("dashboard/static/assets/prism.png", "mobile_desk.html"):
        required[package + file] = root / "src/prism_trader" / file
    seen = set()
    for name, raw in archive_files(path):
        canonical = PurePosixPath(name.replace("\\", "/")).as_posix()
        if not name or name != canonical or excluded(name) or name.casefold() in seen:
            raise SystemExit(f"Unexpected release file: {name}")
        seen.add(name.casefold())
        if name in required:
            if not raw.strip() or raw != required.pop(name).read_bytes():
                raise SystemExit(f"Release content mismatch: {name}")
        check_content(name, raw)
    if required:
        raise SystemExit(f"Missing {', '.join(required)} in {path.name}")


def main():
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, tracked):
        if excluded(name):
            raise SystemExit(f"Private or retired file is tracked: {name}")
        path = Path(name)
        if path.suffix.lower() in {".png", ".jpg", ".woff2"}:
            continue
        raw = path.read_bytes()
        check_content(name, raw)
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
