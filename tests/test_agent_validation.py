import json

import pandas as pd
import pytest

from prism_trader.cli import main
from prism_trader.data.daily import DailySource
from prism_trader.markets import US, close_timestamp
from prism_trader.paper.agent import settle
from prism_trader.research import agent_validation as validation
from prism_trader.research.agent import publish


def fixture(n=45):
    days = pd.bdate_range("2025-01-06", periods=n).date
    stamps = pd.DatetimeIndex([close_timestamp(d, US) for d in days])
    bars = {s: pd.DataFrame(dict(open=100., high=150., low=90., close=110.), index=stamps)
            for s in ("A.US", "SPY.US")}
    bars["SPY.US"].iloc[1, 3] = 105.
    return days, stamps, DailySource("demo", "ratio", "csv", bars)


def test_walk_forward_cutoffs_and_independent_holdout(monkeypatch):
    days, stamps, daily = fixture()
    seen = []

    def picker(market, symbols, history, flags, info, now, **kwargs):
        assert all(frame.index.max() == now for frame in history.values())
        seen.append(now)
        return ["A.US"] if history["A.US"].close.iloc[-1] < 120 else []

    monkeypatch.setattr(validation, "analyze_snapshot", picker)

    def run():
        return validation.backtest(None, daily, "US", ["A.US"], {}, days[1], days[8], days[-1], stamps[-1])

    report = run()
    assert seen == list(stamps[1:-1])
    dev, hold = report["development"], report["holdout"]
    assert dev["open_positions"] == 1 and hold["buys"] == 2
    assert dev["last_return"] == hold["first_signal"] == str(days[8])
    assert hold["first_return"] == str(days[9])
    assert hold["closed_trades"] == 1 and hold["win_rate"] == 1
    assert hold["mean_daily_excess_ci95"] is None
    assert hold["strategy"]["sharpe"] is not None
    daily.bars["A.US"].loc[stamps[9]:, "close"] = 130.
    changed = run()
    assert changed["development"] == dev
    assert changed["holdout"]["signals"][str(days[8])] == ["A.US"]
    assert changed["holdout"]["signals"][str(days[9])] == []
    assert changed["holdout"]["closed_trades"] == 1
    assert changed["holdout"]["buys"] == 1


