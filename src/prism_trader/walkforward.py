"""滚动验证盘后筛选规则，区分技术指标与完整财务模型。"""
import argparse
import hashlib
import json
import math
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from prism_trader import screen
from prism_trader.forward import BENCH
from prism_trader.minute_quality import calendar
from prism_trader.minutes import market_zone

HOLD = 20
TRAIN = 6
COST = 0.002
TECH = ("momentum_20", "momentum_60", "volatility_20")


def exchange_days(market, start, end):
    import exchange_calendars as xc

    exchange = xc.get_calendar({"US": "XNYS", "HK": "XHKG"}[market])
    return [ts.date() for ts in exchange.sessions_in_range(start.isoformat(), end.isoformat())]


def collect(items, start, end, verify=False, exchange_calendar=False):
    from longbridge.openapi import Market
    from prism_trader.data.adjust import ratio_adjust
    from prism_trader.data.longbridge_source import LongbridgeSource
    from prism_trader.watch.notify import load_env_file

    if start >= end or any(end >= datetime.now(market_zone(s)).date() for s in items):
        raise ValueError("only completed dates allowed")
    load_env_file(Path(".env"))
    source = LongbridgeSource()
    result = dict(source="longbridge.ratio", universe=items, markets={})
    for market, bench in BENCH.items():
        symbols = [s for s in items if s.endswith("." + market)]
        if not symbols:
            continue

        def query(a, b):
            time.sleep(.25)
            return source.ctx.trading_days(getattr(Market, market), a, b)

        if exchange_calendar:
            days = exchange_days(market, start, end)
        else:
            dates = list(calendar(start, end, query))
            if any(kind == "unknown" for _, kind in dates):
                raise ValueError("calendar unavailable")
            days = [d for d, kind in dates if kind in ("full", "half")]
        data = dict(days=[d.isoformat() for d in days], bars={}, moves={})
        result["markets"][market] = data
        for sym in symbols + [bench]:
            fwd = source.daily_bars(sym, start, end, "forward").set_index("trade_date")
            raw = source.daily_bars(sym, start, end, "none").set_index("trade_date") if market == "HK" else fwd
            adjusted = ratio_adjust(raw, fwd, market)
            if set(adjusted.index) != set(days):
                raise ValueError(f"incomplete sessions for {sym}")
            rows = adjusted.loc[days, ["open", "close", "volume"]].values.tolist()
            validate(rows, len(days))
            changes = [b[1]/a[1]-1 for a, b in zip(rows, rows[1:])]
            audit = []
            screen.check_moves(sym, days, changes, audit, screen.yahoo_returns if verify else None)
            data["bars"][sym] = rows
            data["moves"][sym] = audit
    result["calendar"] = "exchange_calendars" if exchange_calendar else "longbridge"
    result["collected"] = datetime.now(timezone.utc).isoformat()
    return result


def validate(rows, length):
    if len(rows) != length or any(len(row) != 3 or not all(
            type(x) in (float, int) and math.isfinite(x) and x > 0 for x in row) for row in rows):
        raise ValueError("invalid price or volume")


