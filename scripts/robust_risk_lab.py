"""Run fixed risk envelopes against the same execution and signal fixtures as #97."""
import argparse
from datetime import date
import json
from pathlib import Path

import pandas as pd

from prism_trader.backtest.execution_lab import simulate
from prism_trader.backtest.robust_risk import risk_bounds
from prism_trader.backtest.sector_lab import _metrics


def variants(primary, alternate, a, b):
    if a.keys() != b.keys() or not a:
        raise ValueError("缺少对应决策日")
    books = dict(original=a, alternative=b, common={}, bounded={}, vol20={}, multi={})
    log = []
    for i in sorted(a):
        result = risk_bounds(primary.iloc[:i+1], alternate.iloc[:i+1], a[i], b[i])
        if result["status"] != "evaluated":
            raise ValueError(result["reason"])
        for name in ("common", "bounded", "multi"):
            books[name][i] = result[name]
        sigma = result["volatility"]["20"]
        scale = min(1., .15 / sigma) if sigma else 1.
        books["vol20"][i] = {s:w*scale for s,w in result["bounded"].items()}
        log.append(dict(day=primary.index[i].isoformat(), original=a[i], alternative=b[i],
                        vol20=books["vol20"][i], **result))
    return books, log


def evaluate(base, alternate, first, pool, benchmark):
    from sector_sensitivity import schedules
    frames = (base, alternate)
    closes = [pd.DataFrame({s:f[s]["adj_close"] for s in pool}) for f in frames]
    plans = [schedules(f, first, pool, benchmark)[0]["trend_risk"] for f in frames]
    books, log = variants(*closes, *plans)
    start = min(plans[0])
    market = {s:base[s] for s in pool}
    trials = []
    for cost in (10,20):
        ref, _ = simulate({benchmark:base[benchmark]}, start, {start:{benchmark:.98}},
                          cost, "fractional")
        for mode in ("whole", "fractional", "delayed", "retry"):
            results = {}
            for name, orders in books.items():
                path, details = simulate(market, start, orders, cost, mode)
                results[name] = dict(**_metrics(path, ref), turnover=details["turnover"],
                                     costs=details["fees_usd"], shortfalls=details["shortfalls"])
            trials.append(dict(cost=cost, mode=mode, results=results))
    return dict(decisions=log, trials=trials)


def main():
    from execution_validation import POOL, BENCHMARK
    from sector_sensitivity import paired_inputs
    from reentry_holdout import WINDOWS

    parser = argparse.ArgumentParser()
    for arg in ("yahoo", "tencent", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    days, original, signals, _, counts, report = paired_inputs(args.yahoo, args.tencent)
    result = dict(replaced=counts, sha256={s:v["sha256"] for s,v in report["symbols"].items()})
    for name, (start, cutoff, end) in dict(WINDOWS, seen=(date(2019,1,1),None,date(2025,12,31))).items():
        base, alternate = [{s:f.loc[start:end] for s,f in data.items()} for data in (original, signals)]
        first = next(day for day in days if day >= cutoff) if cutoff else None
        result[name] = evaluate(base, alternate, first, POOL, BENCHMARK)
        unavailable = {}
        for s, row in report["symbols"].items():
            gaps = row["gaps"]["tencent"]["missing"] + row["invalid"]
            unavailable[s] = [d for d in gaps if str(start) <= d <= str(end)]
        result[name]["unavailable"] = unavailable
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(content)


if __name__ == "__main__":
    main()
