"""Serial, opt-in Linux market polling on a private node."""
import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        name = Path(tmp) / "new"
        with name.open("wb") as out:
            out.write(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2).encode())
        name.replace(path)


def publish(code, report):
    session = date.fromisoformat(report["session"]).isoformat()
    raw = Path(f"results/agent/{code}-{session}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != report["sha256"]:
        raise ValueError("decision digest mismatch")
    record = json.loads(raw)
    if record["market"] != code or record["session"] != session or not record["fresh"]:
        raise ValueError("invalid decision")
    summary = {key: report[key] for key in ("session", "checked_at", "sha256", "candidates",
               "total_return", "excess_return", "quality", "findings", "windows", "weeks") if key in report}
    summary.update(schema="prism.node-report.v1", market=code, daily=record["daily"],
                   decided_at=record["decided_at"], verdict=record["verdict"])
    write_json(Path(f"results/node/{code}-latest.json"), summary)


def poll(code, execute, lock):
    cmd = [sys.executable, "-m", "prism_trader.cli", "agent-daily", "--market", code]
    if execute:
        cmd.append("--execute")
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=1200, pass_fds=(lock,))
        report = json.loads(result.stdout)
        status = report["status"]
        if not execute:
            return "preview" if not result.returncode and status == "preview" else "failed"
        if status == "ok":
            publish(code, report)
            if result.returncode:
                return "notification_failed"
        elif result.returncode or status not in ("waiting", "outside_window"):
            return "failed"
        return status
    except subprocess.TimeoutExpired:
        return "timeout"
    except (OSError, ValueError, KeyError, TypeError):
        return "failed"


def cycle(markets, execute):
    import fcntl
    fd = os.open(".", os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("busy", flush=True)
            return 2
        failed = False
        for code in markets:
            status = poll(code, execute, fd)
            event = dict(market=code, status=status, checked_at=datetime.now(timezone.utc).isoformat())
            print(json.dumps(event), flush=True)
            if execute:
                write_json(Path(f"results/node/{code}-status.json"), event)
            failed |= status in ("failed", "timeout", "notification_failed")
        return int(failed)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=["US", "HK"], action="append", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or os.getuid() == 0:
        parser.error("run as a non-root Linux user")
    if args.loop and not args.execute:
        parser.error("--loop requires --execute")
    if not Path("pyproject.toml").is_file() or not Path("src/prism_trader").is_dir():
        parser.error("run from the project root")
    os.umask(0o077)
    markets = list(dict.fromkeys(args.market))
    while True:
        result = cycle(markets, args.execute)
        if not args.loop:
            return result
        time.sleep(60 if result == 2 else 1800)


if __name__ == "__main__":
    sys.exit(main())
