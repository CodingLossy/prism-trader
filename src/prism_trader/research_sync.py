"""每日研究同步。以首次有效归档为准，同一市场整组结算。"""
import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import mean

from prism_trader import history, screen
from prism_trader.forward import BENCH, BJ, HORIZONS, measure
from prism_trader.minutes import market_zone
from prism_trader.watch.config import load_watch_config


def groups(db):
    selected = {}
    for digest, recorded, sym, session, role in db.execute("""
            SELECT digest,recorded,symbol,session,role FROM runs JOIN members USING(digest)
            WHERE model='peer-v1' AND role IN ('candidate','control')
            ORDER BY runs.rowid, symbol"""):
        market = sym.split(".")[-1]
        key = market, date.fromisoformat(session)
        batch, stamp, members = selected.setdefault(key, (digest, datetime.fromisoformat(recorded), {}))
        if digest == batch:
            members[sym] = role
    return selected


def settle(db, now, dates, prices):
    """归档时间严格早于入场。整组及基准共用同一段连续交易日。"""
    if now.tzinfo is None:
        raise ValueError("timezone required")
    db.execute("""CREATE TABLE IF NOT EXISTS comparisons(
        market TEXT, session TEXT, horizon INTEGER, digest TEXT, settled TEXT,
        candidate REAL, control REAL, benchmark REAL, evidence TEXT,
        PRIMARY KEY(market,session,horizon))""")
    for op in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS lock_comparisons_{op} BEFORE {op}
            ON comparisons BEGIN SELECT RAISE(ABORT,'append only'); END""")
    done = {(m, date.fromisoformat(d), h) for m, d, h in db.execute(
        "SELECT market,session,horizon FROM comparisons")}
    selected = groups(db)
    blocked = []
    for (market, session), (digest, stamp, members) in selected.items():
        todo = [h for h in HORIZONS if (market, session, h) not in done]
        if not todo:
            continue
        bench = BENCH[market]
        zone = market_zone(bench)
        days = dates[market]
        if stamp.tzinfo is None or stamp > now or session not in days:
            blocked.append([market, str(session), "outside_calendar"])
            continue
        upcoming = [d for d in days if session < d < now.astimezone(zone).date()
                    and datetime.combine(d, time(9, 30), zone) > stamp]
        for h in todo:
            if len(upcoming) < h:
                break
            window = upcoming[:h]
            by_role = defaultdict(list)
            try:
                paths = {s: [prices[s][d] for d in window] for s in [*members, bench]}
                for sym, role in members.items():
                    gain, _, _, _ = measure(window, prices[sym], prices[bench])
                    by_role[role].append(gain)
            except (KeyError, ValueError, ArithmeticError):
                blocked.append([market, str(session), "missing_path"])
                break
            ref = paths[bench][-1][1]/paths[bench][0][0]-1
            evidence = dict(source="longbridge.ratio", days=list(map(str, window)), paths=paths)
            with db:
                db.execute("""INSERT INTO comparisons VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(market,session,horizon) DO NOTHING""",
                    (market, str(session), h, digest, now.isoformat(),
                     mean(by_role["candidate"]) if by_role["candidate"] else None,
                     mean(by_role["control"]) if by_role["control"] else None,
                     ref, json.dumps(evidence, allow_nan=False)))
    stats = {}
    for m in BENCH:
        total = sum(market == m for market, _ in selected)
        rows = db.execute("""SELECT candidate,control,benchmark FROM comparisons
                             WHERE market=? AND horizon=20""", (m,)).fetchall()
        paired = [(a, b, c) for a, b, c in rows if a is not None and b is not None]
        stats[m] = dict(total=total, settled=len(rows), paired=len(paired),
                        spread=mean(a-b for a, b, _ in paired) if paired else None,
                        excess=mean(a-c for a, _, c in paired) if paired else None)
    return stats, blocked


def sync(root, now, source, calendar=history.exchange_days, *, verify=False, lookback=120):
    if now.tzinfo is None or lookback < 120:
        raise ValueError("timezone and at least 120 days required")
    config, data = root / "config", root / "data"
    watch = set(load_watch_config(config / "watch.toml").symbols)
    symbols = watch.copy()
    for pool in ("research_us", "research_hk", "screen"):
        symbols.update(screen.universe((config / (pool+".json")).read_bytes()))
    dates = {}
    for m, bench in BENCH.items():
        end = now.astimezone(market_zone(bench)).date() - timedelta(days=1)
        dates[m] = calendar(m, end-timedelta(days=lookback-1), end)
    prices = {}
    path = data / "cohorts.sqlite"
    stats, blocked, screened = {}, [], False
    if path.is_file():
        with closing(sqlite3.connect(path)) as db:
            complete = set()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='comparisons'").fetchone():
                complete = set(db.execute("SELECT digest,market FROM comparisons WHERE horizon=20"))
            for (market, session), (digest, _, members) in groups(db).items():
                if (digest, market) not in complete and session in dates[market]:
                    symbols.update(members)
    report = history.collect(source, dates, symbols, watch, data / "research_history.duckdb",
                             verify=verify, validated=prices)
    if path.is_file():
        with closing(sqlite3.connect(path)) as db:
            stats, blocked = settle(db, now, dates, prices)
            daily = root / "results/daily" / (str(now.astimezone(BJ).date())+".json")
            if daily.is_file():
                digest = json.loads(daily.read_bytes()).get("cohort", {}).get("digest")
                roles = db.execute("SELECT role FROM members WHERE digest=?", (digest,)).fetchall()
                screened = bool(roles) and all(r != "unscored" for r, in roles)
    usable = sum("20" in item.get("returns", {}) for item in report.values())
    ok = screened and not blocked and usable == len(report)
    return dict(at=now.isoformat(), lookback=lookback, status="ok" if ok else "partial", screened=screened,
                usable=usable, total=len(report), watch=len(watch), markets=stats,
                gaps=sum(bool(r.get("missing")) for r in report.values()),
                blocked=len(blocked), issues=blocked, coverage=report)


def main():
    from prism_trader.data.longbridge_source import LongbridgeSource
    from prism_trader.watch.notify import load_env_file

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-moves", action="store_true")
    parser.add_argument("--lookback", type=int, default=120, help="同步自然日数，补算旧归档时可增加")
    args = parser.parse_args()
    if args.lookback < 120:
        parser.error("--lookback must be at least 120")
    root = Path.cwd()
    now = datetime.now(timezone.utc)
    try:
        load_env_file(root / ".env")
        result = sync(root, now, LongbridgeSource(), verify=args.verify_moves, lookback=args.lookback)
    except Exception as exc:
        result = dict(at=now.isoformat(), status="failed", error=type(exc).__name__)
    path = root / "results/research_sync.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(result, allow_nan=False, indent=2), encoding="utf8")
    temp.replace(path)
    print(json.dumps({k: v for k, v in result.items() if k != "coverage"}))
    return int(result["status"] != "ok")


if __name__ == "__main__":
    raise SystemExit(main())
