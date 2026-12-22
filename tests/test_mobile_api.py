import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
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


def test_transfer_no_overwrite_and_missing_brief(root, monkeypatch):
    target = root / "phone.prism.json"
    state = api.export_json(root, target, NOW)
    assert state["ready"]
    raw = target.read_text(encoding="utf8")
    assert "secret" not in raw and json.loads(raw) == api.summary(root, NOW)
    with pytest.raises(FileExistsError):
        api.export_json(root, target, NOW + timedelta(days=1))
    assert target.read_text(encoding="utf8") == raw
    with pytest.raises(ValueError):
        api.export_json(root, root / "watch_state.json", NOW)
    (root / "results/daily/2026-12-12.json").write_text("{}")
    assert api.health(api.summary(root, NOW))["daily"]["reason"] == "brief_missing"
    monkeypatch.setattr(api, "MAX_TRANSFER", 100)
    with pytest.raises(ValueError):
        api.export_json(root, root / "large.prism.json", NOW)
    assert not (root / "large.prism.json").exists()


@pytest.mark.skipif(not shutil.which("node"), reason="mobile client requires Node.js")
def test_client_reads_export_and_https_with_same_freshness(root, monkeypatch):
    trustme = pytest.importorskip("trustme")
    ca = trustme.CA()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("127.0.0.1").configure_cert(context)
    ca.cert_pem.write_to_path(root / "ca.pem")
    target = root / "phone.prism.json"
    api.export_json(root, target, NOW)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(api, "datetime", Clock)
    script = """
    const assert = require('node:assert/strict');
    const { connection } = require('./desk');
    const { snapshot, requestSummary, landingTab, pair, revoke } = require('./bridge');
    (async () => {
      const raw = require('node:fs').readFileSync(0, 'utf8');
      const now = Date.parse(JSON.parse(raw).generated);
      Date.now = () => now;
      const file = snapshot(raw);
      const auth = connection(process.argv[1], 'a'.repeat(40));
      const result = await requestSummary(fetch, auth);
      assert.deepEqual(result, file);
      const sessionData = require('./todaySession').advanceSession(auth,result,now);
      const refresh = async (url, options) => {
        assert.match(options.headers['X-Prism-Sync'],/^v1[.]/);
        const response = await fetch(url,options);
        const packet = await response.clone().json();
        assert.equal(packet.base,options.headers['X-Prism-Sync']);
        assert.ok(packet.reuse.includes('daily') && packet.reuse.includes('watch'));
        assert.ok(!packet.data.daily && !packet.data.watch);
        return response;
      };
      assert.deepEqual(await requestSummary(refresh,sessionData),file);
      assert.equal(landingTab(result, now), 0);
      assert.equal(landingTab(file, now + 3600000), 'health');
      await assert.rejects(requestSummary(fetch, {...auth, key: 'b'.repeat(40)}), {message: 'auth'});
      const invitation = connection(process.argv[1], process.env.TEST_INVITE);
      const session = await pair(fetch, invitation);
      assert.deepEqual(await requestSummary(fetch, session), file);
      await assert.rejects(pair(fetch, invitation), {message:'pair'});
      await revoke(fetch, session);
      await assert.rejects(requestSummary(fetch, session), {message:'auth'});
      assert.deepEqual(await requestSummary(fetch, auth), file);
    })().catch(err => { console.error(err); process.exitCode = 1; });
    """
    pairing = api.Pairing()
    with ThreadingHTTPServer(("127.0.0.1", 0), api.handler(root, TOKEN, pairing=pairing)) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([shutil.which("node"), "-e", script, f"https://127.0.0.1:{server.server_port}"],
                           check=True, timeout=20, input=target.read_bytes(),
                           cwd=Path(__file__).resolve().parents[1] / "mobile/app",
                           env={**os.environ, "TEST_INVITE": pairing.code, "NODE_EXTRA_CA_CERTS": str(root / "ca.pem")})
        finally:
            server.shutdown()
            thread.join()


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


