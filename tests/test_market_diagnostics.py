import numpy as np
import pandas as pd
import pytest

from prism_trader.paper.market_diagnostics import concentration, participation
from prism_trader.paper.shadow import replay


B, X, Y, Z = "SPY.US", "XLF.US", "XLK.US", "XLV.US"


def test_leader_uses_signal_close_then_entry_open_with_costs():
    days = pd.bdate_range("2024-01-01", periods=41).date
    prices = pd.DataFrame(100., columns=[X, Y, Z], index=days)
    prices.loc[days[20], Y] = 110.
    prices.loc[days[25], Y] = 120.
    opens = prices.copy()
    opens.loc[days[21], Y] = 150.
    result = participation(opens, prices, [X,Y,Z], 10)
    first = result["blocks"][0]
    assert first["leader"] == Y
    assert first["entry"] == days[21].isoformat()
    assert first["leader_net"] == pytest.approx(.8*.999/1.001 - 1)
    assert first["positive"] == 0
    assert result["blocks"][-1]["end"] == days[-1].isoformat()
    assert participation(opens.iloc[1:], prices.iloc[1:], [X,Y,Z], 10)["status"] == "unknown"
    prices.iloc[26:] = 999
    assert participation(opens, prices, [X,Y,Z], 10)["blocks"][0] == first


def test_connected_exposure_counts_shared_middle_once():
    # The two outer series each correlate with the middle, not with each other.
    a = np.tile([1., -1., 1., -1.], 15)
    b = np.tile([1., 1., -1., -1.], 15)
    returns = np.column_stack((a+.5*b, a, a-.5*b)) * .01
    frame = pd.DataFrame(np.vstack([np.ones(3), (1+returns).cumprod(axis=0)]), columns=[X,Y,Z])
    plan = dict(status="evaluated", positions={s: dict(target=.3) for s in frame})
    r = concentration(frame, plan)
    assert len(r["edges"]) == 2
    assert len(r["groups"]) == 1
    assert r["cash"] == pytest.approx(.5)
    assert r["target"] == pytest.approx(dict.fromkeys(frame, 1/6))
    assert concentration(frame.iloc[1:], plan)["status"] == "unknown"
    frame[Y] = 1.
    assert concentration(frame, plan)["status"] == "unknown"
    assert "target" not in concentration(frame, dict(status="paused"))


def test_cluster_control_preserves_exposure_and_original_replay():
    days = pd.bdate_range("2024-01-01", periods=70).date
    idx = np.arange(70)
    frame = pd.DataFrame({B:100+idx, X:100+idx+idx%2, Y:200+2*idx+2*(idx%2),
                          Z:100+idx+idx%3}, index=days)
    snapshots = {days[62]: {"s": {X:.3, Y:.3, Z:.3}}}
    args = frame.copy(), frame, snapshots, B, [X,Y,Z]
    base = replay(*args)
    report = replay(*args, diagnostics=True)
    assert report["reviews"] == base["reviews"]
    assert report["results"]["dynamic"] == base["results"]["dynamic"]
    assert report["decisions"][0]["concentration"]["target"] == pytest.approx({X:.25,Y:.25,Z:.3})
    for key in ("cluster", "cluster_matched"):
        assert report["results"][key]["turnover"] == pytest.approx(.8)
    assert report["results"]["cluster"]["net_return"] != report["results"]["cluster_matched"]["net_return"]
    frame.iloc[-1] = 1.
    assert replay(*args, diagnostics=True)["decisions"] == report["decisions"]
