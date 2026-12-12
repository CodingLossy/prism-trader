import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from prism_trader.mobile import brief, page, parse, publish
from mobile.public_sample import daily
from mobile.read_prism import read


class MobileTests(unittest.TestCase):
    def setUp(self):
        stamp = "2026-10-12 15:30:00"
        self.now = parse(stamp)
        self.row = dict(symbol="700.HK", quote_time=stamp, last_price=10, chg_pct=-2.1,
                        alerts=[dict(kind="STOP_LOSS"), dict(kind="VOLUME_SPIKE", message="SECRET")],
                        plan="SECRET", holding="SECRET", thesis="SECRET")
        self.data = dict(scan_at=stamp, stocks=[self.row], config_file="SECRET",
                         news=[dict(symbol="700.HK", title="<script>test</script>", url="SECRET")])

    def test_privacy_and_escape(self):
        result = brief(self.data, self.now)
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(result["stocks"][0]["alerts"], ["VOLUME_SPIKE"])
        self.assertNotIn("<script>", page(result))

    def test_filter(self):
        self.data["stocks"].append(dict(symbol="AAPL.US"))
        result = brief(self.data, self.now, ["AAPL.US"])
        self.assertEqual(result["news"], [])
        self.assertNotIn("700.HK", json.dumps(result))

    def test_older_scan(self):
        result = brief(self.data, self.now + timedelta(minutes=15))
        self.assertNotIn("price", result["stocks"][0])
        self.assertEqual(result["status"], "已过期")

    def test_bad_quote(self):
        for stamp in ("", None, "2026-10-12 15:31:00", "2026-10-12 13:30:00"):
            self.row["quote_time"] = stamp
            self.assertNotIn("price", brief(self.data, self.now)["stocks"][0])

    def test_invalid_source(self):
        with self.assertRaises(ValueError):
            brief(self.data, self.now - timedelta(seconds=1))
        self.row["last_price"] = float("nan")
        self.assertNotIn("price", brief(self.data, self.now)["stocks"][0])

    def test_publish(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            path = Path(folder)
            result = brief(self.data, self.now)
            publish(result, path)
            publish(result, path)
            self.assertEqual(json.loads((path / "prism.txt").read_text(encoding="utf8")), result)
            self.assertEqual(len(list(path.iterdir())), 2)

    def test_gap(self):
        result = daily("AAPL.US", [["2011-06-02"], ["2026-12-11", "10", "11"]])
        self.assertIn("5671", result["status"])
        self.assertNotIn("change_pct", result)

    def test_remote_delta(self):
        packet = brief(self.data, self.now)
        first = read(packet, self.now, [])
        self.assertEqual(len(first["current_alerts"]), 1)
        seen = [item["id"] for item in first["newly_observed"]]
        self.assertEqual(read(packet, self.now, seen)["newly_observed"], [])
        with self.assertRaises(ValueError):
            read(packet, self.now + timedelta(minutes=16), [])
        with self.assertRaises(ValueError):
            read(dict(packet, historical=True), self.now, [])

    def test_remote_stale_symbol(self):
        self.row["quote_time"] = "2026-10-12 15:18:00"
        packet = brief(self.data, self.now)
        result = read(packet, self.now + timedelta(minutes=4), [])
        self.assertEqual(result["current_alerts"], [])
        self.assertEqual(result["missing_quotes"], ["700.HK"])
