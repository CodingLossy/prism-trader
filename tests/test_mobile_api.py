import json
import shutil
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prism_trader import mobile_api as api

NOW = datetime(2026, 12, 12, 16, tzinfo=api.mobile.BJ)
TOKEN = "a" * 40


@pytest.fixture
def root(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "results/daily").mkdir(parents=True)
    when = NOW.strftime("%Y-%m-%d %H:%M:%S")
    watch = dict(scan_at=when, stocks=[dict(symbol="700.HK", quote_time=when, last_price=10,
                 holding="secret", plan="secret")], news=[dict(symbol="700.HK", title="</script><script>alert(1)",
                 url="secret", source="test")])
    (tmp_path / "data/watch_state.json").write_text(json.dumps(watch))
    row = dict(symbol="700.HK", rank=1, score=88, factors=dict(momentum_20=.01), candidate=True,
               strengths=[], risks=[], event="ok", batch="secret")
    brief = dict(as_of=NOW.isoformat(), expires_at=(NOW+timedelta(hours=1)).isoformat(), halted=True,
                 markets=dict(HK=dict(status="ok", rows=[row], session="2026-12-11")))
    (tmp_path / "results/daily/2026-12-12.json").write_text(json.dumps(dict(brief=brief, paper="secret")))
    return tmp_path


@pytest.mark.skipif(not shutil.which("node"), reason="mobile client requires Node.js")
def test_native_client_accepts_summary(root):
    script = """
    const {validate, fresh} = require('./desk');
    const data = validate(JSON.parse(require('node:fs').readFileSync(0, 'utf8')));
    const now = Date.parse(data.generated);
    if (!fresh(data.daily, now) || !fresh(data.watch, now) || fresh(data.research, now)) {
      throw Error('unexpected client freshness');
    }
    """
    subprocess.run([shutil.which("node"), "-e", script], check=True, timeout=15,
                   cwd=Path(__file__).resolve().parents[1] / "mobile/app",
                   input=api.encode(api.summary(root, NOW)).encode())


def test_private_and_export(root):
    data = api.summary(root, NOW)
    assert api.health(data)["ready"]
    assert not data["daily"]["markets"]["HK"]["rows"][0]["candidate"]
    assert data["watch"]["stocks"][0]["price"] == 10
    assert "secret" not in api.encode(data)
    assert "700.HK" not in api.encode(api.health(data))
    page = api.render(data)
    assert "</script><script>alert" not in page
    assert "connect-src 'none'" in page
    assert "secret" not in page


def test_stale_and_corrupt(root):
    data = api.summary(root, NOW+timedelta(minutes=15))
    assert data["watch"]["status"] == "expired" and "stocks" not in data["watch"]
    assert data["daily"]["status"] == "ok"
    assert "markets" not in api.summary(root, NOW+timedelta(hours=1))["daily"]
    (root / "results/daily/2026-12-13.json").write_text("{")
    assert api.summary(root, NOW)["daily"]["status"] == "invalid"
    assert api.summary(root, NOW-timedelta(minutes=1))["watch"]["status"] == "invalid"


def test_coverage(root):
    assert api.coverage(root)["signals"] is None
    assert not (root / "data/forward.sqlite").exists()
    with sqlite3.connect(root / "data/forward.sqlite") as db:
        db.executescript("CREATE TABLE signals(id); INSERT INTO signals VALUES(1);"
                         "CREATE TABLE outcomes(horizon); INSERT INTO outcomes VALUES(5),(20);")
    db.close()
    counts = api.coverage(root)
    assert counts["signals"] == counts["settled_20d"] == 1


def test_server(tmp_path):
    with pytest.raises(ValueError):
        api.handler(tmp_path, "short")
    with ThreadingHTTPServer(("127.0.0.1", 0), api.handler(tmp_path, TOKEN)) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            def call(path, auth=False, method="GET"):
                conn = HTTPConnection("127.0.0.1", http.server_port, timeout=4)
                conn.request(method, path, headers={"Authorization":"Bearer "+TOKEN} if auth else {})
                res = conn.getresponse()
                body = res.read()
                conn.close()
                assert TOKEN.encode() not in body
                if method == "GET":
                    assert res.getheader("Cache-Control") == "no-store"
                return res.status
            assert call("/") == 200
            assert call("/v1/health") == call("/v1/summary") == 401
            assert call("/v1/summary?key=x", True) == 404
            assert call("/v1/summary", True) == 200
            assert call("/v1/health", True) == 503
            assert call("/v1/summary", True, "POST") == 501
            assert call("/api/watch", True) == 404
        finally:
            http.shutdown()
            thread.join()
