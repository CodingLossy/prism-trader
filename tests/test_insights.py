from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from prism_trader.watch import events, insights

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc).timestamp()
SYM = "700.HK"
URL = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1211/2026121101234_c.pdf"


def item(title="业绩公告", url=URL, **kw):
    fields = dict(id=url, symbol=SYM, category="官方公告", source="issuer",
                  title=title, url=url, estimated_time=False, published_ts=NOW-60)
    return SimpleNamespace(**(fields | kw))


def archive(root, *items, channel="longbridge"):
    events.archive_batches(root / "observations.sqlite", [(channel, items, [SYM], NOW)], {})


def test_distinct_filings_and_symbol_filter(tmp_path):
    archive(tmp_path, item(), item(url=URL.replace("1234", "1235")), item(symbol="388.HK"))
    report = insights.explain(tmp_path, SYM, now=NOW)
    assert report["unique_events"] == 2
    assert report["timing_counts"]["timely"] == 2
    assert all(e["priority"] == "优先核对" for e in report["events"])
    assert report["events"][0]["evidence"]["origin"] == "hkex_link"
    assert not insights.explain(tmp_path, SYM, now=NOW-1)["events"]


@pytest.mark.parametrize("url", [URL.replace(".hk/", ".hk.fake/"), URL.replace("https", "http"),
                                 "javascript:alert(1)", URL + "?unsafe", "https://[broken"])
def test_unsafe_links(tmp_path, url):
    archive(tmp_path, item(url=url))
    card = insights.explain(tmp_path, SYM, now=NOW)["events"][0]
    assert "document" not in card["evidence"]
    assert card["priority"] != "优先核对"


def test_news_syndication(tmp_path):
    for chan in ("google_news", "yahoo"):
        archive(tmp_path, item("腾讯(00700.HK)与苹果(AAPL.US)合作", category="财经资讯"), channel=chan)
    report = insights.explain(tmp_path, SYM, now=NOW)
    assert report["archive_rows"] == 2 and report["unique_events"] == 1
    card = report["events"][0]
    assert card["mentioned_symbols"] == ["700.HK", "AAPL.US"]
    assert card["topic"] == "产品/合作"
    assert card["evidence"]["origin"] == "news"
    assert card["channels"] == ["google_news", "yahoo"]


@pytest.mark.parametrize("published,expected", [(NOW-901, "delayed"), (NOW+1, "unknown"), (NOW-900, "timely")])
def test_time(tmp_path, published, expected):
    archive(tmp_path, item(published_ts=published))
    report = insights.explain(tmp_path, SYM, now=NOW)
    assert report["timing_counts"][expected] == 1
    assert report["events"][0]["history"]["30"]["status"] == "insufficient"


def test_no_future_or_duplicate_days():
    def point(days, value):
        stamp = NOW-days*86400
        return dict(symbol=SYM, first_seen=stamp, published=stamp-1, topic="业绩/销量", category="官方公告",
                    after_start=stamp+60, windows={"5": {"after": dict(status="ok", return_pct=value)}})
    current = point(0, 10)
    rows = [point(i, i-3) for i in range(1, 6)]
    rows += [point(91, 100), point(-1, 100), point(0, 100), point(2, -1),
             dict(point(6, 100), published=None), dict(point(7, 100), after_start=NOW),
             dict(point(8, 100), symbol="388.HK")]
    stats = insights.history(current, rows, insights.market_zone(SYM))
    assert stats["5"]["n"] == 5 and stats["5"]["median_pct"] == 0
    assert stats["5"]["positive_fraction"] == .4
    assert "positive_fraction" not in stats["30"]
    assert insights.history(current, rows[1:], insights.market_zone(SYM))["5"]["status"] == "insufficient"


def test_sec_lookup_and_timing(tmp_path):
    import sqlite3
    url = "https://www.sec.gov/Archives/edgar/data/320193/000114036126047716/xslF345X06/form4.xml"
    archive(tmp_path, item("4 - issuer", symbol="AAPL.US", url=url))
    with sqlite3.connect(tmp_path / "sec.sqlite") as db:
        db.executescript("""CREATE TABLE sec_batches(batch,cik,observed,source);
                          CREATE TABLE sec_filings(batch,accession,accepted,form);""")
        db.execute("INSERT INTO sec_batches VALUES(?,?,?,?)", ("x", "0000320193", insights.iso(NOW+1), "data.sec.gov"))
        db.execute("INSERT INTO sec_filings VALUES(?,?,?,?)",
                   ("x", "0001140361-26-047716", insights.iso(NOW-80), "4"))
    db.close()
    assert insights.explain(tmp_path, "AAPL.US", now=NOW)["events"][0]["evidence"]["metadata"] == "unchecked"
    card = insights.explain(tmp_path, "AAPL.US", now=NOW+2)["events"][0]
    assert card["evidence"]["metadata"] == "time_difference"
    assert card["evidence"]["source_minus_sec_seconds"] == 20
    assert card["priority"] == "时间或来源待核"
