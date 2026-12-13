import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

import pytest

from prism_trader import mobile_api, research_sync as sync

NOW = datetime(2026, 12, 12, 16, tzinfo=timezone.utc)
DAYS = [date(2026, 11, 2)+timedelta(days=i) for i in range(40) if i % 7 < 5]


def archive(db):
    db.executescript("""
        CREATE TABLE runs(digest, model, recorded);
        CREATE TABLE members(digest, symbol, session, role);
        INSERT INTO runs VALUES('first','peer-v1','2026-11-03T15:00:00+00:00'),
                               ('later','peer-v1','2026-11-03T16:00:00+00:00');
        INSERT INTO members VALUES('first','A.US','2026-11-02','candidate'),
                                  ('first','B.US','2026-11-02','control'),
                                  ('later','A.US','2026-11-02','control'),
                                  ('later','B.US','2026-11-02','candidate');
    """)


def prices():
    return {s: {d: [10, c, 100] for d in DAYS} for s, c in
            [('A.US', 12), ('B.US', 9), ('SPY.US', 11)]}


def test_after_open_and_revisions():
    with closing(sqlite3.connect(":memory:")) as db:
        archive(db)
        bars = prices()
        stats, issues = sync.settle(db, NOW, {"US": DAYS}, bars)
        assert not issues and stats["US"]["paired"] == 1
        assert stats["US"]["spread"] == pytest.approx(.3)
        assert stats["US"]["excess"] == pytest.approx(.1)
        row = db.execute("SELECT digest,evidence FROM comparisons WHERE horizon=20").fetchone()
        assert row[0] == "first" and json.loads(row[1])["days"][0] == "2026-11-04"
        bars["A.US"][DAYS[21]][1] = 90
        assert sync.settle(db, NOW, {"US": DAYS}, bars)[0] == stats
        assert db.execute("SELECT COUNT(*) FROM comparisons").fetchone()[0] == 5
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM comparisons")


def test_missing_peer_retries_and_control_only():
    with closing(sqlite3.connect(":memory:")) as db:
        archive(db)
        db.execute("UPDATE members SET role='control'")
        bars = prices()
        del bars["B.US"][DAYS[5]]
        stats, issues = sync.settle(db, NOW, {"US": DAYS}, bars)
        assert len(issues) == 1 and not stats["US"]["settled"]
        assert db.execute("SELECT max(horizon) FROM comparisons").fetchone()[0] == 3
        stats, issues = sync.settle(db, NOW, {"US": DAYS}, prices())
        assert not issues and stats["US"]["settled"] == 1
        assert stats["US"]["paired"] == 0 and stats["US"]["spread"] is None


def test_incomplete_period():
    with closing(sqlite3.connect(":memory:")) as db:
        archive(db)
        stamp = datetime(2026, 11, 4, 22, tzinfo=timezone.utc)
        stats, issues = sync.settle(db, stamp, {"US": DAYS}, prices())
        assert not issues and not stats["US"]["settled"]
        assert not db.execute("SELECT * FROM comparisons").fetchall()


def test_sync_and_mobile(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "results/daily").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    for pool in ("screen", "research_us", "research_hk"):
        (tmp_path / "config" / (pool+".json")).write_text("{}")
    monkeypatch.setattr(sync.screen, "universe", lambda raw: {"A.US": None})
    monkeypatch.setattr(sync, "load_watch_config", lambda path: type("Watch", (), {"symbols": ["QQQ.US"]}))
    with closing(sqlite3.connect(tmp_path / "data/cohorts.sqlite")) as db:
        archive(db)
    (tmp_path / "results/daily/2026-12-13.json").write_text('{"cohort":{"digest":"later"}}')

    def fake(source, dates, symbols, watch, path, *, validated, verify):
        assert symbols == {"QQQ.US", "A.US", "B.US"} and verify
        validated.update(prices())
        return {s: {"returns": {"20": {}}, "internal": "secret"} for s in symbols}

    monkeypatch.setattr(sync.history, "collect", fake)
    report = sync.sync(tmp_path, NOW, None, lambda *_: DAYS, verify=True)
    assert report["status"] == "ok"
    path = tmp_path / "results/research_sync.json"
    path.write_text(json.dumps(report))
    data = mobile_api.summary(tmp_path, NOW)
    assert data["research"]["markets"]["US"]["paired"] == 1
    assert "secret" not in mobile_api.encode(data) and "QQQ.US" not in mobile_api.encode(data)
    assert mobile_api.health(data)["research"]["usable"] == 3
    assert mobile_api.summary(tmp_path, NOW+timedelta(days=2))["research"]["status"] == "expired"
    report["markets"]["US"]["paired"] = 2
    path.write_text(json.dumps(report))
    assert mobile_api.summary(tmp_path, NOW)["research"]["status"] == "invalid"
