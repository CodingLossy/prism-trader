import json
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from prism_trader.paper.decision import decide, strategy_weights
from prism_trader.paper.shadow import demo, replay

B = "SPY.US"
A = "XLF.US"
POOL = [A, "XLE.US", "XLK.US", "XLI.US", "XLV.US"]


@pytest.fixture
def prices():
    return pd.DataFrame(100., index=pd.bdate_range("2025-01-02", periods=25).date, columns=[B, *POOL])


def plan(prices, **kwargs):
    args = dict(session=prices.index[-1], closes=prices, benchmark=B, universe=POOL,
                strategies={"only": {A: .8}}, held={A: .2})
    return decide(**{**args, **kwargs})


def test_cash_overrides_even_one_strong_candidate(prices):
    prices.loc[prices.index[-1], [A, B]] = 200
    result = plan(prices)
    assert result["cash"] == 1
    assert result["positions"][A]["action"] == "exit"
    assert plan(prices, held={})["positions"][A]["action"] == "skip"
    prices.iloc[-2:] = 120
    prices.loc[prices.index[-1], B] = 90
    assert plan(prices)["cash"] == 1


def test_recovery_confirmation_and_reduction(prices):
    prices.iloc[-1] = 120
    assert plan(prices, held={})["budget"] == .5
    prices.iloc[-2] = 110
    assert plan(prices, held={})["positions"][A]["action"] == "enter"
    assert plan(prices)["positions"][A]["target"] == .33
    assert plan(prices)["positions"][A]["action"] == "increase"
    prices.loc[prices.index[-1], POOL[2:]] = 90
    result = plan(prices, strategies={"s": {A: .3}})
    assert result["budget"] == .5
    assert result["positions"][A]["action"] == "reduce"
    assert result["cash"] == pytest.approx(.85)


def test_equal_sleeves_do_not_recycle_cash_or_bypass_halt(prices):
    prices.iloc[-2:] = 120
    mix = {"one": {A: .4}, "two": {POOL[1]: .6}}
    result = plan(prices, strategies=mix)
    assert result["positions"][A]["action"] == "hold"
    assert result["cash"] == .5
    limited = plan(prices, strategies=mix, mode="close_only")
    assert limited["positions"][POOL[1]]["target"] == 0
    assert plan(prices, mode="close_only")["positions"][A]["target"] == .2
    assert "positions" not in plan(prices, mode="halt")
    assert plan(prices, strategies={"s": {A: 0}})["cash"] == 1


def test_unknown_does_not_liquidate(prices):
    for frame in [prices.iloc[:21], prices.iloc[::-1], prices.drop(columns=A),
                  prices.assign(**{A: np.nan}), prices.assign(**{B: -1.})]:
        assert plan(frame)["status"] == "unknown"
    assert plan(prices, session=prices.index[-1]+timedelta(days=1))["status"] == "unknown"
    assert "positions" not in plan(prices, strategies={"missing": {}})


@pytest.mark.parametrize("weights", [{A: -.1}, {A: np.inf}, {A: True}, {"700.HK": .1},
                                     {A: .6, POOL[1]: .5}])
def test_reject_invalid_exposure(prices, weights):
    with pytest.raises(ValueError):
        plan(prices, strategies={"x": weights})


def test_signal_adapter_requires_all_names_and_same_session(prices):
    day = prices.index[-1]
    row = dict(symbol=A, market="US", last_date=day.isoformat(), target_weight=.4)
    assert strategy_weights([row], "US", day, [A]) == {A: .4}
    for rows in ([], [row, row], [dict(row, last_date="2000-01-01")]):
        with pytest.raises(ValueError):
            strategy_weights(rows, "US", day, [A])
    with pytest.raises(ValueError):
        strategy_weights([row], "US", day, POOL)


def test_shadow_gap_fees_and_last_signal(prices):
    prices.iloc[-4:] = 120
    opens = prices.copy()
    opens.loc[opens.index[-2], A] = 150
    snapshots = {d: {"a": {A: .3}} for d in prices.index[[-3, -1]]}
    r = replay(opens, prices, snapshots, B, POOL)
    assert r["decisions"][0]["execution"] == prices.index[-2].isoformat()
    assert r["decisions"][-1]["execution"] is None
    assert r["results"]["dynamic"]["net_return"] == pytest.approx(.3*(120/150-1)-.0003)
    assert r["results"]["cash"]["net_return"] == 0
    assert r["results"]["static"] == r["results"]["dynamic"]
    prices.iloc[-1] = 1
    assert replay(opens, prices, snapshots, B, POOL)["decisions"][0] == r["decisions"][0]


