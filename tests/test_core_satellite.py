from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest import core_satellite, execution_lab
from prism_trader.paper.shadow import momentum_replay


def test_core_cash_and_matched_exposure():
    static = dict.fromkeys("ABC", .32)
    inputs = dict(static={day:static for day in range(3)},
                  dynamic={day:dict.fromkeys("ABC", .16*day) for day in range(3)})
    saved = deepcopy(inputs)
    results = core_satellite.allocations(inputs, "SPY")
    assert saved == inputs
    assert list(results["buy_hold"]) == [0]
    for day, expected in enumerate((.60, .792, .984)):
        actual = results["core_dynamic"][day]
        assert actual["SPY"] == .6
        assert sum(actual.values()) == pytest.approx(expected)
        assert results["market_matched"][day]["SPY"] == pytest.approx(expected)
        assert sum(results["core_static"][day].values()) == pytest.approx(.984)
    with pytest.raises(ValueError):
        core_satellite.allocations(inputs, "A")
    inputs["dynamic"][0]["A"] = 1.
    with pytest.raises(ValueError):
        core_satellite.allocations(inputs, "SPY")


def test_execution_preserves_every_prior_book_and_uses_only_monthly_closes():
    pool = ["XLF.US","XLV.US","XLK.US","XLE.US","XLI.US"]
    bench = "SPY.US"
    dates = pd.bdate_range("2021-01-01", periods=220).date
    frames = {}
    for i,s in enumerate([*pool,bench]):
        series = 100 + np.sin(np.arange(len(dates))/9 + i)
        frames[s] = pd.DataFrame(dict(open=series, close=series, adj_close=series,
                                      dividend=0., split=1.), index=dates)
    replay = momentum_replay(frames, pool, bench)
    args = frames, pool, bench, replay
    base = execution_lab.compare(*args)
    runs = core_satellite.evaluate(*args)
    for k in base:
        assert runs[k] == base[k]
    for key in ("core_static","core_dynamic","market_matched","core_only"):
        for mode in runs[key].values():
            assert [o["day"] for o in mode["orders"] if o["fresh"]] == [
                d["execution"] for d in replay["decisions"] if d["execution"]]
    assert len(runs["buy_hold"]["whole"]["orders"]) == 1
