from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from prism_trader import history


def test_no_crossing_gaps():
    days = list(range(300))
    rows = {d: [1, 1, 10] for d in days if d >= 3 and d != 250}
    rows[299][1] = 1.1
    ref = {d: [1, 1, 10] for d in days}
    item = history.assess(days, rows, ref)
    assert item["missing"] == ["250"] and item["earlier_sessions"] == 3
    assert item["status"] == "calendar_gap"
    assert list(item["returns"]) == ["20"]
    assert item["returns"]["20"]["excess"] == pytest.approx(.1)
    assert history.assess(days, {299: rows[299]}, ref)["status"] == "short"
    assert not history.assess(days, rows, {})["returns"]


def test_calendar_retry(monkeypatch):
    monkeypatch.setattr(history.time, "sleep", lambda _: None)
    first = date(2025, 1, 1)
    last = first + timedelta(days=31)
    responses = iter([[], [first], [last]])
    def query(a, b):
        return SimpleNamespace(trading_days=[], half_trading_days=next(responses))
    assert history.sessions(query, first, last) == [first, last]


def test_watch_and_benchmark(tmp_path):
    days = pd.bdate_range("2025-01-02", periods=62).date.tolist()
    def fetch(symbol, a, b, adj):
        return pd.DataFrame(dict(trade_date=days, open=10., close=10., high=11., low=9., volume=1000))
    source = SimpleNamespace(daily_bars=fetch)
    args = source, {"US": days}, {"QQQ.US"}, {"QQQ.US"}, tmp_path / "test.duckdb"
    report = history.collect(*args)
    assert report["QQQ.US"]["watch"] and not report["SPY.US"]["watch"]
    assert report["QQQ.US"]["written"] == len(days)
    assert history.collect(*args)["QQQ.US"]["unchanged"] == len(days)
    assert history.collect(source, args[1], {"SPY.US"}, {"SPY.US"}, args[-1])["SPY.US"]["watch"]
