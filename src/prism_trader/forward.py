"""盯盘做多信号前瞻账本。仅使用信号之后完整交易日的长桥前复权日线。"""
import argparse
import json
import math
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from prism_trader.minute_quality import calendar
from prism_trader.minutes import market_zone
from prism_trader.watch.quality import positive

HORIZONS = (1, 3, 5, 10, 20)
BENCH = {"HK": "2800.HK", "US": "SPY.US"}
DAY = timedelta(days=1)
BJ = timezone(timedelta(hours=8))


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS signals(
            id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, day TEXT, observed TEXT,
            benchmark TEXT, evidence TEXT, UNIQUE(symbol,kind,day));
        CREATE TABLE IF NOT EXISTS outcomes(
            signal INTEGER, horizon INTEGER, entry TEXT, exit TEXT, settled TEXT,
            gain REAL, excess REAL, drawdown REAL, evidence TEXT,
            PRIMARY KEY(signal,horizon));
    """)
    for table in ("signals", "outcomes"):
        for op in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS prevent_{table}_{op}
                BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'append only'); END""")
    return db


def record(path, alerts, stocks, observed):
    cards = {s["symbol"]: s for s in stocks}
    rows = []
    for a in alerts:
        sym, kind = a.symbol, a.kind
        if kind not in ("BUY_ZONE", "BREAKOUT") or sym in BENCH.values():
            continue
        card = cards[sym]
        quality = card.get("quality") or {}
        if quality.get("blocked", True) or not positive(card.get("last_price")):
            continue
        day = observed.astimezone(market_zone(sym)).date()
        evidence = {k: card.get(k) for k in ("last_price", "quote_time", "currency", "quality")}
        evidence["threshold"] = card["plan"][kind.lower()]
        evidence["rule"] = "long-next-open-v1"
        rows.append((sym, kind, day.isoformat(), observed.isoformat(), BENCH[sym.split(".")[-1]],
                     json.dumps(evidence, allow_nan=False)))
    if not rows:
        return 0
    with closing(connect(path)) as db, db:
        db.executemany("""INSERT INTO signals(symbol,kind,day,observed,benchmark,evidence)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(symbol,kind,day) DO NOTHING""", rows)
        return db.total_changes


def measure(days, bars, benchmark):
    # 两条路径都必须完整，缺一天不能用后一天顺延。
    paths = []
    gains = []
    worst = 0.0
    for series in (bars, benchmark):
        path = [series[d] for d in days]
        if any(not positive(x) for bar in path for x in bar):
            raise ValueError("invalid price or volume")
        entry = peak = path[0][0]
        for _, close, _ in path:
            peak = max(peak, close)
            if series is bars:
                worst = min(worst, close / peak - 1)
        gains.append(path[-1][1] / entry - 1)
        paths.append(path)
    evidence = dict(days=[d.isoformat() for d in days], paths=paths, source="longbridge.forward")
    return gains[0], gains[0] - gains[1], worst, json.dumps(evidence, allow_nan=False)


def settle(db, now, sessions, fetch):
    if now.tzinfo is None:
        raise ValueError("timezone required")
    issues = []
    cached_sessions = lru_cache(maxsize=256)(sessions)
    cached_fetch = lru_cache(maxsize=512)(fetch)
    for row in db.execute("SELECT * FROM signals ORDER BY id").fetchall():
        sid, sym = row["id"], row["symbol"]
        done = {r[0] for r in db.execute("SELECT horizon FROM outcomes WHERE signal=?", (sid,))}
        todo = [h for h in HORIZONS if h not in done]
        first = date.fromisoformat(row["day"]) + DAY
        last = min(now.astimezone(market_zone(sym)).date() - DAY, first + 45 * DAY)
        if not todo or first > last:
            continue
        try:
            days = cached_sessions(sym.split(".")[-1], first, last)
            if days != sorted(set(days)) or any(not first <= d <= last for d in days):
                raise ValueError("invalid calendar")
            if len(days) < todo[0]:
                if last == first + 45 * DAY:
                    raise ValueError("short calendar")
                continue
            end = days[min(len(days), max(HORIZONS)) - 1]
            bars, bench = [cached_fetch(s, days[0], end) for s in (sym, row["benchmark"])]
            for h in todo:
                if h > len(days):
                    break
                result = measure(days[:h], bars, bench)
                with db:
                    db.execute("""INSERT INTO outcomes VALUES(?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(signal,horizon) DO NOTHING""",
                        (sid, h, days[0].isoformat(), days[h-1].isoformat(), now.isoformat(), *result))
        except (KeyError, ValueError, RuntimeError, OSError, ArithmeticError) as exc:
            issues.append(dict(signal=sid, error=type(exc).__name__))
    return issues


