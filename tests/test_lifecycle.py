from datetime import date, timedelta
from math import fsum

import pandas as pd
import pytest

from prism_trader.paper.lifecycle import Lifecycle
from prism_trader.paper.shadow import demo, replay


def observation(i, net, edge, doubled=None):
    start = date(2023, 1, 1) + timedelta(days=i*30)
    return dict(horizon=20, signal=start.isoformat(), as_of=(start + timedelta(days=30)).isoformat(),
                trials={"strategy:a": dict(net=net, double_cost=net if doubled is None else doubled),
                        "equal": dict(net=net-edge, double_cost=net-edge)})


def test_new_disjoint_evidence_required_to_pause_and_restore():
    tracker = Lifecycle(["a"])
    for i in range(11):
        tracker.observe(observation(i, -.02, -.01))
    assert tracker.scales["a"] == 1
    tracker.observe(observation(11, -.02, -.01))
    assert tracker.scales["a"] == .5
    for i in range(3):
        tracker.observe(observation(11, -.02, -.01))
        tracker.observe(dict(observation(12, -.02, -.01), horizon=5))
    assert tracker.count == 12
    first = tracker.allocation(dict(status="evaluated", positions={}, budget=1))
    for index, (net, edge, doubled, expected) in enumerate([
            (-.02, -.01, -.02, 0), (-.01, .02, -.01, 0),
            (.03, .01, .015, 0), (.03, .01, .025, .5), (.03, .01, .025, 1)]):
        for j in range(3):
            tracker.observe(observation(12 + index*3+j, net, edge, doubled))
        assert tracker.scales["a"] == expected
    assert first["scales"]["a"] == first["assessments"]["a"]["scale"] == .5


def test_no_recycling_or_risk_override():
    tracker = Lifecycle(["a","b"])
    tracker.scales["a"] = 0.
    for status in ("paused", "unknown"):
        assert "target" not in tracker.allocation(dict(status=status))
    for cap, expected in [(0., 0.), (.02, .02), (.2, .05)]:
        plan = dict(status="evaluated", budget=.5,
                    positions={"X": dict(target=cap, votes={"a": .6, "b": .2})})
        assert tracker.allocation(plan)["target"]["X"] == pytest.approx(expected)


def test_matched_book_same_exposure_and_mature_dates_only():
    r = demo()
    different = False
    for d in r["decisions"]:
        book = d["lifecycle"]
        assert not book["last_close"] or book["last_close"] <= d["session"]
        assert fsum(book["target"].values()) == pytest.approx(fsum(book["matched"].values()))
        for symbol, weight in book["target"].items():
            assert 0 <= weight <= d["positions"][symbol]["target"]
            if abs(weight - book["matched"][symbol]) > 1e-8:
                different = True
    assert different
    assert all(k in r["results"] for k in ("dynamic", "matched", "lifecycle"))


def test_original_curves_unchanged_and_later_data_cannot_rewrite_decisions():
    days = pd.bdate_range("2023-01-02", periods=310).date
    pool = ["XLF.US", "XLK.US", "XLV.US"]
    frame = pd.DataFrame({s: [100 + i * slope for i in range(len(days))]
                          for s, slope in zip(["SPY.US", *pool], [.2, -.1, .2, .3])}, index=days)
    snapshots = {d: {"a": {pool[0]: .3}} for d in days[25:290:20]}
    args = frame, frame, snapshots, "SPY.US", pool
    original = replay(*args)
    test = replay(*args, lifecycle=True)
    assert test["reviews"] == original["reviews"]
    assert test["decisions"][-1]["lifecycle"]["scales"]["a"] == .5
    for name, metrics in original["results"].items():
        assert test["results"][name] == metrics
    frame.iloc[290:] = 1.
    assert replay(*args, lifecycle=True)["decisions"] == test["decisions"]
