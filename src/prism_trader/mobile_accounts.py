"""Persistent, operator-issued accounts for the private mobile service."""
import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

INVITE_TTL = 300
SESSION_TTL = 12 * 3600
ACCOUNT = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
DEVICE_ID = re.compile(r"[0-9a-f]{32}")
INVITE = re.compile(rb"Pair pt2_[A-Za-z0-9_-]{32}")
BEARER = re.compile(rb"Bearer [A-Za-z0-9_-]{43}")


def digest(value):
    return hashlib.sha256(value).digest()


class Accounts:
    def __init__(self, path, clock=time.time):
        self.path = Path(path).expanduser().absolute()
        self.clock = clock
        if self.path.is_symlink():
            raise ValueError("account database must not be a symlink")
        fd = os.open(self.path, os.O_CREAT | os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & 0o077):
                raise ValueError("account database must be a private regular file (0600)")
        finally:
            os.close(fd)
        with self.transaction() as db:
            for statement in (
                """CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE)""",
                """CREATE TABLE IF NOT EXISTS invitations (
                    digest BLOB PRIMARY KEY, account_id TEXT NOT NULL,
                    expires INTEGER NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, account_id TEXT NOT NULL, name TEXT NOT NULL,
                    digest BLOB NOT NULL UNIQUE, created INTEGER NOT NULL,
                    expires INTEGER NOT NULL)""",
                "CREATE INDEX IF NOT EXISTS devices_account ON devices(account_id)",
            ):
                db.execute(statement)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def invite(self, name):
        if not ACCOUNT.fullmatch(name):
            raise ValueError("account name must be 1–48 lowercase letters, digits, hyphens or underscores")
        code = "pt2_" + secrets.token_urlsafe(24)
        now = int(self.clock())
        with self.transaction() as db:
            db.execute("DELETE FROM invitations WHERE expires <= ?", (now,))
            db.execute("INSERT INTO accounts VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
                       (uuid.uuid4().hex, name))
            account = db.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
            db.execute("INSERT INTO invitations VALUES (?, ?, ?)",
                       (digest(("Pair " + code).encode()), account["id"], now + INVITE_TTL))
        return code

    def exchange(self, header, name):
        if not INVITE.fullmatch(header):
            return None
        if (not isinstance(name, str) or not 1 <= len(name) <= 48
                or not name.strip() or not name.isprintable()):
            raise ValueError("invalid device name")
        now = int(self.clock())
        with self.transaction() as db:
            invite = db.execute(
                """DELETE FROM invitations WHERE digest = ? AND expires > ?
                   RETURNING account_id""", (digest(header), now)).fetchone()
            if invite is None:
                return None
            account_id = invite["account_id"]
            db.execute("DELETE FROM devices WHERE expires <= ?", (now,))
            if db.execute("SELECT count(*) FROM devices WHERE account_id = ?",
                          (account_id,)).fetchone()[0] >= 30:
                raise ValueError("device limit reached")
            key, device_id = secrets.token_urlsafe(32), uuid.uuid4().hex
            db.execute("INSERT INTO devices VALUES (?, ?, ?, ?, ?, ?)",
                       (device_id, account_id, name.strip(), digest(("Bearer " + key).encode()),
                        now, now + SESSION_TTL))
            return {"session": key, "account_id": account_id, "device_id": device_id}

    def _identity(self, db, header, now):
        if not BEARER.fullmatch(header):
            return None
        return db.execute(
            """SELECT devices.id, accounts.id AS account_id, accounts.name AS account_name
               FROM devices JOIN accounts ON devices.account_id = accounts.id
               WHERE devices.digest = ? AND devices.expires > ?""", (digest(header), now)).fetchone()

    def account_id(self, name):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            row = db.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
            if row is None:
                raise ValueError("未找到指定的私人账户，请先签发配对码")
            return row[0]

    def authorized(self, header):
        return self.authenticated_id(header) is not None

    def authenticated_id(self, header):
        if not BEARER.fullmatch(header):
            return None
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            identity = self._identity(db, header, int(self.clock()))
            return identity["account_id"] if identity else None

    def devices(self, header):
        now = int(self.clock())
        with self.transaction() as db:
            identity = self._identity(db, header, now)
            if identity is None:
                return None
            rows = db.execute(
                """SELECT id, name, created, expires FROM devices
                   WHERE account_id = ? AND expires > ? ORDER BY created DESC, id""",
                (identity["account_id"], now)).fetchall()
            return {"account": identity["account_name"], "current_device": identity["id"],
                    "devices": [dict(row) for row in rows]}

    def revoke(self, header, target):
        if not DEVICE_ID.fullmatch(target):
            return False
        now = int(self.clock())
        with self.transaction() as db:
            identity = self._identity(db, header, now)
            if identity is None:
                return None
            return db.execute(
                "DELETE FROM devices WHERE id = ? AND account_id = ? AND expires > ?",
                (target, identity["account_id"], now)).rowcount == 1
