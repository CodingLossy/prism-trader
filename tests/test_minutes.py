import sqlite3
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace

from prism_trader.minutes import init, sample
from prism_trader.watch.config import StockPlan
from prism_trader.watch.news import deduplicate_news_items, fetch_longbridge_filings


class FilingTests(unittest.TestCase):
    def collect(self, symbol, titles):
        filings = [SimpleNamespace(file_name=title, file_urls=[url],
                     published_at=datetime(2026, 11, 25, 13, 0, tzinfo=timezone.utc))
                   for title, url in titles]
        items = fetch_longbridge_filings(SimpleNamespace(filings=lambda sym: filings),
                                         StockPlan(symbol, symbol, 1, (), ()))
        return deduplicate_news_items(items, cutoff_ts=0)

    def test_sec(self):
        base = "https://www.sec.gov/Archives/edgar/data/320193/"
        title = "144 - Apple Inc. (0000320193) (Subject)"
        rows = [(title, base + item) for item in ["000195004726011560/a.xml",
                                                 "000195004726011560/b.xml",
                                                 "000195004726011519/a.xml"]]
        items = self.collect("AAPL.US", rows)
        self.assertEqual(len({i.id for i in items}), 2)

    def test_hk(self):
        rows = [(title, f"https://example.com/{i}.pdf") for i, title in enumerate([
            "Next Day Disclosure Return", "Monthly Return of Equity Issuer on Movements",
            "翌日披露报表", "股份发行人证券变动的月报表 2026 年 11 月"])]
        self.assertEqual([i.title for i in self.collect("700.HK", rows)], [r[0] for r in rows[2:]])
        self.assertEqual(len(self.collect("700.HK", rows + [("翌日披露报表", "https://example.com/5.pdf")])), 4)


class MinutesTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        init(self.db)
        self.key = (self.db, "AAPL.US", date(2023, 12, 1))
        self.bar = SimpleNamespace(timestamp=datetime(2023, 12, 1, 14, 30, tzinfo=timezone.utc),
                                   open=10, high=11, low=9, close=10, volume=100)

    def test_resume(self):
        self.assertEqual(sample(*self.key, lambda *_: [self.bar], True)["status"], "observed")
        self.assertEqual(sample(*self.key, lambda *_: [self.bar])["status"], "stored")
        self.assertEqual(sample(*self.key, lambda *_: self.fail())["status"], "cached")

    def test_reject_bad_day(self):
        self.assertEqual(sample(*self.key, lambda *_: [])["status"], "empty")
        self.assertEqual(sample(*self.key, lambda *_: [self.bar]*2)["status"], "invalid")
        self.bar.low = 12
        self.assertEqual(sample(*self.key, lambda *_: [self.bar])["status"], "invalid")
        self.bar.low = 9
        self.bar.timestamp = self.bar.timestamp.replace(hour=1)
        self.assertEqual(sample(*self.key, lambda *_: [self.bar])["status"], "invalid")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM minute_samples").fetchone()[0], 0)

    def test_limit(self):
        def fail(*_):
            raise ValueError("limit begin date:2023-12-01")
        self.assertEqual(sample(*self.key, fail)["limit_begin"], "2023-12-01")