def test_pairing_expiry_and_single_use(monkeypatch):
    now = [0]
    monkeypatch.setattr(api.time, "monotonic", lambda: now[0])
    invitation = api.Pairing()
    header = ("Pair " + invitation.code).encode()
    now[0] = 300
    assert invitation.exchange(header) is None
    invitation = api.Pairing()
    header = ("Pair " + invitation.code).encode()
    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(filter(None, pool.map(invitation.exchange, [header] * 4)))
    assert len(sessions) == 1
    auth = ("Bearer " + sessions[0]).encode()
    assert invitation.authorized(auth)
    now[0] += 12 * 3600
    assert not invitation.authorized(auth)


def test_pair_only_server_revocation_and_scope(root):
    pairing = api.Pairing()
    code = pairing.code
    with ThreadingHTTPServer(("127.0.0.1", 0), api.handler(root, "", pairing=pairing)) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            def call(method, path, auth, status):
                with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=4)) as conn:
                    conn.request(method, path, headers={"Authorization": auth})
                    response = conn.getresponse()
                    body = response.read()
                    assert response.status == status
                    assert response.getheader("Cache-Control") == "no-store"
                    assert code.encode() not in body
                    return json.loads(body)

            call("GET", "/v1/summary", "Bearer ", 401)
            call("GET", "/v1/summary", "Pair " + code, 401)
            call("POST", "/v1/pair?code=bad", "Pair " + code, 404)
            call("POST", "/v1/pair", "Pair wrong", 401)
            session = call("POST", "/v1/pair", "Pair " + code, 200)["session"]
            call("POST", "/v1/pair", "Pair " + code, 401)
            auth = "Bearer " + session
            assert session not in json.dumps(call("GET", "/v1/summary", auth, 200))
            call("DELETE", "/v1/pair", "Bearer wrong", 401)
            call("DELETE", "/v1/pair", auth, 200)
            call("GET", "/v1/summary", auth, 401)
        finally:
            http.shutdown()
            thread.join()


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


def test_account_devices_are_persistent_scoped_and_revocable(root, tmp_path):
    from prism_trader.mobile_accounts import Accounts

    db_path = tmp_path / "mobile-accounts.sqlite"
    accounts = Accounts(db_path)
    old_pairing = api.Pairing()
    server = ThreadingHTTPServer(("127.0.0.1", 0), api.handler(root, TOKEN, pairing=old_pairing, accounts=accounts))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(method, path, authorization="", data=None):
        headers = {"Authorization": authorization}
        if data is not None:
            headers["Content-Type"] = "application/json"
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as client:
            client.request(method, path, json.dumps(data).encode() if data is not None else None, headers)
            res = client.getresponse()
            return res.status, json.loads(res.read())

    def pair(name, device):
        code = "Pair " + accounts.invite(name)
        status, session = request("POST", "/v1/account/pair", code, {"device": device})
        assert status == 200
        assert request("POST", "/v1/account/pair", code, {"device": device})[0] == 401
        assert code.removeprefix("Pair ").encode() not in db_path.read_bytes()
        assert session["session"].encode() not in db_path.read_bytes()
        return session, "Bearer " + session["session"]

    try:
        a, ak = pair("alice", "iPhone")
        b, bk = pair("alice", "备用 Android")
        outsider, other = pair("bob", "Android")
        assert a["account_id"] == b["account_id"] != outsider["account_id"]
        assert a["device_id"] != b["device_id"]
        assert Accounts(db_path).authorized(ak.encode())
        assert request("GET", "/v1/summary", ak)[0] == 200
        assert request("GET", "/v1/summary", "Bearer " + TOKEN)[0] == 200
        assert request("GET", "/v1/account/devices", "Bearer " + TOKEN)[0] == 401
        legacy = request("POST", "/v1/pair", "Pair " + old_pairing.code)[1]["session"]
        assert request("GET", "/v1/summary", "Bearer " + legacy)[0] == 200
        assert request("GET", "/v1/account/devices", "Bearer " + legacy)[0] == 401
        status, group = request("GET", "/v1/account/devices", ak)
        assert status == 200 and group["current_device"] == a["device_id"]
        assert {device["id"] for device in group["devices"]} == {a["device_id"], b["device_id"]}
        assert {device["name"] for device in group["devices"]} == {"iPhone", "备用 Android"}
        target = "/v1/account/devices/" + b["device_id"]
        assert request("DELETE", target, other)[0] == 404
        assert request("GET", "/v1/summary", bk)[0] == 200
        assert request("DELETE", target, ak) == (200, {"revoked": True})
        assert request("GET", "/v1/summary", bk)[0] == 401
        assert not Accounts(db_path).authorized(bk.encode())
        assert request("DELETE", "/v1/account/devices/" + a["device_id"], ak)[0] == 200
        assert request("GET", "/v1/account/devices", ak)[0] == 401
        assert request("GET", "/v1/summary", other)[0] == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_account_expiration_and_atomic_invite(tmp_path):
    from prism_trader.mobile_accounts import Accounts, INVITE_TTL, SESSION_TTL

    now = 1_700_000_000
    path = tmp_path / "accounts.sqlite"
    accounts = Accounts(path, clock=lambda: now)
    expired = ("Pair " + accounts.invite("alice")).encode()
    now += INVITE_TTL
    assert accounts.exchange(expired, "phone") is None
    fresh = ("Pair " + accounts.invite("alice")).encode()
    with pytest.raises(ValueError):
        accounts.exchange(fresh, "invalid\nlabel")
    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(pool.map(lambda i: Accounts(path, clock=lambda: now).exchange(fresh, f"phone{i}"), range(4)))
    active, = [record for record in sessions if record is not None]
    header = ("Bearer " + active["session"]).encode()
    assert accounts.authorized(header)
    now += SESSION_TTL
    assert not Accounts(path, clock=lambda: now).authorized(header)
    assert accounts.devices(header) is None


