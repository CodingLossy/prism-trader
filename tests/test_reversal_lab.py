import json

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.reversal_lab import SYMBOLS, _targets, compare
from prism_trader.backtest.sector_lab import compare as momentum


def test_filter_ties_missing_slots_and_no_future_inputs():
    prices = np.full((106, len(SYMBOLS)), 100.)
    prices[95, :4] = 130.
    prices[100, :4] = [101., 101., 90., 130.]
    prices[95, -1] = 200.
    prices[100, -1] = 110.
    target = _targets(prices, 100, "pullback_5")
    assert list(np.flatnonzero(target)) == [0, 1]
    assert target.sum() == pytest.approx(.66)
    assert _targets(prices, 100, "unfiltered")[2] == .33
    matched = _targets(prices, 100, "matched")
    assert matched.sum() == pytest.approx(.66)
    assert matched[-1] == 0
    prices[101:] = 500.
    np.testing.assert_equal(_targets(prices, 100, "pullback_5"), target)


def test_same_start_costs_next_open_and_cash():
    days = pd.bdate_range("2023-01-02", periods=550)
    bars = {s: pd.DataFrame(dict(trade_date=days, open=100., close=100.)) for s in SYMBOLS}
    baseline = momentum(bars)
    first = days.get_loc(baseline["start"]) - 1
    bars[SYMBOLS[0]].loc[first-5, "close"] = 120.
    bars[SYMBOLS[0]].loc[first, "close"] = 105.
    bars[SYMBOLS[0]].loc[first+1, "open"] = 125.
    r = compare(bars)
    json.dumps(r, allow_nan=False)
    assert r["start"] == baseline["start"] and r["end"] == baseline["end"]
    assert len(r["runs"]) == 14
    for row in r["runs"]:
        if row["model"] != "pullback_5":
            continue
        assert len(row["forward_63"]) == 2
        assert row["forward_63"][0]["end"] == row["forward_63"][1]["base_close"]
        assert all(b["net_return"] == 0 for b in row["forward_63"])
        buy, sell = row["orders"][:2]
        assert buy["signal"] == str(days[first].date()) and buy["execution"] == r["start"]
        assert buy["targets"] == {SYMBOLS[0]: .33}
        assert sell["execution"] == str(days[first+6].date()) and sell["targets"] == {}
        assert row["cash_signals"] == len(row["orders"])-1
        assert row["net_return"] == pytest.approx(.33 * (-.2 - 1.8*row["cost_bps"]/10000))
    assert compare({k:v.iloc[:350] for k,v in bars.items()})["runs"] == []
