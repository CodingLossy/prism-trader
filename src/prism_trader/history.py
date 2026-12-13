"""按 watch.toml 和独立研究池收集历史日线。写入专用研究库，不读取账户。"""
import argparse
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from prism_trader import screen
from prism_trader.data.adjust import ratio_adjust
from prism_trader.data.store import BarStore
from prism_trader.forward import BENCH
from prism_trader.minutes import market_zone
from prism_trader.walkforward import exchange_days, validate
from prism_trader.watch.config import load_watch_config


def sessions(query, first, last):
    days = []
    while first <= last:
        end = min(first + timedelta(days=27), last)
        for attempt in range(3):
            try:
                packet = query(first, end)
                full, half = set(packet.trading_days), set(packet.half_trading_days)
                current = full | half
                if full & half or any(not first <= d <= end for d in current):
                    raise ValueError("invalid dates")
                if not current and (end-first).days >= 10:
                    raise ValueError("empty period")
                days.extend(sorted(current))
                break
            except Exception as exc:
                if attempt == 2:
                    raise ValueError(f"calendar unavailable {first}..{end}") from exc
                time.sleep(.5 * (attempt+1))
        first = end + timedelta(days=1)
    return days


def assess(days, rows, benchmark):
    if not rows:
        return dict(status="empty", n=0)
    first = min(rows)
    expected = [d for d in days if d >= first]
    missing = sorted(set(expected) - rows.keys())
    extra = sorted(rows.keys() - set(days))
    item = dict(first=str(first), last=str(max(rows)), n=len(rows),
                missing=list(map(str, missing)), extra=list(map(str, extra)),
                earlier_sessions=sum(d < first for d in days), returns={})
    if extra or not expected or not set(expected) <= benchmark.keys():
        return dict(item, status="calendar_gap")
    for h in (20, 60, 252):
        if len(expected) <= h or not set(expected[-h-1:]) <= rows.keys():
            continue
        a, b = expected[-h-1], expected[-1]
        gain = rows[b][1]/rows[a][1]-1
        ref = benchmark[b][1]/benchmark[a][1]-1
        item["returns"][str(h)] = dict(gain=gain, benchmark=ref, excess=gain-ref)
    return dict(item, status="calendar_gap" if missing else "ok" if len(expected) >= 61 else "short")


def collect(source, dates, symbols, watch, db_path, verify=False, *, validated=None):
    report = {}
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with BarStore(db_path) as store:
        for market, bench in BENCH.items():
            group = sorted(s for s in symbols if s.endswith("."+market) and s != bench)
            if not group and bench not in symbols:
                continue
            days = dates[market]
            if not days or days != sorted(set(days)):
                raise ValueError("invalid calendar")
            reference = {}
            for sym in [bench, *group]:
                try:
                    def load(adj):
                        frame = source.daily_bars(sym, days[0], days[-1], adj)
                        return frame.set_index("trade_date", verify_integrity=True).sort_index()

                    fwd = load("forward")
                    raw = load("none") if market == "HK" else fwd
                    if not fwd.index.equals(raw.index):
                        raise ValueError("adjustment_dates")
                    adj = ratio_adjust(raw, fwd, market)
                    rows = dict(zip(adj.index, adj[["open", "close", "volume"]].values.tolist()))
                    validate(list(rows.values()), len(rows))
                    if sym == bench and set(rows) != set(days):
                        raise ValueError("benchmark_gap")
                    audit = []
                    closes = [v[1] for v in rows.values()]
                    positions = {d: i for i, d in enumerate(days)}
                    spans = [positions[d] for d in rows]
                    changes = [b/a-1 if spans[i+1] == spans[i]+1 else 0
                               for i, (a, b) in enumerate(zip(closes, closes[1:]))]
                    screen.check_moves(sym, list(rows), changes,
                                       audit, screen.yahoo_returns if verify else None)
                    if sym == bench:
                        reference = rows
                    item = assess(days, rows, reference)
                    if item["status"] in ("ok", "short", "calendar_gap") and not item["extra"]:
                        saved = store.ingest({sym: adj.reset_index()}, source="longbridge", adjust="ratio",
                                             note="history research")
                        item.update(written=saved.rows_written, unchanged=saved.rows_unchanged,
                                    rejected=saved.rows_rejected)
                        if saved.rows_rejected:
                            item.update(status="rejected", returns={})
                            if sym == bench:
                                reference = {}
                        elif validated is not None:
                            validated[sym] = rows
                    item["verified_moves"] = audit
                except Exception as exc:
                    item = dict(status="unavailable", error=type(exc).__name__)
                report[sym] = dict(item, watch=sym in watch, benchmark=bench)
    return report


def main():
    from longbridge.openapi import Market
    from prism_trader.data.longbridge_source import LongbridgeSource
    from prism_trader.watch.notify import load_env_file

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", type=Path, default=Path("config/watch.toml"))
    parser.add_argument("--pool", action="append", type=Path, default=[])
    parser.add_argument("--db", type=Path, default=Path("data/research_history.duckdb"))
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--verify-moves", action="store_true")
    parser.add_argument("--exchange-calendar", action="store_true")
    args = parser.parse_args()
    watch = set(load_watch_config(args.watch).symbols)
    symbols = watch.copy()
    for pool in args.pool:
        symbols.update(screen.universe(pool.read_bytes()))
    if args.start >= args.end or any(args.end >= datetime.now(market_zone(s)).date() for s in symbols):
        parser.error("仅能使用已结束的市场日期")
    load_env_file(Path(".env"))
    source = LongbridgeSource()
    dates = {}
    for code in sorted({sym.split(".")[-1] for sym in symbols}):
        def query(a, b):
            time.sleep(.35)
            return source.ctx.trading_days(getattr(Market, code), a, b)
        dates[code] = (exchange_days(code, args.start, args.end) if args.exchange_calendar
                       else sessions(query, args.start, args.end))
    result = collect(source, dates, symbols, watch, args.db, args.verify_moves)
    print(json.dumps(result, allow_nan=False, indent=2))
    return int(any(r["status"] != "ok" for r in result.values()))


if __name__ == "__main__":
    raise SystemExit(main())
