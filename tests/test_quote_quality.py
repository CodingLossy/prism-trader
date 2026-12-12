import json
from datetime import datetime, timedelta, timezone

import pytest

from prism_trader.watch import quality
from prism_trader.watch.monitor import scan_once

NOW = datetime(2026, 12, 11, 10)
Q = dict(last_price=100, prev_close=99, low=97, high=101, quote_time="2026-12-11 10:00:00")


@pytest.mark.parametrize("bad", [
    {"last_price": None}, {"last_price": float("nan")}, {"prev_close": float("inf")},
    {"prev_close": 0}, {"quote_time": ""}, {"quote_time": "2026-12-11 10:00:01"},
    {"quote_time": "2026-12-11 09:45:00"}, {"low": 101}, {"high": 99}, {"prev_close": 70},
])
def test_reject(bad):
    assert quality.assess({**Q, **bad}, NOW)["blocked"]


@pytest.mark.parametrize("ref", [None, (0, NOW), (101, NOW), (100, NOW - timedelta(seconds=61)),
                                 (100, NOW + timedelta(seconds=1))])
def test_required_reference(ref):
    assert quality.assess(Q, NOW, require_reference=True, reference=ref)["blocked"]


def test_levels():
    assert quality.assess(Q, NOW + timedelta(seconds=899))["score"] == 80
    assert quality.assess(Q, NOW, require_reference=True, reference=(100, NOW))["score"] == 100


def test_reference_identity():
    line = b'v_hk00700="100~name~00700~100' + b'~' * 27 + b'2026/12/11 10:00:00~";\n'
    assert quality.parse_tencent(line, ["700.HK"]) == {"700.HK": (100, NOW)}
    assert not quality.parse_tencent(line + line, ["700.HK"])
    assert not quality.parse_tencent(line.replace(b"hk00700", b"hk00388"), ["700.HK"])


def test_quarantine_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_WATCH_TENCENT_HK", "1")
    cfg = tmp_path / "watch.toml"
    cfg.write_text('[[stocks]]\nsymbol="700.HK"\nname="HK"\nlot_size=100\nstop_loss=101\n')
    journal = tmp_path / "j.jsonl"
    def scan(other):
        monkeypatch.setattr(quality, "references", lambda _: {"700.HK": (other, NOW)})
        return scan_once(config_path=cfg, state_path=tmp_path / "state.json", journal_path=journal,
                         env_file=tmp_path / "missing", now=NOW.replace(tzinfo=timezone(timedelta(hours=8))),
                         live_fetcher=lambda _: ({"700.HK": Q}, {}, {}), news_fetcher=lambda _: {})
    bad = scan(105)
    assert bad["quality_blocked"] == ["700.HK"]
    assert bad["stocks"][0]["last_price"] is None
    assert [a["kind"] for a in bad["new_alerts"]] == ["QUALITY_RISK"]
    assert not journal.exists() or not journal.read_bytes()
    assert not (tmp_path / "watch_daily_closes.json").exists()
    good = scan(100)
    assert good["quality_blocked"] == []
    assert [a["kind"] for a in good["new_alerts"]] == ["STOP_LOSS"]
    assert json.loads(journal.read_text(encoding="utf8"))["kind"] == "STOP_LOSS"


def test_outage(tmp_path, monkeypatch):
    monkeypatch.delenv("PRISM_WATCH_TENCENT_HK", raising=False)
    cfg = tmp_path / "watch.toml"
    cfg.write_text('[[stocks]]\nsymbol="700.HK"\nname="HK"\nlot_size=100\n')
    def outage(_):
        raise TimeoutError("private")
    result = scan_once(config_path=cfg, state_path=tmp_path / "state.json", journal_path=None,
                       env_file=tmp_path / "missing", live_fetcher=outage, news_fetcher=lambda _: {})
    assert result["quality_blocked"] == ["700.HK"]
    assert result["new_alerts"] == []
    assert "private" not in json.dumps(result)


def test_mobile_hides_blocked_price():
    from prism_trader.mobile import brief
    row = dict(Q, symbol="700.HK", quality={"blocked": True})
    now = NOW.replace(tzinfo=timezone(timedelta(hours=8)))
    data = brief(dict(stocks=[row], scan_at=Q["quote_time"]), now)
    assert "price" not in data["stocks"][0]
