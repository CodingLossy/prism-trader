"""Private node snapshots. Run from the project environment, with research writers paused."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from zipfile import ZipFile

from prism_trader.mobile_accounts import ACCOUNT, Accounts


ACCOUNTS = "state/accounts.sqlite"
DATABASES = ("app/data/agent-us.sqlite", "app/data/agent-hk.sqlite",
             "app/data/agent-paper/US.sqlite", "app/data/agent-paper/HK.sqlite")
DECISION = re.compile(r"app/results/agent/(US|HK)-[0-9]{4}-[0-9]{2}-[0-9]{2}\.json")
MANIFEST = "prism-node-v1.json"
LIMIT = 512 * 1024 * 1024
HEADER = b"prism-node-aes256gcm-v1\n"
MAX_ARCHIVE = LIMIT + 16 * 1024 * 1024


def source(root, name):
    path = root / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError("linked source")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("expected a regular private file")
    return path


def readonly(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def collect(root, scratch):
    with readonly(source(root, ACCOUNTS)) as db:
        rows = db.execute("SELECT id,name FROM accounts ORDER BY id").fetchall()
    yield "accounts.json", json.dumps(rows).encode()
    for name in DATABASES:
        path = source(root, name)
        if path.exists():
            copy = scratch / path.name
            with readonly(path) as db, closing(sqlite3.connect(copy)) as dest:
                db.backup(dest)
            if copy.stat().st_size > LIMIT:
                raise ValueError("database too large")
            yield name, copy.read_bytes()
    folder = root / "app/results/agent"
    if folder.resolve() != folder:
        raise ValueError("linked decision directory")
    for item in sorted(folder.glob("*.json")):
        name = item.relative_to(root).as_posix()
        if DECISION.fullmatch(name):
            path = source(root, name)
            if path.stat().st_size > LIMIT:
                raise ValueError("decision too large")
            yield name, path.read_bytes()


def unpack(archive, stage):
    with ZipFile(archive) as z:
        names = z.namelist()
        if (len(names) != len(set(names)) or MANIFEST not in names or "accounts.json" not in names
                or sum(i.file_size for i in z.infolist()) > LIMIT):
            raise ValueError("invalid snapshot")
        hashes = json.loads(z.read(MANIFEST))
        if not isinstance(hashes, dict) or set(hashes) != set(names) - {MANIFEST}:
            raise ValueError("invalid inventory")
        for name, digest in hashes.items():
            if name not in (*DATABASES, "accounts.json") and not DECISION.fullmatch(name):
                raise ValueError("unexpected file")
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("checksum mismatch")
            path = stage / (ACCOUNTS if name == "accounts.json" else name)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if name == "accounts.json":
                rows = json.loads(data)
                if not isinstance(rows, list):
                    raise ValueError("invalid account list")
                with Accounts(path).transaction() as db:
                    for uid, label in rows:
                        if not re.fullmatch("[0-9a-f]{32}", uid) or not ACCOUNT.fullmatch(label):
                            raise ValueError("invalid account")
                        db.execute("INSERT INTO accounts(id,name) VALUES (?,?)", (uid, label))
            else:
                with open_private(path) as out:
                    out.write(data)
                if name in DATABASES:
                    with readonly(path) as db:
                        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                            raise ValueError("invalid database")
                        required = ("signals", "ledger") if "agent-paper" in name else ("runs", "deliveries")
                        for table in required:
                            db.execute(f"SELECT 1 FROM {table} LIMIT 1")
                elif not isinstance(json.loads(data), dict):
                    raise ValueError("invalid decision")
    return len(hashes)


def open_private(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def publish(candidate, archive):
    if os.name == "nt":
        candidate.rename(archive)  # Windows rename refuses an existing destination.
    else:
        os.link(candidate, archive)


def backup(root, archive):
    if sys.platform != "linux" or not (root / "app").is_dir():
        return snapshot(root, archive)
    import fcntl
    fd = os.open(root / "app", os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return snapshot(root, archive)
    finally:
        os.close(fd)


def snapshot(root, archive):
    with tempfile.TemporaryDirectory(dir=archive.parent) as tmp:
        scratch = Path(tmp)
        candidate = scratch / "snapshot"
        hashes = {}
        total = 0
        with open_private(candidate) as out, ZipFile(out, "w") as z:
            for name, data in collect(root.resolve(), scratch):
                total += len(data)
                if total > LIMIT:
                    raise ValueError("snapshot exceeds size limit")
                hashes[name] = hashlib.sha256(data).hexdigest()
                z.writestr(name, data)
            z.writestr(MANIFEST, json.dumps(hashes))
        count = unpack(candidate, scratch / "check")
        publish(candidate, archive)
        return count


def pull(host, archive):
    """Run this script on a managed node over SSH. No remote script installation."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", host):
        raise ValueError("expected SSH alias")
    command = ("cd /home/container/prism/app && "
               "runuser -u ubuntu -- .venv/bin/python - --stream")
    with tempfile.TemporaryDirectory(dir=archive.parent) as tmp:
        candidate = Path(tmp) / "download"
        with open_private(candidate) as out:
            subprocess.run(["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                            "-oForwardAgent=no", host, command], input=Path(__file__).read_bytes(),
                           stdout=out, check=True, timeout=300)
        count = restore(candidate)
        publish(candidate, archive)
        return count


def restore(archive, target=None):
    if target is not None and (target.exists() or target.is_symlink()):
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent if target else None) as tmp:
        stage = Path(tmp) / "node"
        stage.mkdir(mode=0o700)
        count = unpack(archive, stage)
        if target is not None:
            stage.rename(target)
        return count


