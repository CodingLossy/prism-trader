"""Reproduce the predeclared cash-timing comparisons using only local ETF CSVs."""
import argparse
from datetime import date
import json
from pathlib import Path

from prism_trader.backtest.reentry_lab import compare
from prism_trader.paper.shadow import momentum_replay
from prism_trader.walkforward import exchange_days

POOL = ["XLF.US", "XLK.US", "XLV.US", "XLE.US", "XLI.US"]
BENCHMARK = "SPY.US"
WINDOWS = {
    "early": (date(2007, 1, 1), date(2008, 1, 1), date(2018, 12, 31)),
    "late": (date(2025, 1, 1), date(2026, 1, 1), date(2026, 11, 30)),
}


def evaluate(frames, first_signal):
    runs = {}
    for cost in (10, 20):
        replay = momentum_replay(frames, POOL, BENCHMARK, cost_bps=cost, first_signal=first_signal)
        books = compare(frames, POOL, BENCHMARK, replay)
        combined = books["combined"]
        differences = {
            key: dict(net=combined["net_return"] - other["net_return"],
                      drawdown=combined["max_drawdown"] - other["max_drawdown"])
            for key, other in books.items() if key != "combined"
        }
        runs[str(cost)] = dict(books=books, differences=differences)
    return runs


def main():
    from sector_validation import load_history

    parser = argparse.ArgumentParser(description="按预设区间检验月度空仓与重新参与规则")
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = {}
    for name, (start, cutoff, end) in WINDOWS.items():
        if end >= date.today():
            parser.error("评估期尚未结束")
        days = exchange_days("US", start, end)
        bars, hashes = load_history(args.folder / name, days, symbols=(*POOL, BENCHMARK))
        frames = {s: f.set_index("trade_date") for s, f in bars.items()}
        first = next(day for day in days if day >= cutoff)
        result[name] = dict(first_signal=str(first), end=str(days[-1]), sha256=hashes,
                            sessions=len(days)-days.index(first)-1, runs=evaluate(frames, first))
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(content)


if __name__ == "__main__":
    main()
