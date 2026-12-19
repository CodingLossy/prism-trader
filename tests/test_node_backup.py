import hashlib
import json
import os
import sqlite3
from contextlib import closing
from zipfile import ZipFile

import pytest

from prism_trader.mobile_accounts import Accounts
from scripts.node_backup import ACCOUNTS, MANIFEST, backup, pull, restore


def test_encrypted_cli_round_trip_and_fail_closed(tmp_path, monkeypatch):
    from scripts import node_backup as cli

    def invoke(path, *args):
        monkeypatch.setattr(cli.sys, "argv", ["backup", str(path), *map(str, args)])
        cli.main()

    root = tmp_path / "source"
    (root / "state").mkdir(parents=True)
    Accounts(root / ACCOUNTS).invite("private-person")
    key = tmp_path / "recovery.key"
    other = tmp_path / "other.key"
    archive = tmp_path / "saved.prism-node.enc"
    target = tmp_path / "restored"
    invoke(key, "--init-key")
    invoke(other, "--init-key")
    with pytest.raises(FileExistsError):
        invoke(key, "--init-key")
    with pytest.raises(SystemExit):
        invoke(archive, "--backup", root)
    assert not archive.exists()
    invoke(archive, "--backup", root, "--key-file", key)
    raw = archive.read_bytes()
    assert raw.startswith(cli.HEADER) and b"private-person" not in raw and key.read_bytes() not in raw
    invoke(archive, "--verify", "--key-file", key)
    with pytest.raises(ValueError):
        invoke(archive, "--restore", target, "--key-file", other)
    archive.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(ValueError):
        invoke(archive, "--restore", target, "--key-file", key)
    assert not target.exists()
    archive.write_bytes(raw)
    invoke(archive, "--restore", target, "--key-file", key)
    with Accounts(target / ACCOUNTS).transaction() as db:
        assert db.execute("SELECT name FROM accounts").fetchone()[0] == "private-person"
    with pytest.raises(FileExistsError):
        invoke(archive, "--backup", root, "--key-file", key)
    assert archive.read_bytes() == raw


def test_node_round_trip(tmp_path):
    root = tmp_path / "node"
    (root / "state").mkdir(parents=True)
    accounts = Accounts(root / ACCOUNTS)
    auth = accounts.exchange(("Pair " + accounts.invite("sample")).encode(), "private-phone")
    invite = ("Pair " + accounts.invite("sample")).encode()
    header = ("Bearer " + auth["session"]).encode()
    assert accounts.authorized(header)
    (root / "state/secret.key").write_text("private")
    record = "app/results/agent/US-2026-01-05.json"
    (root / record).parent.mkdir(parents=True)
    (root / record).write_bytes(b'{"market":"US"}\n')
    ledger = "app/data/agent-paper/US.sqlite"
    (root / ledger).parent.mkdir(parents=True)
    archive = tmp_path / "test.prism-node.zip"
    with closing(sqlite3.connect(root / ledger)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("CREATE TABLE signals(day); CREATE TABLE ledger(day); INSERT INTO ledger VALUES(42)")
        assert backup(root, archive) == 3
    with ZipFile(archive) as z:
        assert set(z.namelist()) == {MANIFEST, "accounts.json", record, ledger}
        assert json.loads(z.read("accounts.json")) == [[auth["account_id"], "sample"]]
    target = tmp_path / "new"
    assert restore(archive) == restore(archive, target) == 3
    other = Accounts(target / ACCOUNTS)
    assert not other.authorized(header)
    assert other.exchange(invite, "other") is None
    assert accounts.authorized(header)
    new = other.exchange(("Pair " + other.invite("sample")).encode(), "other")
    assert new["account_id"] == auth["account_id"]
    assert (target / record).read_bytes() == (root / record).read_bytes()
    with closing(sqlite3.connect(target / ledger)) as db:
        assert db.execute("SELECT day FROM ledger").fetchone() == (42,)
    if os.name == "posix":
        assert archive.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        restore(archive, target)
    with pytest.raises(FileExistsError):
        backup(root, archive)


@pytest.mark.parametrize("name", ["../escape", "app/.env", "accounts.json", "app/data/agent-us.sqlite"])
def test_reject_bad_archive(tmp_path, name):
    archive = tmp_path / "bad.prism-node.zip"
    entries = {"accounts.json": b"[]", name: b"broken"}
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in entries.items()}
    if name == "accounts.json":
        hashes[name] = "wrong"
    with ZipFile(archive, "w") as z:
        for key, data in entries.items():
            z.writestr(key, data)
        z.writestr(MANIFEST, json.dumps(hashes))
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        restore(archive, tmp_path / "new")
    assert not (tmp_path / "new").exists()
    assert not (tmp_path / "escape").exists()


def test_pull_stages_and_verifies(tmp_path, monkeypatch):
    node = tmp_path / "node"
    (node / "state").mkdir(parents=True)
    Accounts(node / ACCOUNTS)
    remote = tmp_path / "remote.zip"
    backup(node, remote)
    local = tmp_path / "local.prism-node.zip"

    def ssh(args, **options):
        assert args[-2] == "example-node"
        assert "-oStrictHostKeyChecking=yes" in args
        options["stdout"].write(remote.read_bytes())

    monkeypatch.setattr("scripts.node_backup.subprocess.run", ssh)
    assert pull("example-node", local) == 1
    with pytest.raises(ValueError):
        pull("-invalid", local)
    with pytest.raises(FileExistsError):
        pull("example-node", local)
