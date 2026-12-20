import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

from prism_trader.cli import main
from prism_trader.ops import agent_daily as job
from prism_trader.watch.notify import NotifyResult, send_wechat


CONFIG = Path("data/agent-us.toml")
LOCAL = 'symbols = ["PRIVATE.US"]\nfile = "daily.csv"\n'


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    CONFIG.parent.mkdir()
    CONFIG.write_text(LOCAL)
    clock = [pd.Timestamp("2025-03-07T21:15Z")]
    monkeypatch.setattr(job, "now", lambda: clock[0])
    monkeypatch.setattr(job, "send_wechat", lambda *a, **kw: pytest.fail("unexpected send"))
    Path("daily.csv").write_text(
        "symbol,trade_date,source,adjust,open,high,low,close\n" +
        "".join(f"{s},{day},fixture,ratio,100,110,90,101\n"
                for s in ("SPY.US", "PRIVATE.US") for day in ("2025-03-07", "2025-03-10")))
    return clock


def run(mode="execute"):
    return job.poll("US", Path("missing.duckdb"), Path("missing.toml"), mode)


def test_preview_and_market_windows(project, capsys):
    assert main(["agent-daily", "--market", "US"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "preview"
    assert run("status") == {"status": "missing"}
    for t in ("2025-03-07T21:14Z", "2025-03-09T13:00Z", "2025-03-10T19:59Z"):
        project[0] = pd.Timestamp(t)
        assert run()["status"] == "outside_window"
    assert list(Path("data").iterdir()) == [CONFIG]
    assert str(job.window("US", pd.Timestamp("2025-03-10T20:15Z"))) == "2025-03-10"
    assert str(job.window("HK", pd.Timestamp("2025-03-10T08:15Z"))) == "2025-03-10"
    assert job.window("HK", pd.Timestamp("2025-03-11T01:30Z")) is None


def test_pipeline_and_deduplication(project):
    first = run()
    assert first["status"] == "ok" and first["notifications"] == {}
    assert "quality" not in first
    assert run() == first
    project[0] = pd.Timestamp("2025-03-10T20:15Z")
    second = run()
    assert second["status"] == "ok" and second["total_return"] == 0
    assert second["quality"]["closed"] == 0
    assert second["windows"]["5"] == {"status": "insufficient", "available": 1, "required": 5}
    assert len(list(Path("results/agent").glob("*.json"))) == 2
    assert run("status") == second
    assert run() == second


def test_node_report_preserves_provenance_and_last_good_result(project):
    from scripts.node_research import publish

    report = run()
    publish("US", report)
    path = Path("results/node/US-latest.json")
    first = path.read_bytes()
    summary = json.loads(first)
    assert summary["daily"]["adjust"] == "ratio"
    assert summary["daily"]["source"] == "fixture"
    assert summary["session"] == "2025-03-07"
    assert summary["sha256"] == report["sha256"]
    assert b"PRIVATE.US" not in first
    from prism_trader.mobile_api import summary
    brief = summary(Path("."), project[0])["close_briefs"]["US"]
    assert brief["status"] == "ok" and brief["total"] == 1 and brief["candidates"] == 0
    assert brief["source"] == "fixture" and "PRIVATE.US" not in json.dumps(brief)
    assert summary(Path("."), project[0] + pd.Timedelta(days=1))["close_briefs"]["US"] == {"status": "expired"}
    Path("results/node/US-status.json").write_text('{"market":"US","status":"failed"}')
    assert summary(Path("."), project[0])["close_briefs"]["US"] == {"status": "unverified"}
    Path("results/agent/US-2025-03-07.json").write_text("{}")
    assert summary(Path("."), project[0])["close_briefs"]["US"] == {"status": "invalid"}
    with pytest.raises(ValueError, match="digest"):
        publish("US", dict(report, sha256="invalid"))
    assert path.read_bytes() == first


def test_node_preview_subprocess(project, capsys):
    import sys
    if sys.platform != "linux":
        pytest.skip("Linux node scheduling")
    from scripts import node_research

    assert node_research.cycle(["US"], False) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "preview"
    assert not Path("results").exists()


def test_node_serial_execution_and_lock(project, monkeypatch):
    import sys
    if sys.platform != "linux":
        pytest.skip("Linux directory lock")
    from scripts import node_research as node
    import fcntl
    import os

    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert node.cycle(["US"], True) == 2
    finally:
        os.close(fd)
    calls = []

    def job(code, execute, lock):
        calls.append(code)
        return "failed" if code == "US" else "waiting"

    monkeypatch.setattr(node, "poll", job)
    assert node.cycle(["US", "HK"], True) == 1
    assert calls == ["US", "HK"]
    assert json.loads(Path("results/node/HK-status.json").read_text())["status"] == "waiting"


def test_node_poll_does_not_echo_provider_errors(monkeypatch, capsys):
    from scripts import node_research as node
    import subprocess

    def invoke(cmd, **kwargs):
        assert "--execute" not in cmd
        return subprocess.CompletedProcess(cmd, 1, stdout=b"PRIVATE-ERROR")

    monkeypatch.setattr(node.subprocess, "run", invoke)
    assert node.poll("US", False, 1) == "failed"
    assert not any(capsys.readouterr())


def test_wait_for_complete_data_and_kill_switch(project):
    src = Path("daily.csv")
    full = src.read_text()
    src.write_text("\n".join(s for s in full.splitlines() if "PRIVATE.US" not in s))
    assert run()["status"] == "waiting"
    src.write_text(full)
    switch = Path("data/paper/kill_switch.json")
    switch.parent.mkdir()
    switch.write_text('{"active":true}')
    assert run()["stage"] == "safety"
    assert not Path("results").exists()
    switch.write_text('{"active":false}')
    assert run()["status"] == "ok"


def test_recover_after_publish_and_retry_only_failed_channel(project, monkeypatch):
    CONFIG.write_text(LOCAL + 'channels = ["wecom", "pushplus"]\n')
    calls = []

    def send(title, message, *, channels, post):
        channel, = channels
        calls.append((channel, title, message))
        if len(calls) == 1:
            raise RuntimeError("PRIVATE_TOKEN")
        return [NotifyResult(channel, True, "PRIVATE_TOKEN")]

    monkeypatch.setattr(job, "send_wechat", send)
    original = job.settle
    monkeypatch.setattr(job, "settle", lambda *args: 1 / 0)
    first = run()
    assert first["stage"] == "settle" and first["status"] == "failed"
    record = Path("results/agent/US-2025-03-07.json")
    raw = record.read_bytes()
    assert first["notifications"] == {"pushplus": "failed", "wecom": "sent"}
    run()
    assert len(calls) == 2
    assert run("retry")["notifications"]["pushplus"] == "sent"
    assert len(calls) == 3 and calls[-1][0] == "pushplus"
    monkeypatch.setattr(job, "settle", original)
    assert run()["status"] == "ok"
    assert raw == record.read_bytes()
    run()
    assert len(calls) == 5
    assert "PRIVATE" not in str(calls) + str(first) + str(run("status"))


def test_provider_failure_hidden_and_preview_offline(project, monkeypatch):
    from prism_trader.data import byok

    calls = []

    def sync(provider, symbols, start, end, path, replace):
        calls.append((provider, str(start), str(end), path.name, replace))
        raise RuntimeError("SECRET")

    CONFIG.write_text('symbols=["PRIVATE.US"]\nprovider="api"\nstart=2020-01-01\n')
    monkeypatch.setattr(byok, "sync", sync)
    assert run("preview")["provider"] == "api" and not calls
    assert run()["stage"] == "prices"
    assert calls == [("api", "2020-01-01", "2025-03-07", "agent-us.parquet", True)]
    assert "SECRET" not in str(run("status"))


def test_send_channel_allowlist(project, monkeypatch):
    monkeypatch.setenv("PRISM_PUSHPLUS_TOKEN", "fake")
    monkeypatch.setenv("PRISM_WECOM_WEBHOOK", "https://example.invalid")
    monkeypatch.setenv("PRISM_SERVERCHAN_KEY", "fake")
    results = send_wechat("test", "test", channels={"pushplus"}, post=lambda *args: '{"code":200}')
    assert [r.channel for r in results] == ["pushplus"]


def test_untrusted_notification_origin_rejected():
    with pytest.raises(ValueError):
        job.post_notification("https://qyapi.weixin.qq.com.example.invalid/send", b"", {})


def test_no_retrospective_push_after_channel_change(project):
    assert run()["status"] == "ok"
    CONFIG.write_text(LOCAL + 'channels=["wecom"]\n')
    assert run()["notifications"] == {}
    assert run("retry")["notifications"] == {}


def test_interrupted_send_is_not_automatically_repeated(project, monkeypatch):
    CONFIG.write_text(LOCAL + 'channels=["wecom"]\n')

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(job, "send_wechat", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run()
    assert run()["notifications"] == {"wecom": "reserved"}
    assert run("status")["notifications"] == {"wecom": "reserved"}


def test_simultaneous_poll_only_one_delivery(project, monkeypatch):
    CONFIG.write_text(LOCAL + 'channels=["wecom"]\n')
    calls = []

    def send(*args, **kwargs):
        calls.append(1)
        return [NotifyResult("wecom", True, "ok")]

    monkeypatch.setattr(job, "send_wechat", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ["execute", "execute"]))
    assert all(result["status"] == "ok" for result in results)
    assert calls == [1]
    assert run("status")["notifications"] == {"wecom": "sent"}
