"""短线盯盘配置、多源新闻解析去重、触价冷却、微信推送与看板 /api/watch 单元测试（全离线）。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from prism_trader.dashboard.server import DashboardState, make_handler
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.watch.config import load_watch_config
from prism_trader.watch.monitor import (
    compute_intraday_technicals,
    evaluate_plan_alerts,
    format_brief_markdown,
    plan_manual_order,
    run_doctor,
    scan_once,
)
from prism_trader.watch.news import (
    NewsItem,
    classify_news,
    parse_eastmoney_724,
    parse_eastmoney_search,
    parse_google_news_rss,
    parse_wscn_724,
)
from prism_trader.watch.notify import format_alerts_markdown, send_wechat

SH = ZoneInfo("Asia/Shanghai")

WATCH_TOML = """
[monitor]
bar_period = "Min_15"
bar_count = 30
alert_cooldown_minutes = 30
news_lookback_hours = 72
max_news_per_symbol = 10
push_news_sentiment = ["利好", "利空"]

[[stocks]]
symbol = "100.HK"
name = "MINIMAX-W"
lot_size = 20
search_keywords = ["MINIMAX 港股"]
match_keywords = ["MINIMAX", "00100"]
buy_zone = [190.0, 200.0]
breakout = 220.0
take_profit = 240.0
stop_loss = 175.0
intraday_move_pct = 5.0
max_notional = 20000
thesis = "测试计划"
"""


def test_load_watch_config(tmp_path: Path):
    p = tmp_path / "watch.toml"
    p.write_text(WATCH_TOML, encoding="utf-8")
    cfg = load_watch_config(p)
    assert cfg.symbols == ["100.HK"]
    st = cfg.by_symbol("100.hk")
    assert st.lot_size == 20 and st.buy_zone == (190.0, 200.0) and st.stop_loss == 175.0


def test_news_parsers_relevance_and_classification(tmp_path: Path):
    p = tmp_path / "watch.toml"
    p.write_text(WATCH_TOML, encoding="utf-8")
    cfg = load_watch_config(p)
    plan = cfg.stocks[0]

    # 1. Google News RSS：标题命中 MINIMAX 才保留，并剥离尾部媒体名
    rss = """<?xml version="1.0" encoding="UTF-8"?><rss><channel>
      <item>
        <title>MINIMAX-W盘中拉升涨超15%，发布新模型 - 东方财富网</title>
        <link>https://example.com/1</link>
        <pubDate>Fri, 11 Dec 2026 04:00:00 GMT</pubDate>
        <source>东方财富网</source>
      </item>
      <item>
        <title>完全无关的宏观新闻 - 新浪网</title>
        <link>https://example.com/2</link>
        <pubDate>Fri, 11 Dec 2026 04:00:00 GMT</pubDate>
        <source>新浪网</source>
      </item>
    </channel></rss>"""
    g_items = parse_google_news_rss(rss, plan)
    assert len(g_items) == 1
    assert g_items[0].title == "MINIMAX-W盘中拉升涨超15%，发布新模型"
    assert g_items[0].source == "东方财富网"
    assert g_items[0].sentiment == "利好"
    assert "产品/合作" in g_items[0].tags

    # 2. 东方财富 7x24 与华尔街见闻 7x24
    em724 = json.dumps({"data": {"fastNewsList": [
        {"title": "MINIMAX-W大跌超8%遭大行下调评级", "digest": "", "showTime": "2026-12-11 13:10:00", "code": "abc"},
        {"title": "无关电报", "digest": "无", "showTime": "2026-12-11 13:11:00", "code": "def"},
    ]}})
    e_items = parse_eastmoney_724(em724, cfg.stocks)
    assert len(e_items) == 1 and e_items[0].sentiment == "利空" and e_items[0].category == "7x24快讯"

    wscn = json.dumps({"data": {"items": [
        {"content_text": "港股00100 MINIMAX签约头部云厂商", "display_time": 1796966000, "uri": "https://wscn.test/1"},
    ]}})
    w_items = parse_wscn_724(wscn, cfg.stocks)
    assert len(w_items) == 1 and w_items[0].sentiment == "利好"

    # 3. 东方财富搜索：过滤标题不含关键词的弱相关噪音
    em_search = "j(" + json.dumps({"result": {"cmsArticleWebOld": [
        {"title": "<em>MINIMAX</em>发布新产品", "date": "2026-12-11 12:00:00", "url": "https://em/1", "mediaName": "证券时报", "content": ""},
        {"title": "某无关公司欠薪纠纷", "date": "2026-12-11 12:00:00", "url": "https://em/2", "mediaName": "某网", "content": "提了一句"},
    ]}}) + ")"
    s_items = parse_eastmoney_search(em_search, plan)
    assert len(s_items) == 1 and s_items[0].title == "MINIMAX发布新产品"

    sent, tags = classify_news("零跑汽车折价配售引发大跌", is_filing=True)
    assert sent == "利空" and "官方公告" in tags and "融资/减持" in tags


def test_technicals_alerts_cooldown_and_wechat_channels(tmp_path: Path, monkeypatch):
    p = tmp_path / "watch.toml"
    p.write_text(WATCH_TOML, encoding="utf-8")
    state = tmp_path / "watch_state.json"

    closes = [180.0 + i * 1.2 for i in range(25)]
    vols = [1000.0] * 23 + [3500.0, 4000.0]
    tech = compute_intraday_technicals(closes, vols)
    assert tech["trend"] == "短线多头" and tech["rsi14"] > 70 and tech["volume_spike"] is True

    cfg = load_watch_config(p)
    status, alerts = evaluate_plan_alerts(cfg.stocks[0], {"last_price": 170.0, "chg_pct": -6.5}, tech, "2026-12-11 10:00:00")
    assert status == "触发止损"
    assert {a.kind for a in alerts} >= {"STOP_LOSS", "INTRADAY_MOVE", "VOLUME_SPIKE"}

    # 模拟两次连续扫描：第一次触发推送，10 分钟内第二次在冷却期内不重复推，35 分钟后恢复推送
    sent_payloads: list[tuple[str, str]] = []
    t0 = datetime(2026, 12, 11, 10, 0, tzinfo=SH)

    def live_fn(_cfg):
        return (
            {"100.HK": {"last_price": 195.0, "prev_close": 190.0, "chg_pct": 2.63}},
            {"100.HK": {"trend": "短线多头", "ema5": 195.0, "ema20": 192.0, "rsi14": 55.0, "vol_ratio": 1.2, "volume_spike": False, "sparkline": [190, 195]}},
            {"100.HK": 12_000_000.0},
        )

    def news_fn(_cfg):
        return {"100.HK": [NewsItem(
            id="n1", symbol="100.HK", source="港交所公告", title="自愿公告：新模型发布",
            url="https://hkex/1.pdf", published_at="2026-12-11 09:30",
            published_ts=(t0 - timedelta(minutes=30)).timestamp(),
            category="官方公告", sentiment="利好", tags=["官方公告"],
        )]}

    def fake_notify(title: str, md: str):
        from prism_trader.watch.notify import NotifyResult

        sent_payloads.append((title, md))
        return [NotifyResult("wecom", True, "ok")]

    s1 = scan_once(config_path=p, state_path=state, journal_path=tmp_path / "j.jsonl", notify=True, live_fetcher=live_fn, news_fetcher=news_fn, notifier=fake_notify, now=t0)
    assert len(s1["new_alerts"]) == 2  # BUY_ZONE + NEW_FILING
    assert len(sent_payloads) == 1

    # 10 分钟后再扫：同一新闻已读，BUY_ZONE 在 30 分钟冷却期内 -> 不再推送
    s2 = scan_once(config_path=p, state_path=state, journal_path=tmp_path / "j.jsonl", notify=True, live_fetcher=live_fn, news_fetcher=news_fn, notifier=fake_notify, now=t0 + timedelta(minutes=10))
    assert s2["new_alerts"] == []
    assert len(sent_payloads) == 1

    # 35 分钟后再扫：BUY_ZONE 冷却到期重新推，但旧公告不重复推
    s3 = scan_once(config_path=p, state_path=state, journal_path=tmp_path / "j.jsonl", notify=True, live_fetcher=live_fn, news_fetcher=news_fn, notifier=fake_notify, now=t0 + timedelta(minutes=35))
    assert [a["kind"] for a in s3["new_alerts"]] == ["BUY_ZONE"]
    assert len(sent_payloads) == 2

    # 测试三种微信推送协议格式
    monkeypatch.setenv("PRISM_WECOM_WEBHOOK", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k1")
    monkeypatch.setenv("PRISM_SERVERCHAN_KEY", "SCT12345")
    monkeypatch.setenv("PRISM_PUSHPLUS_TOKEN", "pp_tok")
    posted_urls = []

    def fake_post(url: str, data: bytes, headers: dict[str, str]) -> str:
        posted_urls.append(url)
        if "qyapi" in url:
            return json.dumps({"errcode": 0, "errmsg": "ok"})
        if "sctapi" in url:
            return json.dumps({"code": 0, "message": "ok"})
        return json.dumps({"code": 200, "msg": "ok"})

    title, md = format_alerts_markdown(s1["new_alerts"], s1["stocks"], "2026-12-11 10:00:00")
    res = send_wechat(title, md, post=fake_post)
    assert len(res) == 3 and all(r.ok for r in res)
    assert any("qyapi" in u for u in posted_urls) and any("sctapi" in u for u in posted_urls) and any("pushplus" in u for u in posted_urls)


def test_dashboard_watch_endpoint_and_manual_order_preview(tmp_path: Path):
    from datetime import date

    watch_cfg = tmp_path / "watch.toml"
    watch_cfg.write_text(WATCH_TOML, encoding="utf-8")
    watch_state = tmp_path / "watch_state.json"

    scan_once(
        config_path=watch_cfg,
        state_path=watch_state,
        journal_path=tmp_path / "j_dash.jsonl",
        live_fetcher=lambda _c: (
            {"100.HK": {"last_price": 200.0, "prev_close": 195.0, "chg_pct": 2.56}},
            {"100.HK": {"trend": "短线多头", "rsi14": 60.0, "vol_ratio": 1.1, "volume_spike": False, "sparkline": [195, 200]}},
            {"100.HK": 5_000_000.0},
        ),
        news_fetcher=lambda _c: {"100.HK": []},
        now=datetime(2026, 12, 11, 10, 0, tzinfo=SH),
    )

    # 1. 验证看板只读 /api/watch 返回正常
    pools = tmp_path / "pools.toml"
    pools.write_text('[pools.t]\nsymbols = ["SPY.US"]\n', encoding="utf-8")
    db = tmp_path / "m.duckdb"
    with BarStore(db) as store:
        store.ingest({"SPY.US": demo_daily_bars("SPY.US", date(2024, 1, 1), date(2024, 3, 1))}, source="demo", adjust="forward")
    state = DashboardState(db, pools, "t", watch_config=watch_cfg, watch_state=watch_state, watch_journal=tmp_path / "j_dash.jsonl")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        got = json.load(urllib.request.urlopen(f"{base}/api/watch"))
        assert got["stocks"][0]["symbol"] == "100.HK" and got["stocks"][0]["last_price"] == 200.0
        rev = json.load(urllib.request.urlopen(f"{base}/api/watch/review"))
        assert rev["total_events"] == 1 and "BUY_ZONE" in rev["by_kind"]
    finally:
        server.shutdown()

    # 2. 验证人工确认短线预演与整手计算（20000 / (200 * 20) = 5 手 = 100 股）
    preview = plan_manual_order(
        "100.HK", "BUY", config_path=watch_cfg, state_path=watch_state,
        paper_dir=tmp_path / "paper", execute=False,
    )
    assert preview["approved"] is True and preview["executed"] is False and preview["quantity"] == 100
    exec_res = plan_manual_order(
        "100.HK", "BUY", config_path=watch_cfg, state_path=watch_state,
        paper_dir=tmp_path / "paper", execute=True,
    )
    assert exec_res["executed"] is True and exec_res["receipt"]["quantity"] == 100


def test_pure_stdlib_technicals_parity_with_pandas():
    import numpy as np
    import pandas as pd

    closes = [190.0, 191.5, 189.8, 192.0, 194.2, 193.0, 195.5, 198.0, 197.2, 199.1,
              201.0, 200.5, 203.0, 205.2, 204.0, 206.8, 209.5, 208.1, 210.0, 212.4, 211.0]
    volumes = [1200.0, 1100.0, 1300.0, 1250.0, 1400.0, 1350.0, 1500.0, 1600.0, 1450.0, 1550.0,
               1700.0, 1650.0, 1800.0, 1750.0, 1900.0, 1850.0, 2000.0, 1950.0, 2100.0, 4800.0, 2200.0]
    got = compute_intraday_technicals(closes, volumes)

    s = pd.Series(closes, dtype=float)
    exp_ema5 = round(float(s.ewm(span=5, adjust=False).mean().iloc[-1]), 3)
    exp_ema20 = round(float(s.ewm(span=20, adjust=False).mean().iloc[-1]), 3)
    delta = s.diff().dropna()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    exp_rsi = round(float(100.0 - 100.0 / (1.0 + gain / loss)), 1)
    exp_vr = round(float(max(volumes[-1], volumes[-2]) / np.mean(volumes[len(volumes) - 12:-2])), 2)

    assert got["ema5"] == exp_ema5
    assert got["ema20"] == exp_ema20
    assert got["rsi14"] == exp_rsi
    assert got["vol_ratio"] == exp_vr
    assert got["volume_spike"] is True


def test_muse_cli_news_only_doctor_brief_and_zero_heavy_deps(tmp_path: Path, monkeypatch):
    import os
    import subprocess
    import sys

    watch_cfg = tmp_path / "watch.toml"
    watch_cfg.write_text(WATCH_TOML, encoding="utf-8")
    watch_state = tmp_path / "watch_state.json"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LONGBRIDGE_APP_KEY=secret_key_never_print\n"
        "LONGBRIDGE_APP_SECRET=secret_val_never_print\n"
        "LONGBRIDGE_ACCESS_TOKEN=secret_tok_never_print\n",
        encoding="utf-8",
    )

    journal_file = tmp_path / "watch_events.jsonl"
    # 1. skip_quotes（纯新闻模式）不依赖长桥行情凭证，且能生成简报并写入事件账本
    t0 = datetime(2026, 12, 11, 10, 0, tzinfo=SH)
    snap = scan_once(
        config_path=watch_cfg,
        state_path=watch_state,
        journal_path=journal_file,
        env_file=env_file,
        skip_quotes=True,
        news_fetcher=lambda _c: {"100.HK": [NewsItem(
            id="n99", symbol="100.HK", source="东方财富7x24", title="MINIMAX发布新版本",
            url="https://example.com/n99", published_at="2026-12-11 09:50",
            published_ts=(t0 - timedelta(minutes=10)).timestamp(),
            category="7x24快讯", sentiment="利好", tags=["产品/合作"],
        )]},
        now=t0,
    )
    assert snap["stocks"][0]["zone_status"] == "无行情"
    assert len(snap["new_alerts"]) == 1
    assert snap["journal_recorded"] == 1
    brief = format_brief_markdown(snap)
    assert "MINIMAX发布新版本" in brief and "https://example.com/n99" in brief

    # 2. doctor 绝不泄露密钥明文
    for k in ("LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    doc = run_doctor(config_path=watch_cfg, env_file=env_file, check_network=False)
    doc_text = json.dumps(doc, ensure_ascii=False)
    assert doc["python_ok"] is True and doc["config_ok"] is True
    assert doc["longbridge_credentials_configured"] is True
    assert "secret_key_never_print" not in doc_text
    assert "secret_val_never_print" not in doc_text
    assert "secret_tok_never_print" not in doc_text

    # 3. 隔离重型依赖，在子进程中验证 python -m prism_trader.watch 零 pandas/numpy/duckdb/nautilus 运行
    blocker = (
        "import sys\n"
        "BLOCKED = {'pandas', 'numpy', 'duckdb', 'pyarrow', 'nautilus_trader', 'mcp'}\n"
        "class _Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in BLOCKED:\n"
        "            raise ImportError(f'blocked heavy dep: {name}')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "from prism_trader.watch.__main__ import main\n"
        "raise SystemExit(main(sys.argv[1:]))\n"
    )
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": src_dir}

    for sub_args in (
        ["doctor", "--config", str(watch_cfg), "--env-file", str(env_file), "--json"],
        ["plan", "--config", str(watch_cfg), "--json"],
        ["status", "--config", str(watch_cfg), "--state", str(watch_state), "--json"],
        ["brief", "--config", str(watch_cfg), "--state", str(watch_state)],
        ["review", "--journal", str(journal_file), "--db", str(tmp_path / "missing.duckdb"), "--json"],
    ):
        proc = subprocess.run(
            [sys.executable, "-c", blocker, *sub_args],
            capture_output=True, text=True, encoding="utf-8", env=env, check=False,
        )
        assert proc.returncode == 0, f"{sub_args} failed: {proc.stderr}\n{proc.stdout}"
        if "--json" in sub_args:
            parsed = json.loads(proc.stdout)
            assert "error" not in parsed
        else:
            assert "MINIMAX发布新版本" in proc.stdout


def test_watch_journal_dedup_and_forward_return_review(tmp_path: Path):
    from prism_trader.watch.journal import (
        append_watch_events,
        evaluate_journal_events,
        format_review_markdown,
        load_journal_events,
    )

    jpath = tmp_path / "events.jsonl"
    alerts = [
        {"symbol": "100.HK", "kind": "BUY_ZONE", "level": "机会", "message": "回踩低吸", "triggered_at": "2026-12-01 10:00:00", "url": "", "news_id": ""},
        {"symbol": "100.HK", "kind": "NEW_FILING", "level": "公告", "message": "新模型公告", "triggered_at": "2026-12-02 09:30", "url": "https://hkex/1", "news_id": "f1"},
    ]
    stocks = [{"symbol": "100.HK", "name": "MINIMAX-W", "market": "HK", "currency": "HKD", "last_price": 200.0, "chg_pct": 1.5, "zone_status": "进入低吸区", "technicals": {"trend": "短线多头", "rsi14": 55.0, "vol_ratio": 1.4}, "net_inflow": 1e7}]
    news = [{"id": "f1", "source": "港交所公告", "category": "官方公告", "sentiment": "利好", "tags": ["官方公告"]}]

    assert append_watch_events(alerts, stocks, news, "2026-12-01 10:00:00", journal_path=jpath) == 2
    # 重复写入应去重为 0
    assert append_watch_events(alerts, stocks, news, "2026-12-01 10:00:00", journal_path=jpath) == 0
    events = load_journal_events(jpath)
    assert len(events) == 2 and events[1]["sentiment"] == "利好"
    # 跨日事件（12-02 在 12-01 扫描里写入）不应借用 12-01 的现价，应留空并在评估时取 12-02 真实收盘价 210.0
    assert events[0]["price_at_event"] == 200.0 and events[1]["price_at_event"] is None

    prices = {
        "100.HK": [
            ("2026-12-01", 200.0),
            ("2026-12-02", 210.0),  # +5% for ev0; base_px=210.0 for ev1
            ("2026-12-03", 204.0),  # +2% for ev0; -2.86% for ev1
            ("2026-12-04", 220.0),  # +10% (+3d for ev0)
            ("2026-12-05", 216.0),
            ("2026-12-08", 230.0),  # +15% (+5d for ev0)
        ]
    }
    rev = evaluate_journal_events(events, prices)
    assert rev["total_events"] == 2 and rev["evaluated_events"] == 2 and rev["pending_events"] == 0
    assert rev["by_kind"]["BUY_ZONE"]["avg_1d"] == pytest.approx(0.05)
    assert rev["by_kind"]["BUY_ZONE"]["avg_3d"] == pytest.approx(0.10)
    assert rev["by_kind"]["BUY_ZONE"]["avg_5d"] == pytest.approx(0.15)
    assert rev["by_kind"]["BUY_ZONE"]["win_rate_1d"] == 1.0
    assert rev["by_kind"]["NEW_FILING"]["avg_1d"] == pytest.approx((204.0 / 210.0) - 1.0, abs=1e-4)
    md = format_review_markdown(rev)
    assert "BUY_ZONE" in md and "+5.00%" in md and "+15.00%" in md


def test_watch_plan_cli_set_add_and_remove_zero_heavy_deps(tmp_path: Path):
    import os
    import subprocess
    import sys

    watch_cfg = tmp_path / "watch.toml"
    watch_cfg.write_text(WATCH_TOML, encoding="utf-8")

    blocker = (
        "import sys\n"
        "BLOCKED = {'pandas', 'numpy', 'duckdb', 'pyarrow', 'nautilus_trader', 'mcp'}\n"
        "class _Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in BLOCKED:\n"
        "            raise ImportError(f'blocked heavy dep: {name}')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "from prism_trader.watch.__main__ import main\n"
        "raise SystemExit(main(sys.argv[1:]))\n"
    )
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": src_dir}

    def run_cli(*args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-c", blocker, *args],
            capture_output=True, text=True, encoding="utf-8", env=env, check=False,
        )
        assert proc.returncode == 0, f"{args} failed: {proc.stderr}\n{proc.stdout}"
        return json.loads(proc.stdout)

    # 1. 更新已有标的价位、真实持仓与交易逻辑
    r1 = run_cli(
        "plan-set", "--config", str(watch_cfg), "--symbol", "100.hk",
        "--buy-zone", "195,208", "--breakout", "228", "--take-profit", "255", "--stop-loss", "182",
        "--holding-shares", "200", "--avg-cost", "210.5",
        "--thesis", "更新后的计划", "--json",
    )
    assert r1["action"] == "updated" and r1["stock"]["buy_zone"] == [195.0, 208.0]
    assert r1["stock"]["stop_loss"] == 182.0 and r1["stock"]["thesis"] == "更新后的计划"
    assert r1["stock"]["holding_shares"] == 200 and r1["stock"]["avg_cost"] == 210.5

    # 2. 新增一只美股自选标的（带真实持仓）
    r2 = run_cli(
        "plan-set", "--config", str(watch_cfg), "--symbol", "NVDA.US", "--name", "英伟达",
        "--buy-zone", "120,128", "--breakout", "145", "--max-notional", "30000",
        "--holding-shares", "10", "--avg-cost", "130.0", "--json",
    )
    assert r2["action"] == "added" and r2["total_stocks"] == 2
    assert r2["stock"]["market"] == "US" and r2["stock"]["lot_size"] == 1
    assert r2["stock"]["holding_shares"] == 10 and r2["stock"]["avg_cost"] == 130.0

    # 2b. 验证清空持仓
    r2_clr = run_cli("plan-set", "--config", str(watch_cfg), "--symbol", "100.HK", "--clear-holding", "--json")
    assert r2_clr["stock"]["holding_shares"] == 0 and r2_clr["stock"]["avg_cost"] is None

    # 3. 安全移除新增标的，配置保持可读合法
    r3 = run_cli("plan-rm", "--config", str(watch_cfg), "--symbol", "NVDA.US", "--json")
    assert r3["action"] == "removed" and r3["remaining_symbols"] == ["100.HK"]
    reloaded = load_watch_config(watch_cfg)
    assert reloaded.by_symbol("100.HK").take_profit == 255.0
    assert reloaded.by_symbol("100.HK").holding_shares == 0


def test_watch_scan_computes_real_holding_pnl_and_brief(tmp_path: Path):
    watch_cfg = tmp_path / "watch.toml"
    watch_cfg.write_text(
        WATCH_TOML + "\nholding_shares = 600\navg_cost = 200.0\n",
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"

    def fake_live(cfg):
        return (
            {"100.HK": {"last_price": 180.0, "prev_close": 190.0, "chg_pct": -5.26, "quote_time": "2026-12-11 10:00:00"}},
            {"100.HK": {"trend": "短线空头", "rsi14": 35.0, "vol_ratio": 1.2, "volume_spike": False, "bar_period": "Min_15"}},
            {"100.HK": -500000.0},
        )

    snap = scan_once(
        config_path=watch_cfg,
        state_path=state_path,
        journal_path=None,
        live_fetcher=fake_live,
        news_fetcher=lambda cfg: {"100.HK": []},
        now=datetime(2026, 12, 11, 10, 0, tzinfo=timezone(timedelta(hours=8))),
    )
    holding = snap["stocks"][0]["holding"]
    assert holding["shares"] == 600
    assert holding["avg_cost"] == 200.0
    assert holding["cost_basis"] == 120000.0
    assert holding["market_value"] == 108000.0
    assert holding["unrealized_pnl"] == -12000.0
    assert holding["unrealized_pnl_pct"] == pytest.approx(-0.1, abs=1e-4)
    md = format_brief_markdown(snap)
    assert "持仓 600 股" in md and "成本 200.00" in md and "-12,000.00 HKD" in md
