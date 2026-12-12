import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from prism_trader.minutes import init, sample
from prism_trader.watch import events, news
from prism_trader.watch.config import StockPlan
from prism_trader.watch.monitor import scan_once

SYM = "700.HK"
WHEN = datetime(2026, 11, 25, 3, 0, 35, tzinfo=timezone.utc)
SEEN = WHEN.timestamp()


def item(pub=SEEN-75, **changes):
    fields = dict(id="old", symbol=SYM, source="Example", title="Company news", url="https://example.org/1",
                  published_at="2026-11-25 10:59", published_ts=pub, category="财经资讯", sentiment="中性")
    return news.NewsItem(**(fields | changes))


def batch(*items, channel="wire", seen=SEEN):
    return channel, items, [SYM], seen


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "events.sqlite"
    events.archive_batches(path, [batch(item())], {})
    with sqlite3.connect(path) as conn:
        yield conn
    conn.close()


@pytest.fixture
def minutes():
    conn = sqlite3.connect(":memory:")
    init(conn)
    rows = []
    for offset in range(-60, 60):
        ts = int(SEEN // 60 + offset)*60
        price = 900 if not offset else 100 + offset
        rows.append(SimpleNamespace(timestamp=datetime.fromtimestamp(ts, timezone.utc),
                                    open=price, close=price+1, high=price+2, low=price, volume=10))
    sample(conn, SYM, WHEN.date(), lambda *_: rows)
    yield conn, rows
    conn.close()


def test_first_seen_quote_stats_and_readonly(tmp_path):
    path = tmp_path / "archive.sqlite"
    quote = {SYM: dict(quote_time="2026-11-25 11:00:20", last_price=90, position="secret")}
    events.archive_batches(path, [batch(item()), batch(item(), channel="second"), batch()], quote)
    result = events.archive_batches(path, [batch(item(), seen=SEEN+90)], {})
    assert result["inserted"] == 0
    db = events.readonly(path)
    try:
        assert events.source_stats(db)["wire"] == dict(symbol_scans=3, nonempty=2, symbols=1,
            nonempty_ratio=0.6667, events=1, measured=1, median_age_seconds=75, unknown_or_future=0,
            baseline_events=1, subsequent_measured=0, subsequent_median_age_seconds=None)
        items = list(events.review(db, None, SEEN+1000))
        assert len(items) == 2
        assert all(r["price"] == 90 and r["first_seen"] == SEEN for r in items)
        assert "secret" not in json.dumps(items)
        assert not list(events.review(db, None, SEEN-1))
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM observations")
    finally:
        db.close()


@pytest.mark.parametrize("stamp", ["2026-11-25 11:00:36", "2026-11-25 10:40:00", "broken"])
def test_bad_quotes(stamp):
    assert events._quote(dict(quote_time=stamp, last_price=1), SEEN) == (None, None)


def test_repeat_title_and_invalid_clocks(tmp_path):
    path = tmp_path / "db.sqlite"
    events.archive_batches(path, [batch(item(), item(SEEN+2), item(estimated_time=True),
                                          item(SEEN-30), item(SEEN-2, title="different"))], {})
    with sqlite3.connect(path) as db:
        rows = list(events.review(db, None, SEEN))
        assert len(rows) == 5
        assert sum(i["status"] == "unknown_or_future_publish_time" for i in rows) == 2
        assert events.source_stats(db)["wire"]["measured"] == 3
    db.close()


def test_windows_and_lunch(archive, minutes):
    db, _ = minutes
    result = next(events.review(archive, db, SEEN+7200))
    assert result["observed_prior_close"]["close"] == 100
    assert result["published_prior_close"]["close"] == 99
    w = result["windows"]
    assert w["5"]["before"]["open"] == 95
    assert w["5"]["before"]["close"] == 100
    assert w["5"]["after"]["open"] == 101
    assert w["5"]["after"]["close"] == 106
    assert w["5"]["after"]["return_pct"] == pytest.approx(100*5/101)
    assert w["30"]["after"]["status"] == "ok"
    assert w["60"]["after"]["status"] == "missing_or_closed"
    assert next(events.review(archive, db, SEEN+300))["windows"]["5"]["after"]["status"] == "pending"


def test_bad_bars_and_missing_minute(archive, minutes):
    db, _ = minutes
    bars = json.loads(db.execute("SELECT bars FROM minute_samples").fetchone()[0])
    del bars[62]
    db.execute("UPDATE minute_samples SET bars=?,n=n-1", (json.dumps(bars),))
    assert next(events.review(archive, db, SEEN+3600))["windows"]["5"]["after"]["status"] == "missing_or_closed"
    db.execute("UPDATE minute_samples SET bars='bad'")
    assert next(events.review(archive, db, SEEN+3600))["status"] == "invalid_sample"


def test_channel_observations_precede_dedup(monkeypatch):
    for key in ("eastmoney_724", "wscn_724", "eastmoney_search", "google_news"):
        monkeypatch.setattr(news, "fetch_"+key, lambda *a, **kw: [item()])
    batches = []
    plan = StockPlan(SYM, "Test", 100, (), ())
    result = news.collect_news((plan,), now=WHEN, observe=lambda *a: batches.append(a))
    assert len(result[SYM]) == 1
    assert len(batches) == 4


def test_scan_opt_in(tmp_path):
    config = tmp_path / "watch.toml"
    config.write_text('[monitor]\n[[stocks]]\nsymbol="700.HK"\nname="Test"\nlot_size=100\n', encoding="utf8")
    kwargs = dict(config_path=config, state_path=tmp_path/"state.json", now=WHEN, journal_path=None,
                  news_fetcher=lambda _: {SYM:[item()]}, skip_quotes=True, env_file=tmp_path/"na")
    assert "event_archive" not in scan_once(**kwargs)
    path = tmp_path/"events.sqlite"
    assert scan_once(event_db=path, **kwargs)["event_archive"]["inserted"] == 1
    assert scan_once(event_db=path, **kwargs)["event_archive"]["inserted"] == 0
    assert "error" in scan_once(event_db=tmp_path, **kwargs)["event_archive"]


def test_unknown_publish_time():
    plan = StockPlan(SYM, "Apple", 100, ("Apple",), ("Apple",))
    raw = '{"data":{"fastNewsList":[{"title":"Apple announces results","summary":"Apple"}]}}'
    assert news.parse_eastmoney_724(raw, (plan,))[0].estimated_time


def test_separate_initial_backlog(tmp_path):
    path = tmp_path / "archive.sqlite"
    batches = [batch(item(SEEN-86400), item(SEEN-3600)), batch(item(SEEN+10), seen=SEEN+25)]
    events.archive_batches(path, batches, {})
    with events.readonly(path) as db:
        stats = events.source_stats(db)["wire"]
        assert stats["baseline_events"] == 2
        assert stats["subsequent_measured"] == 1
        assert stats["subsequent_median_age_seconds"] == 15
    db.close()
