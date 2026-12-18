import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import main
from prism_trader.data.daily import DailySource
from prism_trader.markets import HK, US
from prism_trader.research import agent

NOW = pd.Timestamp("2025-05-09 21:00Z")


def prices(count=950):
    dates = pd.bdate_range(end="2025-05-09", periods=count, tz=US.tz) + pd.Timedelta(hours=16)
    x = np.arange(count)
    c = 100 + x * .02 + np.sin(x / 10)
    return pd.DataFrame(dict(open=c, high=c+1, low=c-1, close=c), index=dates.tz_convert("UTC"))


def test_single_snapshot_future_and_missing_data():
    history = prices()
    future = history.copy()
    future.loc[NOW + pd.Timedelta(days=3)] = [1, 2, 1, 2]
    bars = {"SPY.US": history, "A.US": future}
    daily = DailySource(bars=bars)
    report = agent.research(None, daily, ["a.us", "A.US", "B.US"], NOW)
    assert report["fresh"] and report["daily"]["available"] == 2
    assert report["session"] == "2025-05-09"
    a, b = report["decisions"]
    assert a["samples"] == 15 and a["validation"]["periods"] > 0
    assert b["action"] == "wait" and b["reasons"]
    json.dumps(report, allow_nan=False)
    bars["A.US"] = history
    assert agent.research(None, daily, ["A.US", "B.US"], NOW) == report
    bars["A.US"] = history.drop(history.index[-5])
    row = agent.research(None, daily, ["A.US"], NOW)["decisions"][0]
    assert row["action"] == "wait" and "samples" not in row


def test_screen_requires_every_gate(monkeypatch):
    metrics = dict(periods=20, analogs=dict(crps_day20=.01), baseline=dict(crps_day20=.02))
    fan = dict(p10=[-.05], p50=[.03], p90=[.06])
    result = dict(status="ok", validation=metrics, cases=[], analogs=dict(n=15, fan=fan),
                  baseline=dict(fan=dict(p50=[.01])))
    monkeypatch.setattr(agent.analog, "analyze", lambda _: result)
    frame = prices(30)
    assert agent.evaluate("A.US", frame, [])["action"] == "candidate"
    assert agent.evaluate("A.US", frame, ["risk"])["action"] == "wait"
    metrics["periods"] = 19
    assert agent.evaluate("A.US", frame, [])["action"] == "wait"
    metrics["periods"] = 20
    metrics["analogs"]["crps_day20"] = .02
    assert agent.evaluate("A.US", frame, [])["action"] == "wait"
    metrics["analogs"]["crps_day20"] = .01
    fan["p10"] = [-.11]
    assert agent.evaluate("A.US", frame, [])["action"] == "wait"


def test_windows_and_market_boundaries(tmp_path, monkeypatch):
    assert agent.session_window(pd.Timestamp("2025-05-12 13:29Z"), US) == NOW.date()
    assert agent.session_window(pd.Timestamp("2025-05-12 13:30Z"), US) is None
    assert agent.session_window(pd.Timestamp("2025-05-09 08:00Z"), HK) == NOW.date()
    daily = DailySource(bars={"SPY.US": prices(10)})
    for symbols in [["A.US", "700.HK"], ["SPY.US"], ["700.HK"]]:
        with pytest.raises(ValueError):
            agent.research(None, daily, symbols, NOW)
    clock = iter([NOW, pd.Timestamp("2025-05-12 13:30Z")])
    monkeypatch.setattr(agent, "_utcnow", lambda: next(clock))
    with pytest.raises(ValueError, match="preview"):
        agent.run(None, daily, ["A.US"], tmp_path)
    assert not list(tmp_path.iterdir())


def test_publish_once_even_with_concurrent_writers(tmp_path):
    def attempt(i):
        try:
            return agent.publish(dict(market="US", session="2025-05-09", id=i), tmp_path)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = list(filter(None, pool.map(attempt, range(4))))
    (path, digest), = winners
    assert list(tmp_path.iterdir()) == [path]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert attempt(5) is None and json.loads(path.read_bytes())["id"] < 4


def test_cli_preview(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "_utcnow", lambda: NOW)
    path = tmp_path / "demo.csv"
    path.write_text("symbol,trade_date,source,adjust,open,high,low,close\n"
                    "SPY.US,2020-01-02,demo,ratio,1,2,1,2\n")
    assert main(["daily-agent", "--daily-file", str(path), "--symbol", "A.US", "--preview"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["preview"] and report["verdict"] == "wait" and not report["fresh"]
    assert report["daily"]["source"] == "demo" and not (tmp_path / "results").exists()


def test_pool_records_wait_without_overwrite(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent, "_utcnow", lambda: NOW)
    (tmp_path / "pool.toml").write_text('[pools.test]\nsymbols=["SPY.US","A.US","700.HK"]')
    (tmp_path / "daily.csv").write_text("symbol,trade_date,source,adjust,open,high,low,close\n"
                                       "SPY.US,2025-05-09,demo,ratio,1,2,1,2\n")
    args = ["--pools-file", "pool.toml", "daily-agent", "--daily-file", "daily.csv",
            "--pool", "test", "--market", "US"]
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    path = tmp_path / "results/agent/US-2025-05-09.json"
    record = json.loads(path.read_bytes())
    assert record["verdict"] == "wait" and record["decided_at"] == NOW.isoformat()
    assert [r["symbol"] for r in record["decisions"]] == ["A.US"]
    assert main(args) == 1
    assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["sha256"]
