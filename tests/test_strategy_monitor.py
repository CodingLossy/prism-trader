from copy import deepcopy
from datetime import date, timedelta

import pytest

from prism_trader.paper.shadow import demo
from prism_trader.paper.strategy_monitor import monitor


def test_distinguish_losing_less_from_making_money_and_cost_reversal():
    start = date(2025, 1, 1)

    def day(i):
        return (start + timedelta(days=i)).isoformat()

    def trial(net, fee=.001):
        return dict(net=net, cost=fee, double_cost=net-fee)

    def row(i):
        return dict(signal=day(i), as_of=day(i+20), horizon=20,
                    trials={"strategy:s": trial(.05 if i < 120 else -.019, .003),
                            "equal": trial(-.02), "benchmark": trial(.01), "ungated": trial(0.)})

    reviews = [row(i) for i in range(0, 240, 20)]
    reviews.extend([row(1), row(15), dict(row(0), horizon=5)])
    result = dict(end=day(240), reviews=reviews[::-1], decisions=[dict(session=day(239))])
    before, end = monitor(result)
    assert before["count"] == 11 and before["strategies"] == {}
    assert end["count"] == 12 and end["excluded"] == 2
    r = end["strategies"]["strategy:s"]
    assert r["recent"]["profitable"] == 0
    assert r["recent"]["vs_equal"] == pytest.approx(.001)
    assert r["recent"]["double_vs_equal"] == pytest.approx(-.001)
    assert r["recent"]["vs_benchmark"] == pytest.approx(-.029)
    assert r["change"] == pytest.approx(-.069)
    assert r["direction"] == "缩小"


def test_demo_no_rewriting_prior_reports_or_decisions():
    run = demo()
    original = deepcopy(run)
    history = monitor(run)
    assert run == original
    assert len(history[-1]["strategies"]) == 2
    last = max(r["as_of"] for r in run["reviews"] if r["horizon"] == 20)
    for r in run["reviews"]:
        if r["as_of"] == last:
            r["trials"]["strategy:63"]["net"] = 100.
    assert [r for r in history if r["as_of"] < last] == [r for r in monitor(run) if r["as_of"] < last]
    for a,b in zip(history[-1]["windows"], history[-1]["windows"][1:]):
        assert b[0] >= a[1]
