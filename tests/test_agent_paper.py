import json
from xml.etree import ElementTree

import pandas as pd
import pytest

from prism_trader.cli import main
from prism_trader.data.daily import DailySource
from prism_trader.markets import MARKETS, close_timestamp
from prism_trader.paper.agent import settle, status
from prism_trader.research.agent import publish


def fixture(root, code="US", count=22, picks=None):
    market = MARKETS[code]
    bench, stock = ("SPY.US", "A.US") if code == "US" else ("2800.HK", "700.HK")
    days = pd.bdate_range("2025-03-06", periods=count)
    dates = pd.DatetimeIndex([close_timestamp(d.date(), market) for d in days])
    bars = {s: pd.DataFrame(dict(open=100., high=120., low=90., close=110.), index=dates)
            for s in [bench, stock]}
    daily = DailySource("fixture", "ratio", "csv", bars)
    picks = [stock] if picks is None else picks
    stamp = dates[0].isoformat()
    record = dict(schema="prism.agent.v1", policy="knn20-v1", fresh=True, horizon=20,
                  market=code, session=str(days[0].date()), daily=daily.describe(),
                  as_of=stamp, decided_at=stamp, shortlist=picks, verdict="review" if picks else "wait",
                  decisions=[dict(symbol=s, action="candidate") for s in picks])
    path, digest = publish(record, root / "results/agent")
    return daily, dates, path, digest


def test_mobile_curve_only_exports_bounded_daily_returns(tmp_path):
    from prism_trader.mobile_api import summary

    daily, dates, _, _ = fixture(tmp_path, count=66)
    settle(None, daily, "US", {}, dates[-1], tmp_path)
    curves = summary(tmp_path, dates[-1])["paper_curves"]
    assert list(curves) == ["US"]
    points = curves["US"]
    assert len(points) == 61
    assert points[0][0] == str(dates[-61].date())
    assert points[-1][0] == str(dates[-1].date())
    assert all(len(p) == 3 and all(isinstance(v, float) for v in p[1:]) for p in points)
    assert "A.US" not in json.dumps(points)
    assert "paper_curves" not in summary(tmp_path, dates[0])


def test_no_same_day_fill_then_exit_and_replay(tmp_path):
    daily, dates, _, digest = fixture(tmp_path)

    def run(i):
        return settle(None, daily, "US", {}, dates[i], tmp_path)

    pending = run(0)["account"]
    assert pending["latest"] is None and pending["pending_session"] == "2025-03-06"
    entry = run(1)["account"]["latest"]
    buy, = entry["orders"]
    assert buy["sha256"] == digest and buy["quantity"] == 1998
    assert buy["price"] == 100.05 and buy["fee"] == 99.95
    assert buy["slippage"] == 99.90
    assert entry["cash"] == 800000.15
    assert entry["equity"] == 1019780.15
    assert entry["benchmark_return"] == .1
    assert entry["positions"]["A.US"]["age"] == 1
    assert run(19)["account"]["latest"]["positions"]["A.US"]["age"] == 19
    report = run(20)
    assert report["added"] == 1
    account = report["account"]
    assert account["latest"]["positions"] == {}
    sell = account["orders"][1]
    assert sell["price"] == 109.945 and sell["sha256"] == digest
    assert sell["realized"] == pytest.approx(account["latest"]["cash"]-1_000_000)
    assert len(account["curve"]) == 20 and run(20)["added"] == 0
    assert run(21)["account"]["latest"]["equity"] == account["latest"]["cash"]
    assert status("HK", tmp_path)["latest"] is None
    assert not (tmp_path / "data/paper").exists()


def test_hk_lot_and_missing_lot(tmp_path):
    daily, dates, _, _ = fixture(tmp_path, "HK")
    account = settle(None, daily, "HK", {"700.HK": 100}, dates[1], tmp_path)["account"]
    assert account["currency"] == "HKD" and account["orders"][0]["quantity"] == 1900
    assert account["orders"][0]["fee"] == 247.12
    other = tmp_path / "other"
    daily, dates, _, _ = fixture(other, "HK")
    report = settle(None, daily, "HK", {}, dates[1], other)
    assert report["account"]["orders"][0]["status"] == "cancelled"


def test_wait_and_missing_entry_do_not_buy_later(tmp_path):
    daily, dates, _, _ = fixture(tmp_path, picks=[])
    account = settle(None, daily, "US", {}, dates[2], tmp_path)["account"]
    assert account["latest"]["cash"] == 1_000_000 and not account["orders"]
    assert account["curve"][0]["excess_return"] == -.1
    other = tmp_path / "other"
    daily, dates, _, _ = fixture(other)
    daily.bars["A.US"].drop(index=dates[1], inplace=True)
    account = settle(None, daily, "US", {}, dates[3], other)["account"]
    cancel, = account["orders"]
    assert cancel["status"] == "cancelled" and not account["latest"]["positions"]