def save(path, data):
    payload = json.dumps(data, allow_nan=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8") as f:
        f.write(payload)


def features(symbols, bars, index, day, database, archive_cutoff=None):
    rows, batches, unavailable = {}, {}, {}
    for sym, cik in symbols.items():
        values = screen.technical([row[1] for row in bars[sym][index-60:index+1]])
        if database is not None:
            cutoff = datetime.combine(day, datetime.max.time(), market_zone(sym))
            try:
                if archive_cutoff:
                    info = screen.annual(database, sym, cik, cutoff.isoformat(), archive_cutoff=archive_cutoff)
                    if datetime.fromisoformat(info["accepted"]) > cutoff:
                        raise ValueError("filing_after_signal")
                else:
                    info = screen.annual(database, sym, cik, cutoff.isoformat())
                if not archive_cutoff and datetime.fromisoformat(info["observed"]) > cutoff:
                    raise ValueError("snapshot_after_signal")
                if not 0 <= (day-date.fromisoformat(info["end"])).days <= 550:
                    raise ValueError("stale_or_future_report")
                values.update(screen.financial(info))
                batches[sym] = ({k: info[k] for k in ("batch", "observed", "accession", "accepted", "end", "source")}
                                if archive_cutoff else info["batch"])
            except ValueError as exc:
                unavailable[sym] = str(exc)
        rows[sym] = values
    return rows, batches, unavailable


def leaders(ranking, model):
    def score(item):
        return item["score"] if model == "equal" else item["points"][model]
    best = max(map(score, ranking))
    return [r["symbol"] for r in ranking if score(r) == best]


def evaluate(days, bars, symbols, bench, database=None, archive_cutoff=None):
    """每隔 21 个交易日评分。过去六期训练，下一期开盘开始持有 20 日。"""
    if len(symbols) < screen.MIN_PEERS or bench in symbols:
        raise ValueError("need at least three stocks excluding benchmark")
    if not days or days != sorted(set(days)) or days[-1] >= datetime.now(market_zone(bench)).date():
        raise ValueError("invalid sessions")
    for sym in [*symbols, bench]:
        validate(bars[sym], len(days))
    directions = screen.DIRECTION if database is not None else {k: screen.DIRECTION[k] for k in TECH}
    models = ["equal", *directions]
    history, folds, skipped, warmup = [], [], [], []
    for i in range(60, len(days)-HOLD, HOLD+1):
        day = days[i]
        rows, batches, unavailable = features(symbols, bars, i, day, database, archive_cutoff)
        if unavailable:
            skipped.append(dict(signal=day.isoformat(), unavailable=unavailable))
            history.clear()
            continue
        ranking = screen.rank(rows, directions)
        picks = {m: leaders(ranking, m) for m in models}
        window = dict(signal=day.isoformat(), entry=days[i+1].isoformat(), exit=days[i+HOLD].isoformat(),
                      batches=batches, picks=picks, ranking=ranking)
        if len(history) >= TRAIN:
            train = history[-TRAIN:]
            scores = {m: statistics.mean(w["net"][m]-w["benchmark"] for w in train) for m in models}
            winner = max(models, key=scores.get)
            window.update(training=[w["signal"] for w in train], trained_through=train[-1]["exit"],
                          training_excess=scores, chosen=winner)
        # 所有模型的选股和训练决策固定后，才能读取本期的成交及退出价格。
        gross = {s: bars[s][i+HOLD][1]/bars[s][i+1][0]-1 for s in [*symbols, bench]}
        net = {m: statistics.mean(gross[s] for s in picks[m])-COST for m in models}
        window.update(gross_by_symbol=gross, benchmark=gross[bench], net=net, pool=statistics.mean(gross[s] for s in symbols)-COST)
        if "chosen" in window:
            window["selected"] = net[window["chosen"]]
            folds.append(window)
        else:
            warmup.append(window)
        history.append(window)
    stats = {}
    if folds:
        for name in [*models, "pool", "selected"]:
            series = [w["net"][name] if name in models else w[name] for w in folds]
            excess = [x-w["benchmark"] for x, w in zip(series, folds)]
            stats[name] = dict(n=len(series), mean_net=statistics.mean(series),
                               mean_excess=statistics.mean(excess),
                               beat_rate=sum(x > 0 for x in excess)/len(series),
                               worst_period=min(series))
    return dict(status="ok" if folds else "insufficient_history", benchmark=bench,
                warmup=warmup, skipped=skipped, folds=folds, stats=stats)


def replay(raw, databases=None, *, archive_cutoff=None):
    packet = json.loads(raw, object_pairs_hook=screen.sec._unique)
    if packet["source"] != "longbridge.ratio":
        raise ValueError("invalid source")
    items = screen.universe(json.dumps(packet["universe"]).encode())
    if archive_cutoff is not None:
        if databases is None or any(not s.endswith(".US") for s in items):
            raise ValueError("SEC reconstruction requires a US-only pool and SEC database")
        archive_cutoff = screen.sec.utc(archive_cutoff)
        if datetime.fromisoformat(archive_cutoff) > datetime.now(timezone.utc):
            raise ValueError("future archive cutoff")
    model = "technical" if databases is None else "six_factor"
    result = dict(model="reconstructed_sec" if archive_cutoff else model, archive_cutoff=archive_cutoff,
                  input_sha256=hashlib.sha256(raw).hexdigest(), universe=items,
                  hold=HOLD, training_periods=TRAIN, roundtrip_cost=COST, markets={})
    for market, bench in BENCH.items():
        symbols = {s: c for s, c in items.items() if s.endswith("." + market)}
        if not symbols:
            continue
        data = packet["markets"][market]
        days = [date.fromisoformat(d) for d in data["days"]]
        report = evaluate(days, data["bars"], symbols, bench,
                          databases[market] if databases is not None else None, archive_cutoff)
        report["moves"] = data["moves"]
        result["markets"][market] = report
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    download = sub.add_parser("collect")
    download.add_argument("--start", type=date.fromisoformat, required=True)
    download.add_argument("--end", type=date.fromisoformat, required=True)
    download.add_argument("--pool", type=Path, default=Path("config/screen.json"))
    download.add_argument("--verify-moves", action="store_true")
    download.add_argument("--exchange-calendar", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--input", type=Path, required=True)
    modes = run.add_mutually_exclusive_group()
    modes.add_argument("--technical-only", action="store_true")
    modes.add_argument("--sec-archive-cutoff", help="仅美股历史研究，指定 SEC 档案采集截止时间，须带时区")
    run.add_argument("--sec", type=Path, default=Path("data/sec.sqlite"))
    run.add_argument("--hk", type=Path, default=Path("data/hk.sqlite"))
    for cmd in (download, run):
        cmd.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.out.exists():
            parser.error("output exists")
        if args.action == "collect":
            result = collect(screen.universe(args.pool.read_bytes()), args.start, args.end, args.verify_moves, args.exchange_calendar)
        else:
            dbs = None if args.technical_only else {"US": args.sec, "HK": args.hk}
            result = replay(args.input.read_bytes(), dbs, archive_cutoff=args.sec_archive_cutoff)
        save(args.out, result)
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        parser.exit(1, f"滚动验证未完成（{reason}）\n")
    if args.action == "run":
        for market, report in result["markets"].items():
            print(market, report["status"], len(report["folds"]), len(report["skipped"]))
        return int(any(not r["folds"] for r in result["markets"].values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
