from copy import deepcopy
from pathlib import Path
from runpy import run_path

import pytest

from prism_trader.backtest.scorecard import compare, verdict, changed_positions, WINDOWS, MODES, COSTS


def reports():
    hashes = {s+".US":"a"*64 for s in ("SPY","XLF","XLK","XLI","XLE","XLV")}
    risk = {"sha256":{s:dict(yahoo=h,tencent="b"*64) for s,h in hashes.items()}}
    balance = {"sha256":hashes}
    keys = ("original","common","bounded","vol20","multi")
    row = dict(net_return=.2, max_drawdown=-.1, turnover=1.,
               orders=[dict(day="2020-01-03", fresh=True, shares={"A":1})])
    for window in WINDOWS:
        risk[window] = dict(decisions=[dict(day="2020-01-02", **{k:{"A":.3} for k in keys})],
                            trials=[dict(cost=c, mode=m, results={k:deepcopy(row) for k in keys})
                                    for c in COSTS for m in MODES])
        balance[window] = {str(c):dict(history=[dict(day="2020-01-02")],
                           results={k:{m:deepcopy(row) for m in MODES}
                                    for k in ("dynamic","inverse","parity","trend_risk")}) for c in COSTS}
    return risk,balance


def test_integrity_and_render():
    risk,balance = reports()
    assert all(len(rows)==24 for rows in compare(risk,balance).values())
    render = run_path(str(Path(__file__).resolve().parents[1]/"scripts"/"research_scorecard.py"))["render"]
    page = render(risk,balance)
    assert page.count("<table>") == 24 and page.count("未触发对照差异") == 6
    assert "__ROWS__" not in page and "<script" not in page


@pytest.mark.parametrize("problem", ["hash", "shared", "date", "duplicate", "nan"])
def test_fail_closed(problem):
    r,b = reports()
    if problem=="hash":
        b["sha256"]["SPY.US"] = "c"*64
    elif problem=="shared":
        b["early"]["10"]["results"]["trend_risk"]["whole"]["turnover"] = 9
    elif problem=="date":
        b["early"]["10"]["history"][0]["day"] = "2020-01-03"
    elif problem=="duplicate":
        r["early"]["trials"].append(r["early"]["trials"][0])
    else:
        r["early"]["trials"][0]["results"]["multi"]["net_return"] = float("nan")
    with pytest.raises(ValueError):
        compare(r,b)


def test_no_phantom_changes_and_negative_verdict():
    a = [dict(day="2020-01-03", fresh=True, shares={"X":10})]
    b = [dict(day="2020-01-03", fresh=True, shares={"X":10,"SPY":0})]
    assert changed_positions(a,b)==0
    b[0]["shares"]["X"] = 9
    assert changed_positions(a,b)==1
    rows = compare(*reports())["parity"]
    for row in rows:
        row["active"] = 1
    assert verdict(rows) == "需前瞻复核"
    rows[1]["draw"] = -.02
    assert verdict(rows) == "执行条件敏感"
    rows[0]["net"] = -.01
    assert verdict(rows) == "存在收益或回撤退步"


def regime_reports():
    risk, balance = reports()
    for window in WINDOWS:
        for cost in COSTS:
            results = balance[window][str(cost)]["results"]
            for key in ("dynamic", "inverse", "parity"):
                for mode, run in results[key].items():
                    gap = .01 if key == "parity" else 0.
                    if mode == "retry":
                        gap *= -2
                    run["net_return"] += gap
                    run["regimes"] = {
                        "up_low":dict(days=2, net_contribution=.2+gap, gap_contribution=gap,
                                      mean_daily=.1+gap/2, mean_edge=gap/2),
                        **{k:dict(days=0, net_contribution=0, gap_contribution=0, mean_daily=None,
                                  mean_edge=None) for k in ("up_high","weak_low","weak_high")}}
    return risk, balance


def test_regime_table_keeps_primary_and_alternatives_separate():
    from prism_trader.backtest.scorecard import allocation_attribution

    risk, balance = regime_reports()
    data = allocation_attribution(balance, "parity")
    assert data["early"]["up_low"] == dict(days=2, gap=.01, mean=.005, low=-.02, high=.01)
    assert data["late"]["weak_low"]["mean"] is None
    render = run_path(str(Path(__file__).resolve().parents[1]/"scripts"/"research_scorecard.py"))["render"]
    page = render(risk, balance)
    assert page.count("无观察") == 18 and "-2.00 至 +1.00" in page
    assert "+50.000" in page


@pytest.mark.parametrize("field,value", [
    ("days", True), ("days", 3), ("mean_daily", float("nan")), ("mean_edge", -.1),
    ("net_contribution", .3), ("gap_contribution", 0.)])
def test_regime_values_must_reconcile(field, value):
    from prism_trader.backtest.scorecard import allocation_attribution

    _, balance = regime_reports()
    balance["seen"]["20"]["results"]["parity"]["delayed"]["regimes"]["up_low"][field] = value
    with pytest.raises(ValueError):
        allocation_attribution(balance, "parity")


def test_no_partial_or_invented_regimes():
    from prism_trader.backtest.scorecard import allocation_attribution

    _, balance = regime_reports()
    row = balance["late"]["10"]["results"]["dynamic"]["whole"]
    row["regimes"]["weak_high"]["mean_daily"] = 0.
    with pytest.raises(ValueError):
        allocation_attribution(balance, "inverse")
    del row["regimes"]
    with pytest.raises(ValueError):
        allocation_attribution(balance, "parity")