def summary(db):
    groups = defaultdict(list)
    for r in db.execute("""SELECT s.id,s.kind,s.benchmark,s.symbol,o.* FROM signals s
                            LEFT JOIN outcomes o ON o.signal=s.id ORDER BY s.day,s.id"""):
        groups[r["kind"], r["benchmark"]].append(r)
    stats = []
    for (kind, bench), rows in groups.items():
        total = len({r["id"] for r in rows})
        for h in HORIZONS:
            sample = [r for r in rows if r["horizon"] == h]
            n = len(sample)
            item = dict(kind=kind, benchmark=bench, horizon=h, n=n, pending=total-n)
            if n:
                p = sum(r["gain"] > 0 for r in sample) / n
                z = 1.96
                mid = p + z*z/(2*n)
                radius = z * math.sqrt((p*(1-p) + z*z/(4*n))/n)
                interval = [(mid + sign*radius)/(1 + z*z/n) for sign in (-1, 1)]
                item.update(win_rate=p, wilson95=interval,
                            beat_rate=sum(r["excess"] > 0 for r in sample)/n,
                            mean_gain=sum(r["gain"] for r in sample)/n,
                            mean_excess=sum(r["excess"] for r in sample)/n,
                            worst_drawdown=min(r["drawdown"] for r in sample),
                            symbols=len({r["symbol"] for r in sample}))
            stats.append(item)
    return dict(signals=db.execute("SELECT count(*) FROM signals").fetchone()[0], stats=stats)


def live(db, now):
    from longbridge.openapi import AdjustType, Market, Period
    from prism_trader.watch.monitor import _open_quote_context
    from prism_trader.watch.notify import load_env_file

    load_env_file(Path(".env"))
    ctx = _open_quote_context()

    def sessions(market, first, last):
        def query(a, b):
            time.sleep(0.25)
            return ctx.trading_days(getattr(Market, market), a, b)
        days = list(calendar(first, last, query))
        if any(kind == "unknown" for _, kind in days):
            raise ValueError("calendar unavailable")
        return [d for d, kind in days if kind in ("full", "half")]

    def fetch(sym, first, last):
        time.sleep(0.25)
        try:
            candles = ctx.history_candlesticks_by_date(sym, Period.Day, AdjustType.ForwardAdjust, first, last)
        except Exception as exc:
            raise RuntimeError("daily bars unavailable") from exc
        result = {}
        for bar in candles:
            day = bar.timestamp.astimezone(market_zone(sym)).date()
            if day in result or not first <= day <= last:
                raise ValueError("unexpected bar date")
            result[day] = float(bar.open), float(bar.close), float(bar.volume)
        return result

    return settle(db, now, sessions, fetch)


def review(path, sync=False, detail=False):
    if not path.is_file():
        raise FileNotFoundError("no forward ledger")
    with closing(connect(path)) as db:
        issues = live(db, datetime.now(timezone.utc)) if sync else []
        result = dict(**summary(db), issues=issues)
        if detail:
            for table in ("signals", "outcomes"):
                result[table + "_rows"] = [dict(r, evidence=json.loads(r["evidence"]))
                                           for r in db.execute(f"SELECT * FROM {table}")]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/forward.sqlite"))
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--detail", action="store_true")
    args = parser.parse_args()
    try:
        result = review(args.db, args.sync, args.detail)
    except Exception as exc:
        parser.exit(1, f"前瞻复盘失败（{type(exc).__name__}），请检查账本和数据源。\n")
    print(json.dumps(result, allow_nan=False, indent=2))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
