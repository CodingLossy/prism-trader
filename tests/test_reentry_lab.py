from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.reentry_lab import _schedule, _simulate, compare
from prism_trader.paper.shadow import momentum_replay


POOL = ["XLF.US", "XLK.US", "XLI.US"]
B = "SPY.US"


def test_reentry_only_after_confirmation_with_frozen_monthly_selection():
    days = pd.bdate_range("2020-01-01", periods=135).date
    prices = pd.DataFrame(100., index=days, columns=[*POOL, B])
    prices.iloc[111:] = 110.
    def plan(i, budget, pick):
        rows = {s: dict(target=.3*budget if s == pick else 0.,
                        votes={"s": .3 if s == pick else 0.}) for s in POOL}
        return dict(session=days[i].isoformat(), mode="normal", status="evaluated",
                    positions=rows, budget=budget, stress=dict(target={pick:.3*budget}))
    decisions = [plan(100, 1., POOL[0]), plan(108, 0., POOL[1]), plan(130, 0., POOL[2])]
    books = _schedule(prices, POOL, B, decisions)
    assert books["gradual"][108][POOL[0]] == .15
    assert books["gradual"][108][POOL[1]] == 0
    assert not any(books["gradual"][130].values())
    assert list(books["fast"]) == [100,108,111,130]
    assert books["fast"][111][POOL[1]] == .15
    assert books["dynamic"][108][POOL[1]] == 0
    assert books["combined"][108] == books["gradual"][108]
    assert 111 not in books["combined"]
    assert not any(books["combined"][130].values())
    prices.iloc[132:] = 121.
    resumed = _schedule(prices, POOL, B, decisions)["combined"]
    assert list(resumed) == [100, 108, 130, 132]
    assert resumed[132][POOL[2]] == .15
    prices.iloc[132:] = 110.
    opens = prices.copy()
    opens.loc[days[112], POOL[1]] = 220.
    curve, info = _simulate(opens, prices, 100, books["fast"], 10)
    assert info["orders"][2]["execution"] == days[112].isoformat()
    assert curve[12]/curve[11]-1 == pytest.approx(-.075-.00015)
    assert not any(books["trend_risk"][100].values())


def test_baselines_reconcile_and_future_cannot_change_previous_orders():
    days = pd.bdate_range("2021-01-01", periods=290).date
    frames = {}
    for i, symbol in enumerate([*POOL, B]):
        p = 100 + 8*np.sin(np.arange(len(days))/7+i)
        frames[symbol] = pd.DataFrame({"open":p, "close":p}, index=days)
    def run():
        replay = momentum_replay(frames, POOL, B)
        return replay, compare(frames, POOL, B, replay)
    replay, original = run()
    assert len(original) == 6
    broken = deepcopy(replay)
    broken["results"]["static"]["turnover"] += .1
    with pytest.raises(ValueError, match="复算"):
        compare(frames, POOL, B, broken)
    for frame in frames.values():
        frame.iloc[-20:] = 1.
    _, altered = run()
    def early(row):
        return [o for o in row["orders"] if o["execution"] < days[-20].isoformat()]
    for k in original:
        assert early(original[k]) == early(altered[k])


def test_warmup_not_in_account_and_annual_returns_link():
    days = pd.bdate_range("2019-01-01", "2021-03-31").date
    frames = {}
    for i, symbol in enumerate([*POOL, B]):
        p = 100 + np.arange(len(days)) * (i+1) * .05
        frames[symbol] = pd.DataFrame({"open":p, "close":p}, index=days)
    start = next(i for i, day in enumerate(days) if day.year == 2020)
    replay = momentum_replay(frames, POOL, B, first_signal=days[start])
    assert replay["start"] == days[start].isoformat()
    assert not replay["reviews"][0]["signal"] < replay["start"]
    assert all(row["current"] == 0 for row in replay["decisions"][0]["positions"].values())
    for result in compare(frames, POOL, B, replay).values():
        assert result["orders"][0]["execution"] == days[start+1].isoformat()
        assert set(result["annual"]) == {"2020", "2021"}
        assert np.prod([1+r for r in result["annual"].values()]) == pytest.approx(1+result["net_return"])
    for invalid in (days[0], days[start+1]):
        with pytest.raises(ValueError, match="预热"):
            momentum_replay(frames, POOL, B, first_signal=invalid)
