import json

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.sector_lab import CAPITAL, SYMBOLS, compare, _metrics


@pytest.fixture
def bars():
    days = pd.bdate_range("2020-01-01", periods=560)
    return {sym: pd.DataFrame({"trade_date": days, "open": 100., "close": 100.})
            for sym in SYMBOLS}


def test_flat_costs_and_baselines(bars):
    report = compare(bars)
    json.dumps(report, allow_nan=False)
    assert len(report["runs"]) == 10
    for row in report["runs"]:
        entry = row["orders"][0]
        assert entry["execution"] == report["start"]
        assert row["rolling_252"]
        assert row["costs_usd"] == pytest.approx(-CAPITAL * row["net_return"])
        assert entry["cost"] == pytest.approx(.99 * CAPITAL * row["cost_bps"] / 10000)
        assert min(o["cash"] for o in row["orders"]) >= 0
        if row["model"] == "SPY":
            assert len(row["orders"]) == 1 and row["excess_spy"] == 0
        elif row["model"] == "equal":
            assert len(entry["targets"]) == 11 and row["excess_equal"] == 0
        else:
            assert entry["targets"] == dict.fromkeys(SYMBOLS[:3], .33)


def test_ranking_skips_recent_prices_and_never_includes_spy(bars):
    for k, sym in enumerate(SYMBOLS):
        bars[sym]["close"] += np.arange(560) * k
    def orders():
        return compare(bars)["runs"][2]["orders"]
    original = orders()
    first = original[0]
    assert set(first["targets"]) == set(SYMBOLS[-4:-1])
    dates = bars[SYMBOLS[0]].trade_date
    i = dates[dates == first["signal"]].index[0]
    assert first["execution"] == str(dates.iloc[i+1].date())
    assert dates.iloc[i].month != dates.iloc[i-1].month
    bars[SYMBOLS[0]].loc[i-4:, "close"] = 1e6
    assert orders()[0] == first
    assert orders()[1]["targets"] != original[1]["targets"]


@pytest.mark.parametrize("bad", [0., -1., np.nan, np.inf])
def test_invalid_prices(bars, bad):
    bars["SPY.US"].loc[30, "open"] = bad
    with pytest.raises(ValueError):
        compare(bars)


def test_no_silent_intersection(bars):
    assert compare({k: f.iloc[:350] for k, f in bars.items()})["runs"] == []
    bars["SPY.US"] = bars["SPY.US"].drop(100)
    with pytest.raises(ValueError):
        compare(bars)


def test_drawdown_and_capture():
    path = np.array([100., 110., 88., 110.])
    result = _metrics(path, path)
    assert result["recovery_sessions"] == 2
    assert result["max_drawdown"] == pytest.approx(-.2)
    assert result["up_capture"] == result["down_capture"] == 1
    assert _metrics(path[:-1], path[:-1])["recovery_sessions"] is None
