from math import fsum

import pandas as pd
import pytest

from prism_trader.paper.shadow import demo, replay


B, X, Y, Z = "SPY.US", "XLF.US", "XLK.US", "XLV.US"


def test_rejected_trade_measured_from_open_only_when_mature():
    days = pd.bdate_range("2025-02-03", periods=27).date
    closes = pd.DataFrame(100., index=days, columns=[B, X, Y, Z])
    opens = closes.copy()
    opens.loc[days[22], X] = 150.
    closes.loc[days[-1], X] = 120.
    snaps = {days[21]: {"one": {X: .3, Y: 0.}}}
    assert not replay(opens.iloc[:-1], closes.iloc[:-1], snaps, B, [X,Y,Z])["reviews"]
    result = replay(opens, closes, snaps, B, [X,Y,Z])
    review, = result["reviews"]
    assert review["execution"] == days[22].isoformat()
    assert list(review["positions"]) == [X]
    row = review["positions"][X]
    assert row["action"] == "skip"
    assert row["reference"] == "ungated"
    assert row["edges"]["ungated"] == pytest.approx(.0603)
    assert row["edges"]["unchanged"] == 0


@pytest.mark.parametrize("weight, action", [(0., "exit"), (.1, "reduce"), (.2, "hold"), (.3, "increase")])
def test_holding_exit_and_trade_costs(weight, action):
    days = pd.bdate_range("2025-02-03", periods=28).date
    closes = pd.DataFrame(100., index=days, columns=[B, X, Y, Z])
    closes.iloc[20:] = 110.
    opens = closes.copy()
    closes.loc[days[-1], X] = 99.
    # Account pays 0.0002 on entry. Preserve exact share count for the hold case.
    target = weight / .9998
    snaps = {days[21]: {"a": {X: .2}}, days[22]: {"a": {X: target}}}
    r = replay(opens, closes, snaps, B, [X,Y,Z])
    first, second = r["reviews"]
    assert first["positions"][X]["action"] == "enter"
    row = second["positions"][X]
    assert row["action"] == action
    assert row["costs"]["cash"] == pytest.approx(.0002 / .9998)
    assert row["edges"]["unchanged"] == pytest.approx(
        ((weight-.2)*(-.1) - abs(weight-.2)*.001) / .9998)
    if action == "hold":
        assert row["reference"] == "cash"
        assert row["edges"]["cash"] == pytest.approx((-.02 + .0002)/.9998)


def test_contributions_reconcile_every_mature_portfolio():
    result = demo()
    for review in result["reviews"]:
        rows = list(review["positions"].values())
        for label in ("chosen", "unchanged", "ungated"):
            assert fsum(r["net_contributions"][label] for r in rows) == pytest.approx(review[label])
            assert fsum(r["costs"][label] for r in rows) == pytest.approx(review["trials"][label]["cost"])
