"""Run the private API in the foreground on Linux without systemd."""
import argparse
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


def healthy(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        conn.request("GET", "/v1/account/devices")
        response = conn.getresponse()
        return (response.status == 401 and response.getheader("Cache-Control") == "no-store"
                and json.loads(response.read(256)) == {"error": "unauthorized"})
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def monitor(child, port, stop, interval=30):
    failures = 0
    while not stop.is_set() and child.poll() is None:
        failures = 0 if healthy(port) else failures + 1
        if failures >= 3:
            return "unhealthy"
        if stop.wait(interval):
            break
    return "stopped" if stop.is_set() else "exited"


def supervise(root, port, stop):
    import fcntl
    state = root / "state"
    db = state / "accounts.sqlite"
    with (state / "guard.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        delay = 5
        while not stop.is_set():
            if not db.is_file() or db.is_symlink():
                raise SystemExit("Missing account store. Restore it before starting.")
            if healthy(port):
                raise SystemExit("API already running outside this supervisor")
            started = time.monotonic()
            child = subprocess.Popen([sys.executable, "-m", "prism_trader.mobile_api",
                                      "--serve", "--port", str(port), "--account-db", str(db)],
                                     cwd=root / "app", stdin=subprocess.DEVNULL)
            try:
                stop.wait(3)
                reason = monitor(child, port, stop)
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
            if stop.is_set():
                return
            if time.monotonic() - started >= 300:
                delay = 5
            print(f"API {reason}, restarting in {delay}s", flush=True)
            stop.wait(delay)
            delay = min(300, delay * 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8877)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=Path.cwd().parent)
    args = parser.parse_args()
    if args.check:
        sys.exit(0 if healthy(args.port) else 1)
    if os.name != "posix" or os.getuid() == 0:
        parser.error("run as a non-root Linux user")
    os.umask(0o077)
    stopped = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    supervise(args.root.resolve(), args.port, stopped)