def test_account_database_rejects_public_permissions(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    from prism_trader.mobile_accounts import Accounts

    db = tmp_path / "public.sqlite"
    db.touch()
    db.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        Accounts(db)


def test_local_paper_export_only(tmp_path):
    base = tmp_path / "data/paper"
    (base / "accounts").mkdir(parents=True)
    account = dict(updated_at=NOW.isoformat(), cash={"US": 123, "HK": 0},
                   positions={"ABC.US": dict(quantity=2, avg_cost=8)},
                   pending_orders=[{"token": "do-not-copy"}])
    path = base / "accounts/H111.json"
    path.write_text(json.dumps(account))
    fill = dict(broker="local", hypothesis_id="H111", event="order_filled", symbol="ABC.US",
                side="BUY", quantity=1, price=10, fee=0, fill_date="2026-12-10", order_id="do-not-copy")
    rows = [dict(fill, price=i+1) for i in range(30)]
    order = dict(fill, event="order_submitted", trade_date="2026-12-09", quantity=2, ref_price=30,
                 reason="do-not-copy", basis=dict(rule="global_tsmom", weight=.2, note="do-not-copy"))
    rows.extend([order, dict(order, hypothesis_id="H222", basis=dict(rule="low_vol_defense", weight=.8)),
                 dict(fill, trade_date=order["trade_date"], ref_price=30, requested_quantity=2, price=31)])
    rows.extend([dict(fill, broker="longbridge-paper"), dict(fill, hypothesis_id="H222"),
                 dict(fill, event="paper_run", at=NOW.isoformat())])
    for value in (120, 140):
        rows.append(dict(fill, event="paper_close", markets={"US":{"date":"2026-12-11","equity":value}}))
    (base / "audit.jsonl").write_text("".join(json.dumps(x)+"\n" for x in rows))
    target = tmp_path / "out.prism.json"
    assert "local_paper" not in api.summary(tmp_path, NOW)
    api.export_json(tmp_path, target, NOW, paper=["H111"])
    raw = target.read_text(encoding="utf8")
    assert "do-not-copy" not in raw
    record, = json.loads(raw)["local_paper"]
    assert record["history"] == {"US":[{"date":"2026-12-11","equity":120}], "HK":[]}
    assert record["pending"] == 1 and record["last_run"] == NOW.isoformat()
    assert record["fill_count"] == 31 and len(record["fills"]) == 30
    assert record["fills"][0]["price"] == 31
    assert record["fills"][0]["signal"] == dict(date="2026-12-09", reference=30, requested=2,
                                                 rule="global_tsmom", weight=.2)
    assert "signal" not in record["fills"][1]
    assert record["positions"] == [dict(symbol="ABC.US", quantity=2, cost=8)]
    assert json.loads(path.read_text()) == account
    bad = tmp_path / "bad.prism.json"
    for codes in (["../H111"], ["H111", "H111"], ["H999"]):
        with pytest.raises(ValueError):
            api.export_json(tmp_path, bad, NOW, paper=codes)
    account["cash"]["US"] = float("nan")
    path.write_text(json.dumps(account))
    with pytest.raises(ValueError):
        api.export_json(tmp_path, bad, NOW, paper=["H111"])
    assert not bad.exists()


def test_private_paper_grants_are_isolated(root, tmp_path):
    from prism_trader.mobile_accounts import Accounts

    accounts = Accounts(tmp_path / "private.sqlite")
    def device(name):
        return accounts.exchange(("Pair " + accounts.invite(name)).encode(), "phone")

    owner, other = device("alice"), device("bob")
    token = "Bearer " + owner["session"]
    base = root / "data/paper"
    (base / "accounts").mkdir(parents=True)
    (base / "audit.jsonl").write_text("")
    account = dict(updated_at="2020-01-01T00:00:00Z", cash={"US": 10, "HK": 0},
                   positions={}, pending_orders=[])
    (base / "accounts/H123.json").write_text(json.dumps(account))
    for grant in ["missing:H123", "alice:../", "alice:"]:
        with pytest.raises(ValueError):
            api.handler(root, TOKEN, accounts=accounts, paper_access=[grant])
    from prism_trader.mobile_quotes import QuoteFeed
    feed = QuoteFeed(accounts, ["alice:ABC.US"], lambda: None)
    service = api.handler(root, TOKEN, accounts=accounts, paper_access=["alice:H123"], quotes=feed)
    with ThreadingHTTPServer(("127.0.0.1", 0), service) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(header, path="/v1/summary"):
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as client:
                client.request("GET", path, headers={"Authorization": header})
                response = client.getresponse()
                return response.status, json.loads(response.read())

        try:
            assert "paired_quotes" not in get("Bearer " + TOKEN)[1]
            assert "paired_quotes" not in get("Bearer " + other["session"])[1]
            assert "paired_quotes" not in get(token, "/v1/health")[1]
            assert not feed.cache
            assert get(token)[1]["paired_quotes"] == {"status":"unavailable","account":owner["account_id"]}
            result = get(token)[1]["paired_paper"]
            assert result["account"] == owner["account_id"]
            assert [r["id"] for r in result["records"]] == ["H123"]
            assert "paired_paper" not in get("Bearer " + TOKEN)[1]
            assert "paired_paper" not in get("Bearer " + other["session"])[1]
            assert "paired_paper" not in get(token, "/v1/health")[1]
            accounts.revoke(token.encode(), owner["device_id"])
            assert get(token)[0] == 401
        finally:
            server.shutdown()
            thread.join()


def test_replay_is_filtered_history_independent_of_screen_expiry(root):
    path = root / "results/daily/2026-12-12.json"
    data = json.loads(path.read_text())
    brief = data["brief"]
    row = dict(previous="2026-11-02", prior_budget=1, budget=0, cash=1, benchmark=-.04,
               breadth=.2, synthetic=True, positions="secret")
    brief["research"] = dict(session="2026-12-01", market="US", count=7, snapshot=row,
                             title="secret", items=["secret"])
    path.write_text(json.dumps(data))
    current = api.summary(root, NOW)["daily"]
    assert current["halted"] and current["replay"]["budget"] == 0
    assert "secret" not in api.encode(current)
    expired = api.summary(root, NOW+timedelta(hours=2))["daily"]
    assert expired["status"] == "expired" and "markets" not in expired
    assert expired["replay"] == current["replay"]
    del brief["expires_at"]
    path.write_text(json.dumps(data))
    assert api.daily(path.parent, NOW)["replay"] == current["replay"]
    for bad in (dict(previous="2027-01-01"), dict(cash=.9), dict(budget=True),
                dict(benchmark=float("nan")), dict(budget=1)):
        brief["research"]["snapshot"] = dict(row, **bad)
        path.write_text(json.dumps(data))
        assert "replay" not in api.daily(path.parent, NOW)
