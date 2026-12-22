from math import fsum

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.risk_balance import allocation, capped, equal_risk


def test_equal_risk_includes_covariance_and_permutation_invariance():
    cov = np.array([[1., .6, .2], [.6, 2., -.1], [.2, -.1, 3.]])
    w = equal_risk(cov)
    contributions = w*(cov@w)
    assert contributions/contributions.sum() == pytest.approx([1/3]*3)
    assert equal_risk(cov[::-1,::-1]) == pytest.approx(w[::-1])
    assert equal_risk(np.diag([1.,4.])) == pytest.approx([2/3,1/3])


def test_capped_repeated_redistribution():
    assert capped(np.array([100.,9.,1.]), .96, .33) == pytest.approx([.33,.33,.30])
    with pytest.raises(ValueError):
        capped(np.ones(2), .96, .33)


@pytest.fixture
def inputs():
    dates = pd.bdate_range("2023-01-02",periods=61).date
    moves = np.random.default_rng(7).normal(size=(61,4))*[.001,.01,.02,.02]
    prices = pd.DataFrame(100*(1+moves).cumprod(axis=0),index=dates,columns=list("ABCD"))
    plan = dict(status="evaluated",mode="normal",session=str(dates[-1]),budget=.5,
                positions={s:dict(target=.16 if s!="D" else 0.) for s in prices})
    return plan,prices


def test_preserve_cash_total_and_limit(inputs):
    plan,prices = inputs
    result = allocation(plan,prices)
    for key in ("inverse","parity"):
        assert result[key]["D"] == 0
        assert fsum(result[key].values()) == pytest.approx(.48)
        assert max(result[key].values()) <= .165
        assert result["diagnostics"][key]["capped"] >= 1
        assert fsum(result["diagnostics"][key]["risk_share"].values()) == pytest.approx(1.)
    cash = dict(plan, budget=0, positions={"A":dict(target=0.)})
    assert allocation(cash,prices)["status"] == "cash"


def test_fallback_and_no_future_or_halt_override(inputs):
    plan,prices = inputs
    for frame in [prices.iloc[-60:],prices.assign(A=100.),prices.assign(B=np.nan)]:
        result = allocation(plan,frame)
        assert result["status"] == "insufficient"
        assert result["parity"]["A"] == .16
    with pytest.raises(ValueError):
        allocation(plan,prices.iloc[:-1])
    for mode in ("halt","close_only"):
        with pytest.raises(ValueError):
            allocation(dict(plan,mode=mode),prices)
