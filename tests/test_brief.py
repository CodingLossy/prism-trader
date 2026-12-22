import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prism_trader import brief, screen

NOW = datetime(2026, 12, 12, 8, tzinfo=timezone.utc)


def packet(step=1):
    days = [NOW.date() - timedelta(days=61-i) for i in range(61)]
    evidence, values = {}, {}
    for i in range(1, 4):
        sym = f"{i}.HK"
        annual = dict(observed=NOW.isoformat(), cik=None, batch="abc", end="2025-12-31",
                      amounts=dict(TotalAssets=100, TotalLiability=30, NetProfit=5, NetOperateCashFlow=8))
        bars = [[100+step*k, 1000] for k in range(61)]
        evidence[sym] = dict(annual=annual, moves=[], close_volume=bars)
        values[sym] = screen.factors(annual, dict(zip(days, bars)), days, NOW.date(), sym, [])
    group = dict(universe=dict.fromkeys(values), status="ok", sessions=[d.isoformat() for d in days],
                 evidence=evidence, ranking=screen.rank(values), excluded={})
    return dict(model="peer-v1", directions=screen.DIRECTION, generated=NOW.isoformat(),
                cutoff=NOW.isoformat(), markets={"HK": group})


def write(tmp_path, data):
    path = tmp_path / "20261212T080000000000Z.json"
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def test_research_and_halt(tmp_path):
    path = write(tmp_path, packet())
    report = brief.build(path, NOW)
    assert report["candidates"] == ["1.HK", "2.HK", "3.HK"]
    assert [r["rank"] for r in report["markets"]["HK"]["rows"]] == [1, 1, 1]
    halted = brief.build(path, NOW, halted=True)
    assert not halted["candidates"] and "熔断" in brief.headline(halted)


def test_no_positive_momentum(tmp_path):
    report = brief.build(write(tmp_path, packet(-1)), NOW, {"signals": 99})
    assert report["state"] == "已复核"
    assert not report["candidates"]
    assert "99 条信号" in brief.page(report)
    assert "20 日涨跌非正" in brief.page(report)


@pytest.mark.parametrize("change", ["score", "close", "exclusion", "future", "wrong_market", "infinite"])
def test_bad_input(tmp_path, change):
    data = packet()
    group = data["markets"]["HK"]
    ev = group["evidence"]["1.HK"]
    if change == "score":
        group["ranking"][0]["score"] = 99
    elif change == "close":
        ev["close_volume"][-1][0] += 1
    elif change == "exclusion":
        group["excluded"]["2.HK"] = "missing"
    elif change == "future":
        ev["annual"]["observed"] = (NOW+timedelta(seconds=1)).isoformat()
    elif change == "wrong_market":
        group["universe"]["A.US"] = "1"
    else:
        ev["close_volume"][0][0] = float("inf")
    report = brief.build(write(tmp_path, data), NOW)
    assert not report["markets"]["HK"]["rows"] and not report["candidates"]


def test_clock_and_missing(tmp_path):
    assert not brief.build(None, NOW)["candidates"]
    path = write(tmp_path, packet())
    assert not brief.build(path, NOW - timedelta(seconds=1))["markets"]
    assert not brief.build(path, NOW + timedelta(hours=37))["markets"]
    path.write_bytes(b"{")
    assert not brief.build(path, NOW)["markets"]


def test_daily_uses_saved_snapshot_offline(tmp_path, monkeypatch):
    import pandas as pd
    from prism_trader.ops.daily import run_daily

    folder = tmp_path / "screens"
    folder.mkdir()
    write(folder, packet(-1))
    monkeypatch.setattr(screen, "refresh", lambda *_: pytest.fail("unexpected refresh"))
    result = run_daily(db_path=tmp_path / "bars.duckdb", ledger_path=tmp_path / "ledger.jsonl",
                       paper_dir=tmp_path / "paper", risk_file=Path("config/risk.toml"),
                       fetcher=None, extra_pools=(), hypotheses=[], now_utc=pd.Timestamp(NOW),
                       report_dir=tmp_path / "daily", replay_path=tmp_path / "missing.json")
    assert "历史回测不可用" in result.text()
    assert result.cohort["counts"] == {"control": 3}
    assert result.brief["state"] == "已复核"
    assert "没有符合条件" in result.text()
    assert (tmp_path / "daily/2026-12-12.html").is_file()
    assert result.to_dict()["brief"]["markets"]["HK"]["size"] == 3