def test_no_silent_strategy_removal(prices):
    with pytest.raises(ValueError):
        replay(prices, prices, {prices.index[-3]: {"one": {A: .2}},
                                prices.index[-1]: {"two": {A: .1}}}, B, POOL)


def test_demo_is_reproducible():
    result = demo()
    assert json.dumps(result, allow_nan=False) == json.dumps(demo(), allow_nan=False)
    assert {d["budget"] for d in result["decisions"]} == {0, .5, 1}


def test_counterfactuals_mature_only_at_horizon_and_ignore_intervening_trades():
    days = pd.bdate_range("2025-01-02", periods=82).date
    closes = pd.DataFrame(100., index=days, columns=[B, *POOL])
    opens = closes.copy()
    # Flat market vetoes the first candidate. A later recovery must not rewrite it.
    closes.iloc[22:] = 110
    opens.iloc[23:] = 110
    snapshots = {d: {"s": {A: .3}} for d in days[[21, 23]]}
    short = replay(opens.iloc[:26], closes.iloc[:26], snapshots, B, POOL)
    assert not short["reviews"]
    r = replay(opens, closes, snapshots, B, POOL)
    assert r["decisions"][:2] == short["decisions"]
    first = [a for a in r["reviews"] if a["signal"] == days[21].isoformat()]
    assert [a["horizon"] for a in first] == [5, 20, 60]
    assert first[0]["as_of"] == days[26].isoformat()
    for outcome in first:
        assert outcome["chosen"] == outcome["unchanged"] == 0
        assert outcome["ungated"] == pytest.approx(.03 - .0003)
    assert len(r["reviews"]) == 5


def test_counterfactual_exit_pays_fee_once():
    days = pd.bdate_range("2025-01-02", periods=30).date
    closes = pd.DataFrame(100., index=days, columns=[B, *POOL])
    closes.iloc[20:22] = 110
    opens = closes.copy()
    closes.iloc[24:, 1] = 80
    snapshots = {d: {"s": {A: .3}} for d in days[[21, 22]]}
    r = replay(opens, closes, snapshots, B, POOL)
    assert r["decisions"][1]["positions"][A]["action"] == "exit"
    outcome = r["reviews"][1]
    assert outcome["chosen"] == pytest.approx(-.0003/.9997)
    assert outcome["unchanged"] == pytest.approx(-.06/.9997)


def test_existing_global_signal_snapshot_flows_into_advisory_only():
    from prism_trader.backtest.strategies import get_strategy
    from prism_trader.paper.engine import compute_global_tsmom_signals

    dates = pd.bdate_range("2023-01-01", periods=260, tz="UTC") + pd.Timedelta(hours=21)
    names = [*POOL, "SHV.US"]
    bars = {sym: pd.DataFrame({"close": 100 + np.arange(len(dates)) * k / 50},
                               index=dates) for k, sym in enumerate(reversed(names))}
    rows = compute_global_tsmom_signals(bars, names, get_strategy("global_tsmom").resolve(None),
                                         now_utc=dates[-1])
    weights = strategy_weights(rows, "US", dates[-1].date(), names)
    closes = pd.DataFrame({s: b.close.values for s, b in bars.items()}, index=dates.date)
    closes[B] = np.arange(len(dates)) + 100
    result = plan(closes, strategies={"global": weights})
    assert result["status"] == "evaluated"
    assert set(result["positions"]) == set(names)
    assert sum(d["target"] for d in result["positions"].values()) <= 1


def test_evidence_as_of_same_open_costs_and_veto():
    days = pd.bdate_range("2025-01-02", periods=35).date
    opens = pd.DataFrame(100., index=days, columns=[B, *POOL])
    closes = opens.copy()
    closes.loc[days[26], A] = 110
    snapshots = {d: {"pick": {A: .3}, "flat": {A: 0.}} for d in days[[21, 25, 26]]}
    r = replay(opens, closes, snapshots, B, POOL)
    before, mature = r["decisions"][1:]
    assert before["evidence"]["5"]["count"] == 0
    assert mature["evidence"]["5"]["count"] == 1
    assert mature["evidence"]["20"]["comparisons"] == {}
    pick = mature["evidence"]["5"]["comparisons"]["strategy:pick"]
    assert pick["gross_edge"] == pytest.approx(.015)
    assert pick["extra_cost"] == pytest.approx(.00015)
    assert pick["double_cost_edge"] == pytest.approx(.0147)
    assert pick["vs_benchmark"] == pytest.approx(.03068)
    assert mature["cash"] == 1
    assert r["reviews"][0]["trials"]["equal"]["turnover"] == pytest.approx(.98)
    closes.iloc[27:] = 999
    assert replay(opens, closes, snapshots, B, POOL)["decisions"] == r["decisions"]
