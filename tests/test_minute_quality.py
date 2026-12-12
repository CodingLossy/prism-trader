import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from prism_trader.minute_quality import audit, calendar, expected, inspect_day, report
from prism_trader.minutes import init, sample

DAY = date(2026, 11, 25)
US = "AAPL.US"
HK = "700.HK"


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    init(conn)
    yield conn
    conn.close()


def bars(symbol=US, day=DAY, kind="full"):
    return [SimpleNamespace(timestamp=datetime.fromtimestamp(t, timezone.utc),
                            open=10, high=12, low=9, close=11, volume=100)
            for t in sorted(expected(symbol, day, kind))]


def response(full=(), half=()):
    return SimpleNamespace(trading_days=list(full), half_trading_days=list(half))


def test_exchange_clocks_and_dst():
    assert len(expected(HK, DAY, "full")) == 331
    assert len(expected(HK, DAY, "half")) == 151
    assert len(expected(US, DAY, "half")) == 210
    assert len(expected(US, DAY, "full")) == 390
    assert bars()[0].timestamp.hour == 14
    assert bars(day=date(2026, 7, 1))[0].timestamp.hour == 13


def test_partial_repair_and_history(db):
    source = bars(HK)
    sample(db, HK, DAY, lambda *_: source[1:149] + source[151:-1])
    r = inspect_day(db, HK, DAY, "full")
    assert r["missing_ranges"] == [["09:30", "09:30"], ["11:59", "11:59"],
                                   ["13:00", "13:00"], ["16:00", "16:00"]]
    r = inspect_day(db, HK, DAY, "full", lambda *_: source)
    assert r["added"] == 4
    assert inspect_day(db, HK, DAY, "full", lambda *_: pytest.fail())["status"] == "complete"
    old, added = db.execute("SELECT previous_bars, added FROM minute_repairs").fetchone()
    assert len(json.loads(old)) == 327 and added == 4


@pytest.mark.parametrize("status", ["conflict", "incomplete_source", "invalid_source", "fetch_error"])
def test_preserve_cache(db, status):
    source = bars()
    sample(db, US, DAY, lambda *_: source[1:])
    before = db.execute("SELECT * FROM minute_samples").fetchall()

    def fetch(*_):
        if status == "conflict":
            source[1].close = 10
        elif status == "invalid_source":
            source[0].low = float("nan")
        elif status == "incomplete_source":
            return source[:-1]
        else:
            raise RuntimeError("do not publish raw messages")
        return source

    r = inspect_day(db, US, DAY, "full", fetch)
    assert r["status"] == status and "do not publish" not in str(r)
    assert db.execute("SELECT * FROM minute_samples").fetchall() == before


def test_concurrent_insert(db):
    def update(*_):
        sample(db, US, DAY, lambda *_: bars()[1:])
        return bars()

    assert inspect_day(db, US, DAY, "full", update)["status"] == "concurrent_change"
    assert inspect_day(db, US, DAY, "full")["missing_before"] == 1


def test_closed_and_half(db):
    last = DAY + timedelta(days=2)
    items = list(audit(db, [US], DAY, last, lambda *_: response([DAY], [last]),
                       lambda s, d: bars(s, d, "half" if d == last else "full")))
    assert [i["status"] for i in items] == ["repaired", "closed", "repaired"]
    assert sum(i.get("added", 0) for i in items) == 600
    assert "600" in report(items)


def test_uncertain_calendar_does_not_fetch(db):
    for query in (lambda *_: response(), lambda *_: response([DAY], [DAY]), lambda *_: 1/0):
        items = list(audit(db, [US], DAY, DAY, query, lambda *_: pytest.fail()))
        assert items[0]["status"] == "calendar_error"


def test_calendar_chunks():
    def query(first, last):
        assert (last - first).days < 28
        return response([first, last])

    items = list(calendar(DAY, DAY + timedelta(days=62), query))
    assert len(dict(items)) == len(items) == 63
    assert all(kind == "closed" for _, kind in items)


def test_bad_cache_never_overwritten(db):
    sample(db, US, DAY, lambda *_: bars())
    db.execute("UPDATE minute_samples SET bars='broken'")
    assert inspect_day(db, US, DAY, "full", lambda *_: pytest.fail())["status"] == "invalid_cache"
    assert inspect_day(db, US, DAY, "closed")["status"] == "unexpected_session"


def test_stop_after_error(db):
    calls = []
    days = [DAY, DAY + timedelta(days=1)]

    def fail(*_):
        calls.append(1)
        raise TimeoutError

    result = list(audit(db, [US], *days, lambda *_: response(days), fail))
    assert len(calls) == 1 and result[1]["repair_skipped"]
