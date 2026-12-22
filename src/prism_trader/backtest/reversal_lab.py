"""Fixed-rule short reversal research on the same sector universe as momentum."""
from __future__ import annotations

import json
from datetime import date

import numpy as np

from prism_trader.backtest.sector_lab import (
    LOOKBACKS, SECTORS, SYMBOLS, _compare_models, _prices,
)

MODELS = ("pullback_5", "pullback_3", "pullback_10", "unfiltered", "matched")


def _targets(closes, i, name):
    # Signal computed strictly from prices available at the decision close.
    if name not in MODELS or i < 100:
        raise ValueError("参数不在预设范围或趋势历史不足")
    period = int(name.split("_")[1]) if name.startswith("pullback_") else 5
    current = closes[i, :-1]
    move = current / closes[i-period, :-1] - 1
    eligible = move < 0
    if name != "unfiltered":
        eligible &= current > closes[i-99:i+1, :-1].mean(axis=0)
    ranked = np.argsort(move, kind="stable")
    picks = ranked[eligible[ranked]][:3]
    weights = np.zeros(len(SYMBOLS))
    if name == "matched":
        weights[:-1] = .33 * len(picks) / len(SECTORS)
    else:
        weights[picks] = .33
    return weights


def compare(bars):
    dates, opens, closes = _prices(bars)
    # Use the same first decision as the momentum lab, then trade every five sessions.
    changes = np.flatnonzero(dates[1:].month != dates[:-1].month) + 1
    starts = changes[changes >= max(LOOKBACKS)]
    if not starts.size or len(dates) - starts[0] - 1 < 252:
        return {"status": "证据不足", "runs": []}
    signals = list(range(int(starts[0]), len(dates)-1, 5))
    result = _compare_models(dates, opens, closes, signals, MODELS, _targets, MODELS[0], blocks=True)
    for row in result["runs"]:
        row["cash_signals"] = sum(not order["targets"] for order in row["orders"])
    return result


if __name__ == "__main__":
    from prism_trader.data.demo_source import demo_daily_bars

    bars = {s: demo_daily_bars(s, date(2020, 1, 1), date(2025, 12, 31)) for s in SYMBOLS}
    print(json.dumps(dict(source="合成演练，无投资参考价值", **compare(bars)),
                     ensure_ascii=False, allow_nan=False))
