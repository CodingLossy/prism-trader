import asyncio
import json
import sqlite3

import pandas as pd
import pytest

from prism_trader.cli import main
from prism_trader.data.daily import DailySource
from prism_trader.markets import US, close_timestamp
from prism_trader.mcp_server import build_server
from prism_trader.paper.agent import settle
from prism_trader.research.agent import publish
from prism_trader.research.agent_review import recurring, review


def scenario(root, end=21):
    dates = pd.DatetimeIndex([close_timestamp(d.date(), US)
                              for d in pd.bdate_range("2025-01-06", periods=22)])
    bars = {s: pd.DataFrame(dict(open=100., high=120., low=75., close=100.), index=dates)
            for s in ("SPY.US", "PRIVATE.US", "LOSS.US", "OTHER.US")}
    bars["PRIVATE.US"].at[dates[20], "close"] = 100.1
    bars["LOSS.US"].at[dates[20], "close"] = 80.
    bars["OTHER.US"].at[dates[21], "close"] = 115.
    daily = DailySource("local", "ratio", "csv", bars)
    paths = []
    for i, picks in [(0, ["PRIVATE.US", "LOSS.US"]), (1, ["PRIVATE.US", "OTHER.US"]),
                     (2, []), (end, [])]:
        stamp = dates[i].isoformat()
        rows = [dict(symbol=s, action="candidate", reasons=["never share text"], p10=-.1,
                     p50=.04, p90=.12, baseline_p50=.01) for s in picks]
        if not picks:
            rows.append(dict(symbol="PRIVATE.US", action="wait"))
        report = dict(schema="prism.agent.v1", policy="knn20-v1", horizon=20, fresh=True,
                      market="US", session=str(dates[i].date()), as_of=stamp, decided_at=stamp,
                      daily=daily.describe(), verdict="review" if picks else "wait",
                      shortlist=picks, decisions=rows, radar=dict(volatility_percentile=.2 if i == 0 else .8))
        paths.append(publish(report, root / "results/agent")[0])
    settle(None, daily, "US", {}, dates[end], root)
    return paths


def test_complete_trades_and_cost_flips(tmp_path, monkeypatch, capsys):
    scenario(tmp_path)
    monkeypatch.chdir(tmp_path)
    ledger = tmp_path / "data/agent-paper/US.sqlite"
    before = ledger.read_bytes()
    assert main(["agent-review", "--market", "US", "--details"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["pending"]
    assert report["counts"] == dict(candidate_days=2, wait_days=1, missing_days=18,
                                    cancelled=1, open_trades=0)
    stats = report["quality"]
    assert stats["closed"] == stats["forecast_count"] == 3
    assert stats["net_wins"] == stats["cost_flips"] == 1
    assert stats["below_p10"] == stats["above_p90"] == 1
    assert stats["coverage80"] == pytest.approx(1/3)
    assert stats["median_mae"] == pytest.approx((.039+.24+.11)/3)
    assert stats["baseline_mae"] == pytest.approx((.009+.21+.14)/3)
    assert report["by_volatility"]["low"]["closed"] == 2
    assert report["by_volatility"]["high"]["net_wins"] == 1
    trade = report["trades"][0]
    assert trade["symbol"] == "PRIVATE.US" and trade["gross"] > 0 > trade["net"]
    assert ledger.read_bytes() == before


def test_unsettled_not_losses_and_tamper_detection(tmp_path):
    paths = scenario(tmp_path, end=19)
    report = review("US", tmp_path)
    assert report["counts"]["open_trades"] == 3
    assert report["quality"]["closed"] == 0
    assert report["quality"]["mean_net"] is report["quality"]["coverage80"] is None
    assert "trades" not in report
    paths[2].write_bytes(paths[2].read_bytes() + b" ")
    with pytest.raises(ValueError, match="摘要"):
        review("US", tmp_path)


def test_reject_mismatched_fill(tmp_path):
    scenario(tmp_path)
    with sqlite3.connect(tmp_path / "data/agent-paper/US.sqlite") as conn:
        day, raw = conn.execute("SELECT day,snapshot FROM ledger ORDER BY day DESC LIMIT 1").fetchone()
        record = json.loads(raw)
        record["orders"][0]["realized"] += 1
        conn.execute("UPDATE ledger SET snapshot=? WHERE day=?", (json.dumps(record), day))
    with pytest.raises(ValueError, match="对账"):
        review("US", tmp_path)


def test_mcp_aggregate_only(tmp_path):
    server = build_server(tmp_path)

    def call():
        reply = asyncio.run(server.call_tool("agent_review", {"market": "US"}))
        assert not reply.is_error
        return json.loads(reply.content[0].text)

    assert call()["status"] == "missing"
    paths = scenario(tmp_path)
    data = call()
    assert data["quality"]["closed"] == 3
    current, previous = data["weeks"]
    assert current["week_start"] == "2025-02-03" and current["sessions"] == 2
    assert previous["week_start"] == "2025-01-27" and previous["sessions"] == 5
    assert current["quality"]["closed"] == 3 and previous["quality"]["closed"] == 0
    assert current["quality"]["cost_flips"] == 1
    assert current["cost_drag"] < 0 and current["alerts"]
    assert current["strategy"] - current["benchmark"] == pytest.approx(current["excess"])
    prompt = asyncio.run(server.get_prompt("review_week", {"market": "US"}))
    assert "weeks" in prompt.messages[0].content.text
    for private in ("PRIVATE.US", "LOSS.US", "never share text", "sha256"):
        assert private not in json.dumps(data)
    assert "trades" not in data
    paths[0].unlink()
    assert call() == {"status": "invalid", "market": "US"}
    prompt = asyncio.run(server.get_prompt("review_agent", {"market": "US"}))
    assert "agent_review" in prompt.messages[0].content.text


def test_recurring_patterns_count_distinct_signal_days():
    trade = dict(signal="2025-02-03", cost_flip=True, forecast=None)
    assert not recurring([trade, trade])
    assert len(recurring([trade, dict(trade, signal="2025-02-04")])) == 1
