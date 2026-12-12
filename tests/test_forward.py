import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from prism_trader import forward as f

AT = datetime(2026, 11, 6, 1, tzinfo=f.BJ)
DAYS = [date(2026, 11, d) for d in (6, 9, 10, 11, 12)]
END = AT + timedelta(days=10)


def add(path, kind="BREAKOUT", blocked=False):
    alert = SimpleNamespace(symbol="AAPL.US", kind=kind)
    card = dict(symbol="AAPL.US", quality={"blocked": blocked}, last_price=80, plan={"breakout": 79})
    return f.record(path, [alert], [card], AT)


def bars(sym, first, last):
    prices = [110, 88, 105, 110, 120] if sym == "AAPL.US" else [103] * 5
    return {d: (100, x, 1000) for d, x in zip(DAYS, prices) if first <= d <= last}


def sessions(market, first, last):
    assert market == "US" and first == DAYS[0]
    return [d for d in DAYS if d <= last]


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "forward.sqlite"
    assert add(path) == 1
    with closing(f.connect(path)) as db:
        yield db


def test_scope(tmp_path):
    path = tmp_path / "forward.sqlite"
    assert add(path, blocked=True) == 0
    for kind in ("STOP_LOSS", "NEW_NEWS", "INTRADAY_MOVE", "NEW_FILING", "TAKE_PROFIT"):
        assert add(path, kind) == 0
    assert not path.exists()
    assert add(path) == 1 and add(path) == 0
    data = f.review(path, detail=True)
    assert data["signals_rows"][0]["day"] == "2026-11-05"
    assert data["signals_rows"][0]["evidence"]["threshold"] == 79
    assert all(row["pending"] == 1 and "win_rate" not in row for row in data["stats"])


def test_results(ledger):
    assert not f.settle(ledger, END, sessions, bars)
    one, three, five, ten, twenty = f.summary(ledger)["stats"]
    assert one["mean_gain"] == pytest.approx(.10)
    assert three["mean_excess"] == pytest.approx(.02)
    assert three["worst_drawdown"] == pytest.approx(-.20)
    assert five["beat_rate"] == five["win_rate"] == 1
    assert five["wilson95"][0] < .3
    assert ten["pending"] == twenty["pending"] == 1
    assert not f.settle(ledger, END, sessions, bars)
    assert ledger.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 3


@pytest.mark.parametrize("table", ["signals", "outcomes"])
@pytest.mark.parametrize("sql", ["DELETE FROM {}", "UPDATE {} SET evidence='changed'"])
def test_protected(ledger, table, sql):
    f.settle(ledger, END, sessions, bars)
    with pytest.raises(sqlite3.IntegrityError):
        ledger.execute(sql.format(table))


def test_partial_day(ledger):
    f.settle(ledger, AT + timedelta(hours=20), sessions, bars)
    assert not ledger.execute("SELECT * FROM outcomes").fetchall()


@pytest.mark.parametrize("bad", [None, (100, 0, 10), (100, 101, 0), (100, float("nan"), 10)])
def test_gap_retries_without_shifting(ledger, bad):
    def missing(sym, first, last):
        data = bars(sym, first, last)
        if sym == "SPY.US":
            data.pop(DAYS[1])
            if bad:
                data[DAYS[1]] = bad
        return data
    assert f.settle(ledger, END, sessions, missing)
    assert [r["n"] for r in f.summary(ledger)["stats"]] == [1, 0, 0, 0, 0]
    assert not f.settle(ledger, END, sessions, bars)
    assert [r["n"] for r in f.summary(ledger)["stats"]] == [1, 1, 1, 0, 0]


def test_bad_calendar(ledger):
    assert f.settle(ledger, END, lambda *_: DAYS + DAYS, bars)
    assert not ledger.execute("SELECT * FROM outcomes").fetchall()


def test_daily_offline(tmp_path, monkeypatch):
    from pathlib import Path
    from prism_trader.ops.daily import run_daily

    path = tmp_path / "forward.sqlite"
    add(path)
    with closing(f.connect(path)) as db:
        f.settle(db, END, sessions, bars)
    monkeypatch.setattr(f, "live", lambda *_: pytest.fail("unexpected live query"))
    report = run_daily(db_path=tmp_path / "market.duckdb", ledger_path=tmp_path / "ledger.jsonl",
                       paper_dir=tmp_path / "paper", risk_file=Path("config/risk.toml"),
                       extra_pools=(), hypotheses=[], fetcher=None, watch_journal=tmp_path / "watch.jsonl",
                       report_dir=tmp_path / "reports")
    assert report.forward["signals"] == 1
    assert "SPY.US" in report.text()
    assert report.to_dict()["forward"]["stats"][0]["n"] == 1
