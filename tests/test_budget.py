from dataclasses import replace
from types import SimpleNamespace

import pandas as pd
import pytest

from prism_trader.paper.budget import check_buy, estimate
from prism_trader.paper.risk import BudgetPolicy, RiskConfig

NOW = pd.Timestamp("2026-12-12T00:00:00Z")
CFG = RiskConfig(budget=BudgetPolicy(enabled=True))


def history():
    dates = pd.bdate_range(end="2026-12-11", periods=61, tz="UTC")
    closes = [100 + i % 2 for i in range(61)]
    frame = pd.DataFrame({"close": closes, "high": 102, "low": 98, "volume": 5000}, index=dates)
    return {"A.US": frame, "B.US": frame.copy()}


def size(**overrides):
    args = dict(symbol="A.US", lot=1, bars=history(), now=NOW, config=CFG, equity=100000,
                cash=100000, drawdown=0, holdings={})
    return estimate(**{**args, **overrides})


def test_drawdown_and_fees():
    result = size()
    assert result["atr14"] == 4 and result["stop"] == 92
    assert result["per_share_risk"] == pytest.approx(8.096)
    assert result["max_buy"] == 61
    assert result["estimated_risk"] <= 500 < result["estimated_risk"] + result["per_share_risk"]
    assert size(drawdown=-.075)["max_buy"] == 30
    assert size(drawdown=-.15)["max_buy"] == 0
    assert size(drawdown=-.2)["max_buy"] == 0
    assert size(holdings={"A.US": 60})["max_buy"] == 1


def test_cash_weight_lot_and_correlation():
    assert size(cash=1000)["max_buy"] == 9
    assert size(lot=20)["max_buy"] == 60
    assert size(config=replace(CFG, max_position_weight=.01))["max_buy"] == 10
    assert size(config=replace(CFG, max_order_notional={"US": 500}))["max_buy"] == 5
    assert size(holdings={"B.US": 298})["max_buy"] == 2
    assert size(holdings={"B.US": 300})["max_buy"] == 0
    assert size(holdings={"1.HK": 300})["max_buy"] == 61


def test_gap_range():
    bars = history()
    bars["A.US"].iloc[-1] = [110, 111, 109, 200]
    assert size(bars=bars)["atr14"] == pytest.approx((4*13 + 10)/14)


@pytest.mark.parametrize("bad", [{"atr_multiple": 0}, {"risk_fraction": float("nan")},
                                  {"correlation": 2}, {"cluster_weight": -1}, {"enabled": "false"}])
def test_settings(bad):
    with pytest.raises(ValueError):
        BudgetPolicy(**bad)


def test_unreliable_data():
    with pytest.raises(ValueError):
        size(now=NOW + pd.Timedelta(days=10))
    with pytest.raises(ValueError):
        size(now=NOW - pd.Timedelta(days=2))
    with pytest.raises(ValueError):
        size(holdings={"C.US": 1})
    bars = history()
    bars["B.US"].index -= pd.Timedelta(days=1)
    with pytest.raises(ValueError):
        size(bars=bars, holdings={"B.US": 1})
    bars["A.US"].iloc[-1, 0] = float("nan")
    with pytest.raises(ValueError):
        size(bars=bars)


def test_unsettled_orders():
    intent = SimpleNamespace(symbol="A.US", market="US", quantity=1, lot_size=1, currency="USD")
    account = SimpleNamespace(drawdown={"US": 0}, pending_orders=[{"market": "US"}])
    assert not check_buy(intent, account, CFG, history(), NOW, 100000, 100000, {})["passed"]
    account.pending_orders = []
    assert check_buy(intent, account, CFG, history(), NOW, 100000, 100000, {})["passed"]