def test_reject_changes_and_missing_marks_atomically(tmp_path):
    daily, dates, path, _ = fixture(tmp_path)
    before = settle(None, daily, "US", {}, dates[1], tmp_path)["account"]
    daily.bars["A.US"].at[dates[1], "open"] = 95
    with pytest.raises(ValueError, match="拒绝改写"):
        settle(None, daily, "US", {}, dates[3], tmp_path)
    daily.bars["A.US"].at[dates[1], "open"] = 100
    daily.bars["A.US"].drop(index=dates[3], inplace=True)
    with pytest.raises(ValueError, match="持仓行情"):
        settle(None, daily, "US", {}, dates[4], tmp_path)
    path.write_bytes(path.read_bytes()+b" ")
    with pytest.raises(ValueError, match="原始决策"):
        settle(None, daily, "US", {}, dates[2], tmp_path)
    assert status("US", tmp_path) == before


@pytest.mark.parametrize("field,value", [
    ("preview", True), ("fresh", False), ("decided_at", "2025-03-07T14:30:00Z"),
    ("as_of", "2025-03-06T20:59:00Z"), ("shortlist", []), ("horizon", 2),
    ("daily", dict(source="other", adjust="ratio", kind="csv", frequency="1d")),
])
def test_only_compatible_published_decisions(tmp_path, field, value):
    daily, dates, path, _ = fixture(tmp_path)
    record = json.loads(path.read_bytes())
    record[field] = value
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        settle(None, daily, "US", {}, dates[2], tmp_path)
    assert not (tmp_path / "data").exists()


def test_readonly_cli_and_kill_switch(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["agent-paper", "--market", "US"]) == 0
    assert json.loads(capsys.readouterr().out)["latest"] is None
    assert not list(tmp_path.iterdir())
    switch = tmp_path / "data/paper/kill_switch.json"
    switch.parent.mkdir(parents=True)
    switch.write_text('{"active":true}')
    assert main(["agent-paper", "--market", "US", "--settle"]) == 1
    assert "熔断" in capsys.readouterr().out


def test_real_daily_agent_to_ledger_and_svg(tmp_path, monkeypatch, capsys):
    from prism_trader.research import agent

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "_utcnow", lambda: pd.Timestamp("2025-03-06T22:00Z"))
    (tmp_path / "bars.csv").write_text(
        "symbol,trade_date,source,adjust,open,high,low,close\n"
        "SPY.US,2025-03-06,fixture,ratio,100,110,95,101\n"
        "SPY.US,2025-03-07,fixture,ratio,100,110,95,105\n")
    assert main(["daily-agent", "--symbol", "A.US", "--daily-file", "bars.csv"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    cmd = ["agent-paper", "--market", "US"]
    assert main(cmd + ["--settle", "--daily-file", "bars.csv"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["added"] == 1
    assert result["account"]["latest"]["decision"]["sha256"] == receipt["sha256"]
    assert result["account"]["curve"][0]["benchmark_return"] == .05
    assert main(cmd + ["--chart", "curve.svg"]) == 0
    svg = ElementTree.parse(tmp_path / "curve.svg")
    assert len(svg.findall(".//{*}polyline")) == 2
    assert "SPY.US +5.00%" in "".join(svg.getroot().itertext())
    assert main(cmd + ["--chart", "curve.svg"]) == 1


def test_rank_capacity_no_pyramiding_and_missing_benchmark(tmp_path):
    symbols = [f"X{i}.US" for i in range(6)]
    daily, dates, path, _ = fixture(tmp_path, picks=symbols)
    for symbol in symbols:
        daily.bars[symbol] = daily.bars["A.US"].copy()
    signal = json.loads(path.read_bytes())
    stamp = dates[1].isoformat()
    signal.update(session=str(dates[1].date()), as_of=stamp, decided_at=stamp)
    publish(signal, path.parent)
    account = settle(None, daily, "US", {}, dates[2], tmp_path)["account"]
    assert list(account["latest"]["positions"]) == symbols[:5]
    assert account["latest"]["cash"] >= 0 and account["total_fees"] == 499.75
    assert sum(o["status"] == "cancelled" for o in account["orders"]) == 7
    daily.bars["SPY.US"].drop(index=dates[2], inplace=True)
    with pytest.raises(ValueError, match="基准交易日"):
        settle(None, daily, "US", {}, dates[3], tmp_path)