def test_ledger_attribution_and_read_only_cli(tmp_path, monkeypatch, capsys):
    days, stamps, daily = fixture()
    monkeypatch.chdir(tmp_path)
    assert main(["agent-performance", "--market", "US"]) == 1
    capsys.readouterr()
    assert not list(tmp_path.iterdir())
    stamp = stamps[0].isoformat()
    publish(dict(schema="prism.agent.v1", policy="knn20-v1", fresh=True, horizon=20,
                 market="US", session=str(days[0]), daily=daily.describe(),
                 as_of=stamp, decided_at=stamp, shortlist=["A.US"], verdict="review",
                 decisions=[dict(symbol="A.US", action="candidate")]), tmp_path / "results/agent")
    account = settle(None, daily, "US", {}, stamps[-1], tmp_path)["account"]
    ledger = tmp_path / "data/agent-paper/US.sqlite"
    before = ledger.read_bytes()
    assert main(["agent-performance", "--market", "US"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "recorded_paper" and ledger.read_bytes() == before
    stats = report["results"]
    assert report["windows"]["60"] == {"status": "insufficient", "available": 44, "required": 60}
    assert report["windows"]["5"]["first_return"] == str(days[-5])
    assert report["windows"]["20"]["strategy"]["total_return"] == 0
    rows, _ = validation.read_ledger("US", tmp_path)
    full = validation.trailing(rows, len(rows))
    for key in ("strategy", "benchmark", "excess_return", "attribution"):
        assert full[key] == stats[key]
    carried = validation.trailing(rows, 30)
    assert carried["opening_positions"] == 1
    assert carried["strategy"]["total_return"] < 0
    assert carried["attribution"]["entry_day"] == 0
    summary = validation.window_summary(report["windows"])
    assert "A.US" not in json.dumps(summary)
    assert "gross_by_symbol" not in json.dumps(summary)
    assert stats["missing_decisions"] == 43 and stats["candidate_days"] == 1
    assert stats["strategy"]["total_return"] == pytest.approx(account["latest"]["total_return"])
    assert stats["benchmark"]["total_return"] == pytest.approx(.10)
    a = stats["attribution"]
    assert a["entry_day"] == pytest.approx(1998 * 10 / 1e6)
    assert a["market_exposure"] == pytest.approx(1998 * 110 * (110/105-1) / 1e6)
    assert a["held_selection"] == pytest.approx(-a["market_exposure"])
    assert a["fees"] == pytest.approx(-account["total_fees"]/1e6)
    assert a["slippage"] == pytest.approx(-account["total_slippage"]/1e6)
    assert sum(v for k, v in a.items() if k != "gross_by_symbol") == pytest.approx(stats["strategy"]["total_return"])


def test_trailing_reconciles_sale_of_carried_position_and_costs():
    opening = dict(equity=2000, benchmark_close=100, positions={"A.US": {"value": 1000}})
    sale = dict(status="filled", side="SELL", amount=1118, slippage=2, fee=1, symbol="A.US")
    end = dict(session="2025-01-06", equity=2117, benchmark_close=110, positions={},
               orders=[sale], decision=None)
    row = validation.trailing([opening, end], 1)
    assert row["opening_positions"] == 1 and row["missing_decisions"] == 1
    assert row["strategy"]["total_return"] == pytest.approx(117/2000)
    assert row["excess_return"] == pytest.approx(117/2000 - .1)
    a = row["attribution"]
    assert a["market_exposure"] == pytest.approx(100/2000)
    assert a["held_selection"] == pytest.approx(20/2000)
    assert a["entry_day"] == 0 and a["gross_by_symbol"]["A.US"] == pytest.approx(.06)
    assert a["fees"] + a["slippage"] == pytest.approx(-3/2000)
    with pytest.raises(ValueError, match="对账"):
        validation.trailing([opening, dict(end, equity=2118)], 1)


def test_historical_cli_does_not_publish(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    days, _, _ = fixture(6)
    path = tmp_path / "daily.csv"
    path.write_text("symbol,trade_date,source,adjust,open,high,low,close\n" + "".join(
        f"{s},{d},demo,ratio,100,110,90,102\n" for d in days for s in ("SPY.US", "A.US")))
    args = ["agent-backtest", "--market", "US", "--symbol", "A.US", "--daily-file", str(path),
            "--start", str(days[0]), "--split", str(days[2]), "--end", str(days[5])]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "historical_latest_revisions"
    assert report["development"]["sessions"] == 2 and report["holdout"]["sessions"] == 3
    assert report["holdout"]["strategy"]["total_return"] == 0
    assert report["holdout"]["win_rate"] is None
    assert report["holdout"]["strategy"]["sharpe"] is None
    assert list(tmp_path.iterdir()) == [path]


def test_boundaries_and_insufficient_calendar():
    days, stamps, daily = fixture()
    for split, now in [(days[0], stamps[-1]), (days[2], stamps[-2])]:
        with pytest.raises(ValueError):
            validation.backtest(None, daily, "US", ["A.US"], {}, days[0], split, days[-1], now)
    daily.bars["SPY.US"].drop(index=stamps[2], inplace=True)
    with pytest.raises(ValueError, match="基准交易日"):
        validation.backtest(None, daily, "US", ["A.US"], {}, days[0], days[4], days[-1], stamps[-1])


def test_block_interval_and_drawdown():
    days, stamps, daily = fixture(202)
    report = validation.backtest(None, daily, "US", ["A.US"], {}, days[0], days[100], days[-1], stamps[-1])
    assert len(report["holdout"]["mean_daily_excess_ci95"]) == 2
    assert validation.metrics([100, 80, 120, 60])["max_drawdown"] == -.5


def test_replay_uses_daily_agent_filters_and_no_future_prices(monkeypatch):
    from prism_trader.research import agent

    days, stamps, daily = fixture(180)
    for frame in daily.bars.values():
        frame["close"] = [100 + i/10 for i in range(len(days))]
    calls = []

    def estimate(prices):
        calls.append(prices.index[-1].date())
        return dict(status="ok", cases=[], validation=dict(periods=25,
                    analogs=dict(crps_day20=.01), baseline=dict(crps_day20=.02)),
                    analogs=dict(n=15, fan=dict(p10=[-.04], p50=[.03], p90=[.06])),
                    baseline=dict(fan=dict(p50=[.01])))

    monkeypatch.setattr(agent.analog, "analyze", estimate)
    report = validation.backtest(None, daily, "US", ["A.US"], {}, days[-5], days[-3], days[-1], stamps[-1])
    assert calls == list(days[-5:-1])
    assert report["holdout"]["buys"] == 1
    for day, stamp in zip(days[-5:-1], stamps[-5:-1]):
        segment = report["development" if day < days[-3] else "holdout"]
        assert segment["signals"][str(day)] == agent.research(None, daily, ["A.US"], stamp)["shortlist"]
