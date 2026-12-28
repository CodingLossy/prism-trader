"""只读 MCP 服务器：工具都标为只读、能查到数据、不会改动行情库，stdio 通信不被日志打乱。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import pytest

from prism_trader.data.store import BarStore
from prism_trader.research import hypothesis as hy

from test_paper_trading import HYPO_PASS, POOLS, _rising_bars


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "pools.toml").write_text(POOLS, encoding="utf-8")
    hdir = tmp_path / "research" / "hypotheses"
    hdir.mkdir(parents=True)
    (hdir / "P001.toml").write_text(HYPO_PASS, encoding="utf-8")
    db = tmp_path / "data" / "market.duckdb"
    with BarStore(db) as store:
        bars = {
            "SPY.US": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 400.0, 0.4),
            "QQQ.US": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 350.0, 0.35),
            "2800.HK": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 16.0, 0.02),
        }
        for adjust in ("none", "forward", "ratio"):
            store.ingest(bars, source="demo", adjust=adjust)
        store.replace_flags(["SPY.US"], date(2024, 1, 1), date(2024, 12, 31),
                            [("SPY.US", date(2024, 3, 1), "价格不一致", "测试标记")])
        store.ingest_macro({
            "BAMLH0A0HYM2": [(date(2024, 12, 30), 3.45), (date(2024, 12, 31), 3.50)],
            "VIXCLS": [(date(2024, 12, 30), 15.2), (date(2024, 12, 31), 16.0)],
        })
        ledger = hy.Ledger(tmp_path / "research" / "ledger.jsonl")
        h = hy.find_hypothesis("P001", hdir)
        hy.register(h, ledger, tmp_path / "config" / "pools.toml")
        hy.train(h, store, ledger, pools_file=tmp_path / "config" / "pools.toml")
        hy.test(h, store, ledger, pools_file=tmp_path / "config" / "pools.toml")
    (tmp_path / "config" / "watch.toml").write_text(
        '[monitor]\nbar_period = "Min_15"\n[[stocks]]\nsymbol = "100.HK"\nname = "MINIMAX-W"\nlot_size = 20\n',
        encoding="utf-8",
    )
    return tmp_path


def _call(server, name: str, args: dict | None = None):
    res = asyncio.run(server.call_tool(name, args or {}))
    if getattr(res, "is_error", False):
        raise AssertionError(res.content[0].text)
    sc = getattr(res, "structured_content", None)
    if sc is not None:
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_all_tools_are_read_only_and_none_can_trade(project):
    from prism_trader.mcp_server import build_server

    tools = asyncio.run(build_server(project).list_tools())
    names = {t.name for t in tools}
    # 工具清单写死：以后加任何工具都会让这里失败，逼着重新审查它是不是只读
    assert names == {
        "overview", "get_bars", "data_quality", "hypotheses", "hypothesis_detail",
        "current_signals", "paper_status", "daily_report", "recent_backtests", "run_backtest", "agent_review",
        "macro_indicators", "watch_snapshot", "watch_review", "event_insights", "research_brief", "event_study",
        "portfolio_stress", "portfolio_compare", "analog_pool",
    }
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


def test_new_research_mcp_tools_are_read_only(project):
    from prism_trader.mcp_server import build_server

    db = project / "data" / "market.duckdb"
    before = _digest(db)
    server = build_server(project)

    stress_res = _call(
        server,
        "portfolio_stress",
        {"weights": {"SPY.US": 0.6, "QQQ.US": 0.4}, "windows": [5, 20], "source": "demo"},
    )
    assert stress_res["schema"] == "prism.portfolio.stress.v1"
    assert stress_res["status"] == "ok"

    cmp_res = _call(
        server,
        "portfolio_compare",
        {"portfolios": {"a": {"SPY.US": 0.8, "QQQ.US": 0.2}, "b": {"SPY.US": 0.2, "QQQ.US": 0.8}}, "window": 60, "source": "demo"},
    )
    assert cmp_res["schema"] == "prism.portfolio.compare.v1"
    assert cmp_res["status"] == "ok"
    assert _digest(db) == before


def test_research_brief_filters_private_and_expired_data(tmp_path):
    from datetime import datetime, timedelta
    from prism_trader.mcp_server import build_server
    from prism_trader.mobile import BJ

    server = build_server(tmp_path)
    assert _call(server, "research_brief")["status"] == "missing"
    now = datetime.now(BJ)
    folder = tmp_path / "results/daily"
    folder.mkdir(parents=True)
    path = folder / f"{now.date()}.json"
    brief = dict(as_of=(now-timedelta(minutes=5)).isoformat(), halted=True,
                 expires_at=(now+timedelta(hours=1)).isoformat(), markets={})
    for market, symbol in (("US", "ABC.US"), ("HK", "700.HK")):
        row = dict(symbol=symbol, score=80, rank=1, factors={"momentum_20": 0.03},
                   candidate=True, strengths=[], risks=["risk"], event="event", account="secret")
        brief["markets"][market] = dict(status="ok", session=str(now.date()), rows=[row])
    path.write_text(json.dumps(dict(brief=brief, paper="secret")))
    data = _call(server, "research_brief", {"market": "HK"})
    assert set(data["markets"]) == {"HK"} and "secret" not in json.dumps(data)
    assert not data["markets"]["HK"]["rows"][0]["candidate"]
    brief["expires_at"] = (now-timedelta(minutes=1)).isoformat()
    path.write_text(json.dumps(dict(brief=brief)))
    expired = _call(server, "research_brief")
    assert expired["status"] == "expired" and "markets" not in expired
    path.write_text("bad json")
    assert _call(server, "research_brief")["status"] == "invalid"
    prompt = asyncio.run(server.get_prompt("review_research", {"market": "HK"}))
    assert "research_brief" in prompt.messages[0].content.text


def test_tools_return_data_without_touching_the_database(project):
    from prism_trader.mcp_server import build_server

    db = project / "data" / "market.duckdb"
    before = _digest(db)
    server = build_server(project)

    ov = _call(server, "overview")
    assert ov["coverage"]["SPY.US"]["ratio"]["bars"] > 300
    assert ov["suspicious_data_points"] == 1 and ov["hypotheses"]["count"] == 1

    bars = _call(server, "get_bars", {"symbol": "2800.HK", "adjust": "none", "limit": 5})
    assert bars["returned"] == 5 and bars["currency"] == "HKD" and bars["bars"][-1]["date"] == "2024-12-31"
    spy = _call(server, "get_bars", {"symbol": "SPY.US", "start": "2024-02-01", "end": "2024-03-31"})
    assert spy["suspicious_days"][0]["detail"] == "测试标记"

    assert _call(server, "data_quality", {"symbol": "SPY.US"})["flags"][0]["kind"] == "价格不一致"
    assert _call(server, "hypotheses")["hypotheses"][0]["status"] == "通过"
    detail = _call(server, "hypothesis_detail", {"hypo_id": "P001"})
    assert 'id = "P001"' in detail["file"] and {e["event"] for e in detail["events"]} >= {"register", "train", "test"}
    assert _call(server, "current_signals")["passed_hypotheses"] == ["P001"]
    assert _call(server, "paper_status")["kill_switch"]["active"] is False
    assert _call(server, "recent_backtests") == []
    macro_all = _call(server, "macro_indicators")
    assert {m["series_id"] for m in macro_all["latest"]} == {"BAMLH0A0HYM2", "VIXCLS"}
    vix = _call(server, "macro_indicators", {"series_id": "VIXCLS", "limit": 5})
    assert vix["observations"][-1]["value"] == 16.0
    assert _call(server, "watch_snapshot")["stocks"][0]["symbol"] == "100.HK"
    assert _call(server, "watch_review")["total_events"] == 0

    # 出错时给出说明，而不是崩溃（在协议层变成 is_error 结果，见 stdio 测试）
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="库里没有 NOPE.US"):
        asyncio.run(server.call_tool("get_bars", {"symbol": "NOPE.US"}))
    with pytest.raises(ToolError, match="还没有日报"):
        asyncio.run(server.call_tool("daily_report", {}))

    assert _digest(db) == before  # 行情库一个字节都没变
    assert not (project / "results").exists()  # 没有写任何结果文件


def test_run_backtest_in_subprocess_records_nothing(project):
    from prism_trader.mcp_server import build_server

    out = _call(build_server(project), "run_backtest",
                {"pool": "idx", "start": "2024-01-01", "fast": 5, "slow": 20, "adjust": "ratio"})
    assert out["note"].startswith("探索性回测")
    assert {m["market"] for m in out["markets"]} == {"US", "HK"}
    assert out["suspicious_data"] and out["suspicious_data"][0].startswith("SPY.US")
    assert not (project / "results").exists()

    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="fast < slow"):
        asyncio.run(build_server(project).call_tool("run_backtest", {"fast": 60, "slow": 20}))


def test_stdio_session_end_to_end(project):
    """像 MCP 客户端一样启动子进程、握手、调用工具：标准输出只能有协议消息。"""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["-c", "from prism_trader.mcp_server import main; main()"], cwd=project,
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            res = await session.call_tool("hypotheses", {})
            bt = await session.call_tool("run_backtest", {"pool": "idx", "start": "2024-06-01", "fast": 5, "slow": 20})
            err = await session.call_tool("get_bars", {"symbol": "NOPE.US"})
            return tools, res, bt, err

    tools, res, bt, err = asyncio.run(run())
    assert err.is_error and "库里没有 NOPE.US" in err.content[0].text
    assert len(tools.tools) == 20
    assert any(t.name == "event_insights" and t.annotations.read_only_hint for t in tools.tools)
    assert not res.is_error and "P001" in res.content[0].text
    assert not bt.is_error and "探索性回测" in bt.content[0].text


def test_event_insights_read_only(project):
    from prism_trader.mcp_server import build_server
    from prism_trader.watch.events import archive_batches

    db = project / "data" / "observations.sqlite"
    archive_batches(db, [], {})
    before = _digest(db)
    server = build_server(project)
    prompt = asyncio.run(server.get_prompt("explain_events", {"symbol": "700.HK"}))
    assert "event_insights" in prompt.messages[0].content.text
    assert _call(server, "event_insights", {"symbol": "700.HK"})["events"] == []
    study = _call(server, "event_study", {"symbol": "700.HK"})
    assert study["status"] == "insufficient" and study["groups"] == {}
    review = asyncio.run(server.get_prompt("review_event_study", {"symbol": "700.HK"}))
    assert "event_study" in review.messages[0].content.text and "event_insights" in review.messages[0].content.text
    assert _digest(db) == before
