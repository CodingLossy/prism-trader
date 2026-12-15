import json
import shutil
import subprocess
import threading
from datetime import date, datetime
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prism_trader import mobile_api, mobile_study
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore


def test_study_bounds_and_missing_sources(tmp_path):
    for invalid in ([], ['bad'], [f'S{i}.US' for i in range(7)]):
        with pytest.raises(ValueError):
            mobile_study.provider(tmp_path, invalid)
    read = mobile_study.provider(tmp_path, ['abc.us', 'ABC.US'])
    data = read()
    assert read() is data
    assert list(data["stocks"]) == ["ABC.US"]
    assert data["stocks"]["ABC.US"]["analog"]["status"] == "unavailable"
    assert data["risk"]["status"] == "unavailable"
    assert not list(tmp_path.iterdir())


def test_authorization_precedes_study_and_online_journal_is_removed(tmp_path):
    calls = []
    def study():
        calls.append(True)
        return {"journal": {"private": True}, "schema": "prism.study.v1"}
    token = 'A' * 40
    handler = mobile_api.handler(tmp_path, token, study)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, auth, status in [('/v1/summary', False, 401), ('/v1/health', True, 503),
                                       ('/v1/summary', True, 200)]:
                client = HTTPConnection('127.0.0.1', server.server_port, timeout=4)
                client.request('GET', path, headers={'Authorization': 'Bearer '+token} if auth else {})
                response = client.getresponse()
                body = json.loads(response.read())
                client.close()
                assert response.status == status
                assert len(calls) == int(status == 200)
                if status == 200:
                    assert body['study'] == {'schema': 'prism.study.v1'}
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_export_to_mobile_with_filtered_journal(tmp_path):
    for name in ["config", "data"]:
        (tmp_path / name).mkdir()
    (tmp_path / "config/pools.toml").write_text(
        '[pools.broad]\nsymbols=["ABC.US"]\n[pools.global_multi_asset]\nsymbols=["ABC.US","SPY.US"]')
    journal = tmp_path / "backup.json"
    journal.write_text(json.dumps({"schema":"prism.journal.backup.v1", "entries":[
        dict(symbol="ABC.US", at=1641052800000, thesis="private text", counter="secret", review=None)]}))
    db = tmp_path / "data/market.duckdb"
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2018,1,1), date(2023,1,1)) for s in ("ABC.US","SPY.US")}
        store.ingest(bars, source="derived", adjust="ratio")
    study = mobile_study.provider(tmp_path, ["ABC.US"], journal=journal)()
    dest = tmp_path / 'study.prism.json'
    mobile_api.export_json(tmp_path, dest, datetime.now(mobile_api.mobile.BJ), study)
    text = dest.read_text(encoding="utf8")
    assert all(key not in text for key in ("private text", "secret", "entries", "weights"))
    script = """
    const {snapshot} = require('./bridge');
    const s = snapshot(require('node:fs').readFileSync(0, 'utf8')).study;
    const assert = require('node:assert/strict');
    assert.equal(s.schema,'prism.study.v1');
    assert.equal(s.stocks['ABC.US'].analog.cases.length,15);
    assert.equal(s.risk.source,'equal_pool');
    assert.equal(s.journal.total,1);
    """
    subprocess.run([shutil.which('node'), '-e', script], input=text.encode(), timeout=15, check=True,
                   cwd=Path(__file__).resolve().parents[1] / "mobile/app")
