"""只读拉取长桥常规交易时段未复权分钟线。按市场本地日期逐日校验和提交。"""
import argparse
import json
import math
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ZONES = {"HK": "Asia/Hong_Kong", "US": "America/New_York"}


def market_zone(symbol):
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,20}\.(US|HK)", symbol):
        raise ValueError("invalid symbol")
    return ZoneInfo(ZONES[symbol.rsplit(".", 1)[1]])


def validate(symbol, day, bars):
    zone = market_zone(symbol)
    rows = []
    gaps = []
    previous = None
    for bar in bars:
        local = bar.timestamp.astimezone(zone)
        if local.date() != day or local.second or local.microsecond:
            raise ValueError("wrong date or precision")
        stamp = int(local.timestamp())
        if previous is not None:
            if stamp <= previous:
                raise ValueError("duplicate or unordered minute")
            if stamp - previous > 60:
                gaps.append([previous, stamp])
        previous = stamp
        o, h, l, c, v = (float(getattr(bar, k)) for k in ("open", "high", "low", "close", "volume"))
        if not (all(map(math.isfinite, (o, h, l, c, v))) and
                0 < l <= min(o, c) <= max(o, c) <= h and v >= 0 and v.is_integer()):
            raise ValueError("invalid OHLCV")
        rows.append([stamp, o, h, l, c, int(v)])
    return rows, gaps


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS minute_samples(
        symbol TEXT, day TEXT, observed_utc TEXT NOT NULL, n INTEGER NOT NULL,
        gaps TEXT NOT NULL, bars TEXT NOT NULL, PRIMARY KEY(symbol,day))""")


def sample(db, symbol, day, fetch, probe=False):
    key = symbol, day.isoformat()
    if not probe:
        found = db.execute("SELECT n FROM minute_samples WHERE symbol=? AND day=?", key).fetchone()
        if found:
            return {"status": "cached", "n": found[0]}
    try:
        bars = fetch(symbol, day)
    except Exception as exc:
        match = re.search(r"limit begin date:(\d{4}-\d{2}-\d{2})", str(exc))
        code = getattr(exc, "code", None)
        return {"status": "error", "code": code if type(code) == int else type(exc).__name__,
                "limit_begin": match[1] if match else None}
    try:
        rows, gaps = validate(symbol, day, bars)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return {"status": "invalid"}
    if not rows:
        return {"status": "empty", "n": 0}
    if not probe:
        with db:
            db.execute("INSERT INTO minute_samples VALUES(?,?,?,?,?,?)",
                       (*key, datetime.now(timezone.utc).isoformat(), len(rows),
                        json.dumps(gaps), json.dumps(rows, separators=(",", ":"))))
    return {"status": "observed" if probe else "stored", "n": len(rows), "interval_breaks": len(gaps)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols", nargs="+", type=str.upper)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--probe", action="store_true", help="仅探测，不保存")
    parser.add_argument("--db", type=Path, default=Path("data/minute_samples.sqlite"))
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("start > end")
    for symbol in args.symbols:
        if args.end >= datetime.now(market_zone(symbol)).date():
            parser.error("只允许已结束的市场日期")
    from longbridge.openapi import Period, AdjustType
    from prism_trader.watch.monitor import _open_quote_context
    from prism_trader.watch.notify import load_env_file

    load_env_file(Path(".env"))
    try:
        ctx = _open_quote_context()
    except Exception:
        parser.exit(1, "行情初始化失败，请检查环境和网络。\n")

    def fetch(symbol, day):
        time.sleep(0.4)
        return ctx.history_candlesticks_by_date(symbol, Period.Min_1, AdjustType.NoAdjust, day, day)

    if not args.probe:
        args.db.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(":memory:" if args.probe else args.db)
    failed = False
    try:
        init(db)
        for symbol in dict.fromkeys(args.symbols):
            day = args.start
            while day <= args.end:
                if day.weekday() >= 5:
                    day += timedelta(days=1)
                    continue
                result = sample(db, symbol, day, fetch, args.probe)
                print(json.dumps({"symbol": symbol, "date": str(day), **result}), flush=True)
                if result["status"] in ("invalid", "error", "empty"):
                    failed = True
                if result["status"] == "error":
                    break
                day += timedelta(days=1)
    finally:
        db.close()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
