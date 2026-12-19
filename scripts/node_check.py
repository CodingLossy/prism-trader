"""Probe the managed node; optionally restart missing services without killing unknown processes."""
import argparse
import http.client
import json
import os
from pathlib import Path
import subprocess
import time

if __package__:
    from .node_guard import healthy
    from .research_https import check
else:
    from node_guard import healthy
    from research_https import check


def running(pidfile, marker):
    try:
        pid = int(pidfile.read_text().strip())
        proc = Path("/proc") / str(pid)
        return (pid > 1 and proc.stat().st_uid == os.getuid()
                and marker.encode() in (proc / "cmdline").read_bytes().split(b"\0"))
    except (FileNotFoundError, ValueError):
        return False


def launch(root, name, command):
    state = root / "state"
    with (state / (name + ".log")).open("ab") as log:
        child = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, start_new_session=True)
    (state / (name + ".pid")).write_text(str(child.pid))
    return child


def inspect(root, repair, host):
    state = root / "state"
    db = state / "accounts.sqlite"
    if not db.is_file() or db.is_symlink() or db.stat().st_size == 0:
        return {"api": "missing_accounts"}
    if repair and not healthy(8877) and not running(state / "api.pid", "scripts/node_guard.py"):
        child = launch(root, "api", ["./start.sh"])
        for _ in range(12):
            time.sleep(1)
            if child.poll() is not None or healthy(8877):
                break
    if not healthy(8877):
        return {"api": "unavailable"}
    result = {"api": "ok"}
    if not host:
        return result
    if not running(state / "tunnel.pid", "tools/cloudflared"):
        if not repair:
            return dict(result, tunnel="missing")
        child = launch(root, "tunnel", ["tools/cloudflared", "tunnel", "--no-autoupdate",
                                      "--config", "state/research.yml", "--protocol", "http2", "run"])
        time.sleep(6)
        if child.poll() is not None:
            return dict(result, tunnel="failed")
    try:
        check(host)
    except (OSError, ValueError, http.client.HTTPException):
        return dict(result, https="unavailable")
    return dict(result, https="ok")


if __name__ == "__main__":
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--host", help="check an already configured tunnel")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("run as service user")
    os.umask(0o077)
    root = Path(__file__).resolve().parents[2]
    with (root / "state/check.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = inspect(root, args.repair, args.host)
        print(json.dumps(status))
        raise SystemExit(int(any(value != "ok" for value in status.values())))
