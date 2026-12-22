import pandas as pd
import pytest

from prism_trader.paper.shadow import replay
from prism_trader.paper.stress import stress_decision


B, X, Y, Z = "SPY.US", "XLF.US", "XLK.US", "XLV.US"


@pytest.fixture
def inputs():
    days = pd.bdate_range("2025-01-02", periods=65).date
    frame = pd.DataFrame(100., index=days, columns=[B, X, Y, Z])
    frame.iloc[5, 1:3] = [70., 110.]
    frame.iloc[-2:] = 105.
    return dict(session=days[-1], closes=frame, benchmark=B, universe=[X, Y, Z],
                held={X: .2}, strategies={"a": {X: .3, Y: .3}}, loss_limit=.03)


def test_joint_dates_offsets_and_cap(inputs):
    r = stress_decision(**inputs)
    assert r["current"]["loss"] == pytest.approx(.06)
    assert r["proposed"]["loss"] == pytest.approx(.06)
    assert r["proposed"]["contributions"] == pytest.approx({X: .09, Y: -.03})
    assert r["proposed"]["end"] == inputs["closes"].index[5].isoformat()
    assert r["target"] == pytest.approx({X: .15, Y: .15})
    assert r["cash"] == pytest.approx(.7)
    assert r["loss"] == pytest.approx(.03)


def test_veto_close_only_and_missing_data(inputs):
    assert "target" not in stress_decision(**inputs, mode="halt")
    r = stress_decision(**inputs, mode="close_only")
    assert r["target"] == pytest.approx({X: .1, Y: 0})
    inputs["closes"].iloc[-1, 0] = 90
    assert stress_decision(**inputs)["cash"] == 1
    inputs["held"] = {}
    assert stress_decision(**inputs)["loss"] == 0
    inputs["closes"] = inputs["closes"].iloc[1:]
    r = stress_decision(**inputs)
    assert r["status"] == "unknown" and "target" not in r


@pytest.mark.parametrize("bad", [True, 0, -1, 2, float("nan")])
def test_invalid_limit(inputs, bad):
    with pytest.raises(ValueError):
        stress_decision(**dict(inputs, loss_limit=bad))


def test_separate_book_next_open_and_future_independence(inputs):
    frame = inputs["closes"]
    # Keep the shock inside both trailing windows.
    frame.iloc[6] = frame.iloc[5]
    day = frame.index[-1]
    days = pd.bdate_range(day, periods=3).date
    frame.loc[days[1]] = 120.
    frame.loc[days[2]] = 130.
    opens = frame.copy()
    opens.loc[days[1]] = 150.
    snapshots = {d: inputs["strategies"] for d in days[:2]}
    args = opens, frame, snapshots, B, [X, Y, Z]
    result = replay(*args, loss_limit=.03)
    base = replay(*args)
    assert result["reviews"] == base["reviews"]
    for name, metrics in base["results"].items():
        assert result["results"][name] == metrics
    assert result["decisions"][0]["execution"] == days[1].isoformat()
    expected_weight = .15 * 120 / 150 / (.7 - .0003 + .3 * 120 / 150)
    stress = result["decisions"][1]["stress"]
    assert stress["current"]["loss"] == pytest.approx(expected_weight * .2)
    frame.loc[days[2]] = 1
    assert replay(*args, loss_limit=.03)["decisions"] == result["decisions"]



def test_oldest_shock_expires(inputs):
    frame = inputs["closes"]
    day = pd.bdate_range(frame.index[-1], periods=2).date[-1]
    frame.loc[day] = 105.
    r = stress_decision(**dict(inputs, session=day))
    assert r["scale"] == 1 and r["proposed"]["loss"] == 0
