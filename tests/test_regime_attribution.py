import numpy as np
import pytest

from prism_trader.backtest.regime_attribution import attribute, states


def test_before_open_excludes_current_return_and_future():
    levels = np.arange(100., 180.)
    labels = states(levels, 63)
    assert len(labels) == 16 and set(labels) == {"up_low"}
    levels[64] = 50.
    changed = states(levels, 63)
    assert list(changed[:3]) == ["up_low", "weak_high", "up_high"]
    levels[-1] = 999.
    np.testing.assert_equal(states(levels, 63), changed)
    assert set(states(np.ones(66), 63)) == {"weak_low"}


def test_exact_volatility_window_and_trend_boundary():
    levels = np.full(66, 100.)
    levels[42] = 50.
    assert states(levels, 63)[0] == "weak_low"
    levels[43] = 50.
    assert list(states(levels, 63)) == ["weak_high", "weak_low"]


def test_contributions_reconcile_including_empty_windows():
    labels = ["up_low","weak_high","up_low"]
    rows = attribute(labels, [100,120,90,108], [200,180,200,210])
    assert sum(r["gap_contribution"] for r in rows.values()) == pytest.approx(.03)
    assert sum(r["net_contribution"] for r in rows.values()) == pytest.approx(.08)
    assert rows["up_low"]["mean_edge"] == pytest.approx((.3+.15)/2)
    assert rows["weak_low"]["days"] == 0 and rows["weak_low"]["mean_edge"] is None
    for bad in (["bad"], []):
        with pytest.raises(ValueError):
            attribute(bad, [1.,1.], [1.,1.])