def test_cohort_archive(tmp_path):
    import sqlite3
    from contextlib import closing
    from prism_trader.cohorts import archive

    data = packet()
    group = data["markets"]["HK"]
    group["universe"]["4.HK"] = None
    group["evidence"]["4.HK"] = packet(-1)["markets"]["HK"]["evidence"]["1.HK"]
    factors = {r["symbol"]: r["factors"] for r in group["ranking"]}
    factors["4.HK"] = packet(-1)["markets"]["HK"]["ranking"][0]["factors"]
    group["ranking"] = screen.rank(factors)
    path = write(tmp_path, data)
    report = brief.build(path, NOW)
    db = tmp_path / "cohorts.sqlite"
    saved = archive(db, path, report, ["1.HK", "5.HK"])
    assert saved["counts"] == {"candidate": 3, "control": 1}
    assert saved["watch_outside_screen"] == ["5.HK"]
    assert not archive(db, path, report)["inserted"]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM members").fetchone() == (4,)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM members")
    assert archive(tmp_path / "halt.db", path, brief.build(path, NOW, halted=True))["counts"] == {"halted": 4}
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        archive(db, path, report)


def test_decision_brief_as_of_and_halt(tmp_path):
    from prism_trader.paper.shadow import demo

    replay = demo()
    replay["source"] = "<test>"
    report = brief.build(None, NOW, halted=True)
    brief.attach_replay(report, write(tmp_path, replay))
    research = report["research"]
    assert len(research["items"]) == 3 and "未准入" in research["note"]
    assert "熔断" in brief.headline(report) and not report["candidates"]
    assert "&lt;test&gt;" in brief.page(report)
    assert research["items"][1] in list(brief.lines(report))
    # Reviews maturing after the decision must not affect any displayed figures.
    replay["reviews"] = [r for r in replay["reviews"] if r["as_of"] <= research["session"]]
    brief.attach_replay(report, write(tmp_path, replay))
    assert report["research"]["items"] == research["items"]

    replay["decisions"] = replay["decisions"][:1]
    brief.attach_replay(report, write(tmp_path, replay))
    assert "首次记录" in report["research"]["items"][0]
    assert "证据不足" in report["research"]["items"][1]
    replay["end"] = "2099-01-01"
    brief.attach_replay(report, write(tmp_path, replay))
    assert report["research"]["items"] == []


def test_decision_brief_cash_and_invalid_budget(tmp_path):
    def plan(day):
        obs = [dict(session=f"2025-01-{d:02}", breadth=.2, benchmark_return=-.02) for d in (day-1, day)]
        return dict(session=obs[-1]["session"], observations=obs, status="evaluated", market="US",
                    mode="normal", positions={"XLF.US": {"target": 0}}, budget=0, cash=1)

    replay = dict(decisions=[plan(2), plan(3)], end="2025-01-03", reviews=[])
    report = brief.build(None, NOW)
    brief.attach_replay(report, write(tmp_path, replay))
    change = report["research"]["items"][0]
    assert "无新变化" in change and "现金 100.0%" in change and "40%" in change
    replay["decisions"][-1]["budget"] = 1
    brief.attach_replay(report, write(tmp_path, replay))
    assert report["research"]["items"] == []


@pytest.mark.parametrize("active", [True, False, None])
def test_daily_preserves_halt_when_screening_fails(tmp_path, monkeypatch, active):
    import pandas as pd
    from prism_trader.ops.daily import run_daily
    from prism_trader import mobile_api

    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "kill_switch.json").write_text("{" if active is None else json.dumps({"active": active}))
    folder = tmp_path / "daily"
    def missing_screen(_folder):
        raise OSError("unavailable")

    monkeypatch.setattr(brief, "latest", missing_screen)
    result = run_daily(db_path=tmp_path / "bars.duckdb", ledger_path=tmp_path / "ledger.jsonl",
                       paper_dir=paper, risk_file=Path("config/risk.toml"), fetcher=None, extra_pools=(),
                       hypotheses=[], now_utc=pd.Timestamp(NOW), report_dir=folder)
    assert result.brief["halted"] is active and not result.brief["candidates"]
    assert brief.headline(result.brief) in (folder / "2026-12-12.html").read_text(encoding="utf8")
    phone = mobile_api.daily(folder, NOW)
    assert "markets" not in phone
    if active is None:
        assert "状态未知" in result.text() and phone["reason"] == "risk_unavailable"
    else:
        assert phone["status"] == "unverified" and phone["halted"] is active


def test_unknown_halt_blocks_otherwise_valid_screen(tmp_path):
    report = brief.build(write(tmp_path, packet()), NOW, halted=None)
    assert not report["markets"] and not report["candidates"]
    assert "状态未知" in brief.headline(report)
