"""Isolate signal and execution sensitivity to valid, disputed raw ETF quotes."""
import argparse
from datetime import date
import json
from pathlib import Path
from math import fsum

import pandas as pd

from prism_trader.backtest.core_satellite import allocations
from prism_trader.backtest.execution_lab import simulate
from prism_trader.backtest.reentry_lab import _schedule
from prism_trader.backtest.sector_lab import CAPITAL
from prism_trader.paper.shadow import momentum_replay
from prism_trader.walkforward import exchange_days


def alternatives(frames, audit, hashes):
    signals = {s: data.copy() for s, data in frames.items()}
    fills = {s: data.copy() for s, data in frames.items()}
    counts = {"open": 0, "close": 0}
    for symbol, original in frames.items():
        row = audit["symbols"][symbol]
        if row["sha256"]["yahoo"] != hashes[symbol] or not row["compared"]:
            raise ValueError("行情摘要不一致或缺少共同数据")
        for stamp, fields in row["differences"].items():
            day = date.fromisoformat(stamp)
            for field in counts:
                if field not in fields:
                    continue
                quote = fields[field]
                price = original.at[day, field]
                if quote["yahoo"] != price or not 0 < quote["tencent"] < float("inf"):
                    raise ValueError("差异记录无效")
                counts[field] += 1
                if field == "open":
                    fills[symbol].at[day, "open"] = quote["tencent"]
                else:
                    # Preserve the original adjustment factor and valuation prices.
                    signals[symbol].at[day, "adj_close"] *= quote["tencent"]/price
    return signals, fills, counts


def schedules(frames, first, pool, benchmark):
    adjusted = {s: f[["adj_open", "adj_close"]].rename(
        columns={"adj_open":"open", "adj_close":"close"}) for s, f in frames.items()}
    replay = momentum_replay(adjusted, pool, benchmark, first_signal=first)
    closes = pd.DataFrame({s: f["close"] for s,f in adjusted.items()})
    orders = _schedule(closes, pool, benchmark, replay["decisions"])
    return {**orders, **allocations(orders, benchmark)}, replay["decisions"]


def changes(original, alternative, dates):
    orders, decisions = original
    variants, other = alternative
    if [d["session"] for d in decisions] != [d["session"] for d in other]:
        raise ValueError("决策日期不一致")
    votes, budgets = [], []
    for d, v in zip(decisions, other, strict=True):
        if d["budget"] != v["budget"]:
            budgets.append(d["session"])
        if {s:r["votes"] for s,r in d["positions"].items()} != {
                s:r["votes"] for s,r in v["positions"].items()}:
            votes.append(d["session"])
    changed = {}
    for name, book in orders.items():
        other_book = variants[name]
        changed[name] = []
        for i in sorted(book.keys() | other_book.keys()):
            old, new = book.get(i), other_book.get(i)
            if old == new:
                continue
            changed[name].append(dict(day=dates[i].isoformat(), before=old, after=new,
                                      exposure_change=fsum((new or {}).values())-fsum((old or {}).values())))
    return dict(votes=votes, budgets=budgets, targets=changed)


def trial(prices, orders, cost, mode):
    start = min(orders["dynamic"])
    result = {}
    for name in ("core_dynamic", "market_matched"):
        path, _ = simulate(prices, start, orders[name], cost, mode)
        result[name] = float(path[-1] / CAPITAL - 1)
    result["edge"] = result["core_dynamic"] - result["market_matched"]
    return result


def paired_inputs(yahoo, tencent):
    from execution_validation import load_market, POOL, BENCHMARK
    from reentry_holdout import WINDOWS
    from sector_source_audit import read_file, audit

    days = exchange_days("US", WINDOWS["early"][0], WINDOWS["late"][2])
    original, hashes = load_market(yahoo, days)
    report = {"symbols": {}}
    for symbol in original:
        left, a = read_file(yahoo, symbol)
        right, b = read_file(tencent, symbol)
        if a == b:
            raise ValueError("核对数据不能是同一份文件")
        report["symbols"][symbol] = dict(audit(symbol, left, right, days), sha256=dict(yahoo=a,tencent=b))
    signals, fills, counts = alternatives(original, report, hashes)
    return days, original, signals, fills, counts, report


def main():
    from execution_validation import POOL, BENCHMARK
    from reentry_holdout import WINDOWS

    parser = argparse.ArgumentParser()
    for arg in ("yahoo", "tencent", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    days, original, signals, fills, counts, report = paired_inputs(args.yahoo, args.tencent)
    result = dict(replaced=counts, sha256={s:v["sha256"] for s,v in report["symbols"].items()})
    for name, (start, cutoff, end) in dict(WINDOWS, seen=(date(2019,1,1),None,date(2025,12,31))).items():
        base, prices, alternative = [{s:f.loc[start:end] for s,f in data.items()}
                                     for data in (original, fills, signals)]
        dates = base[BENCHMARK].index
        first = next(day for day in dates if day >= cutoff) if cutoff else None
        before, after = [schedules(data, first, POOL, BENCHMARK) for data in (base, alternative)]
        rows = []
        for fee in (10,20):
            for mode in ("whole","fractional","delayed","retry"):
                rows.append(dict(cost=fee, mode=mode, baseline=trial(base,before[0],fee,mode),
                                 open_only=trial(prices,before[0],fee,mode),
                                 signal_only=trial(base,after[0],fee,mode),
                                 both=trial(prices,after[0],fee,mode)))
        result[name] = dict(changes=changes(before,after,dates), trials=rows)
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(content)


if __name__ == "__main__":
    main()
