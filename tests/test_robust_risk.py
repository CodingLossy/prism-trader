from pathlib import Path
from runpy import run_path

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.robust_risk import risk_bounds

variants = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "robust_risk_lab.py"))["variants"]


@pytest.fixture
def bars():
    return pd.DataFrame(100., index=pd.bdate_range("2020-01-01", periods=125).date, columns=["X","Y"])


def test_adverse_mix_more_severe_than_either_complete_series(bars):
    other = bars.copy()
    bars.iloc[-6,0] = 110.
    other.iloc[-6,1] = 110.
    target = {"X":.25,"Y":.25}
    result = risk_bounds(bars, other, target, target)
    assert result == risk_bounds(other, bars, target, target)
    assert result["loss_before"] == pytest.approx(.5/11)
    assert result["loss_after"] == pytest.approx(.03)
    assert result["bounded"] == pytest.approx({"X":.165,"Y":.165})
    assert result["worst_start"] == str(bars.index[-6])
    assert result["worst_end"] == str(bars.index[-1])


def test_never_reintroduce_a_vetoed_symbol_or_redistribute_cash(bars):
    left, right = {"X":0., "Y":.2}, {"X":.3, "Y":.1}
    result = risk_bounds(bars,bars,left,right)
    assert result["multi"] == {"X":0., "Y":.1}
    assert result["loss_after"] == 0.
    assert result["worst_start"] is None
    assert risk_bounds(bars,bars,left,{"X":0.,"Y":0.})["multi"] == {"X":0., "Y":0.}


def test_old_volatility_and_future_invariance(bars):
    bars.iloc[:43:2,0] = 150.
    orders = {120: {"X":.3,"Y":.2}}
    books, log = variants(bars,bars,orders,orders)
    assert log[0]["volatility"]["60"] == log[0]["volatility"]["20"] == 0.
    assert log[0]["volatility"]["120"] * log[0]["vol_scale"] == pytest.approx(.15)
    assert books["vol20"] == orders
    assert books["multi"][120]["X"] < .3
    bars.iloc[121:] = 1.
    assert variants(bars,bars,orders,orders) == (books, log)


def test_incomplete_histories_and_invalid_targets(bars):
    target = {"X":.3}
    for f in (bars.iloc[:120],bars.assign(X=np.nan)):
        assert risk_bounds(f,f,target,target)["status"] == "unknown"
    with pytest.raises(ValueError):
        risk_bounds(bars,bars.iloc[::-1],target,target)
    for bad in [True, -1, 1.1, np.inf]:
        with pytest.raises(ValueError):
            risk_bounds(bars,bars,target,{"X":bad})