def create_key(path):
    if path.suffix != ".key":
        raise ValueError("use a new .key file")
    with open_private(path) as out:
        out.write(os.urandom(32))


def load_cipher(path, expected_hash=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if path.is_symlink() or not path.is_file() or path.stat().st_size != 32:
        raise ValueError("expected a private 32-byte key file")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError("key file must be private (0600)")
    key = path.read_bytes()
    if len(key) != 32 or (expected_hash is not None and hashlib.sha256(key).hexdigest() != expected_hash.lower()):
        raise ValueError("unexpected recovery key")
    return AESGCM(key)


def decrypt(path, cipher):
    from cryptography.exceptions import InvalidTag

    with path.open("rb") as src:
        if src.read(len(HEADER)) != HEADER:
            raise ValueError("invalid encrypted backup header")
        nonce = src.read(12)
        data = src.read(MAX_ARCHIVE + 17)
    if len(nonce) != 12 or not 16 <= len(data) <= MAX_ARCHIVE + 16:
        raise ValueError("invalid encrypted backup length")
    try:
        return io.BytesIO(cipher.decrypt(nonce, data, HEADER))
    except InvalidTag:
        raise ValueError("wrong recovery key or damaged encrypted backup") from None


def encrypted_backup(archive, key, produce, expected_hash=None):
    cipher = load_cipher(key, expected_hash)
    with tempfile.TemporaryDirectory(dir=archive.parent) as tmp, tempfile.TemporaryDirectory() as scratch:
        plain = Path(scratch) / "snapshot"
        candidate = Path(tmp) / "encrypted"
        produce(plain)
        if plain.stat().st_size > MAX_ARCHIVE:
            raise ValueError("archive too large")
        nonce = os.urandom(12)
        with open_private(candidate) as out:
            out.write(HEADER + nonce)
            out.write(cipher.encrypt(nonce, plain.read_bytes(), HEADER))
        with decrypt(candidate, cipher) as verified:
            count = restore(verified)
        publish(candidate, archive)
        return count


def main():
    if sys.argv[1:] == ["--stream"]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot"
            backup(Path.cwd().parent, path)
            with path.open("rb") as src:
                while chunk := src.read(1024 * 1024):
                    sys.stdout.buffer.write(chunk)
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--scheduled-key-hash", help="require the recovery key verified at registration")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init-key", action="store_true")
    mode.add_argument("--backup", type=Path, metavar="NODE")
    mode.add_argument("--pull", metavar="SSH_ALIAS")
    mode.add_argument("--restore", type=Path, metavar="NEW_DIR")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.scheduled_key_hash is not None:
        if not args.key_file or not (args.verify or args.pull):
            parser.error("scheduled key check requires an encrypted pull or verification")
        if (args.key_file.resolve().is_relative_to(args.archive.parent.resolve())
                or args.key_file.stat().st_nlink != 1):
            parser.error("keep a separate recovery key outside the backup directory")
    if args.init_key:
        if args.key_file:
            parser.error("--init-key takes a new .key path only")
        create_key(args.archive)
        return
    if args.archive.name.endswith(".prism-node.enc") != bool(args.key_file):
        parser.error("encrypted archives require both .prism-node.enc and --key-file")
    if args.pull or args.backup:
        def produce(path):
            return pull(args.pull, path) if args.pull else backup(args.backup, path)
        count = (encrypted_backup(args.archive, args.key_file, produce, args.scheduled_key_hash)
                 if args.key_file else produce(args.archive))
    elif args.key_file:
        with decrypt(args.archive, load_cipher(args.key_file, args.scheduled_key_hash)) as verified:
            count = restore(verified, args.restore)
    else:
        count = restore(args.archive, args.restore)
    print(f"OK · {count} entries verified")


if __name__ == "__main__":
    main()
