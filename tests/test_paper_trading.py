"""第三阶段测试：模拟盘调仓、硬风控闸门、全局熔断开关与长桥模拟盘硬锁。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from prism_trader.data.store import BarStore
from prism_trader.paper.broker import LocalPaperBroker, LongbridgePaperBroker
from prism_trader.paper.engine import execute_plan, load_paper_status, plan_orders
from prism_trader.paper.risk import AuditLog, KillSwitch, OrderIntent, RiskConfig, RiskGuard
from prism_trader.research import hypothesis as hy

POOLS = """
[pools.idx]
symbols = ["SPY.US", "QQQ.US", "2800.HK"]
[pools.idx.lot_sizes]
"2800.HK" = 500
"""

HYPO_PASS = """
id = "P001"
title = "通过的测试趋势过滤"
statement = "测试"
strategy = "ma_cross"
pool = "idx"
[param_grid]
fast_period = [1]
slow_period = [20]
[split]
train = ["2024-01-01", "2024-06-30"]
test = ["2024-07-01", "2024-12-31"]
[criteria]
min_trades = 0
"""


def _rising_bars(start: date, end: date, base: float, step: float, drop_last: bool = False) -> pd.DataFrame:
    dates = pd.bdate_range(start, end)
    closes = [base + step * i for i in range(len(dates))]
    if drop_last:
        closes[-1] = base * 0.5
    return pd.DataFrame({
        "trade_date": dates.date,
        "open": closes,
        "high": [c * 1.01 for c in closes],
        "low": [c * 0.99 for c in closes],
        "close": closes,
        "volume": [1_000_000.0] * len(dates),
        "turnover": [1_000_000.0 * c for c in closes],
    })


@pytest.fixture
def paper_env(tmp_path: Path):
    pools = tmp_path / "pools.toml"
    pools.write_text(POOLS, encoding="utf-8")
    db = tmp_path / "market.duckdb"
    with BarStore(db) as store:
        bars = {
            "SPY.US": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 400.0, 0.4),
            "QQQ.US": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 350.0, 0.35),
            "2800.HK": _rising_bars(date(2023, 10, 1), date(2024, 12, 31), 16.0, 0.02),
        }
        store.save_lot_sizes({"2800.HK": 500})
        store.ingest(bars, source="demo", adjust="forward")

    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "P001.toml").write_text(HYPO_PASS, encoding="utf-8")
    (hdir / "P002.toml").write_text(
        HYPO_PASS.replace('id = "P001"', 'id = "P002"').replace("min_trades = 0", "min_trades = 99999"),
        encoding="utf-8",
    )
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        for hid in ("P001", "P002"):
            h = hy.find_hypothesis(hid, hdir)
            hy.register(h, ledger)
            hy.train(h, store, ledger, pools_file=pools)
            hy.test(h, store, ledger, pools_file=pools)

    paper_dir = tmp_path / "paper"
    cfg = RiskConfig()
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    guard = RiskGuard(cfg, ks, audit, ledger)
    broker = LocalPaperBroker(paper_dir / "local_account.json", cfg)
    now_utc = pd.Timestamp("2025-01-02 12:00:00", tz="UTC")
    return tmp_path, pools, db, ledger, paper_dir, cfg, audit, ks, guard, broker, now_utc


def test_dry_run_then_execute_and_idempotency(paper_env):
    _, pools, db, ledger, paper_dir, _, audit, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        dry = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                           pools_file=pools, execute=False, now_utc=now_utc)
        assert not dry.executed and dry.receipts == []
        assert len(dry.orders) == 3
        assert all(o.decision.approved for o in dry.orders)
        # 港股必须是 500 股整数倍
        hk_order = next(o.intent for o in dry.orders if o.intent.symbol == "2800.HK")
        assert hk_order.quantity % 500 == 0 and hk_order.quantity > 0
        assert broker.snapshot({}).positions == {}

        # 正式执行本地模拟盘
        live = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=now_utc)
        assert live.executed and len(live.receipts) == 3
        snap = broker.snapshot({})
        assert set(snap.positions) == {"SPY.US", "QQQ.US", "2800.HK"}
        assert snap.cash["US"] < 100_000 and snap.cash["HK"] < 800_000

        # 同一天重复校验同样订单会被幂等规则拦截
        dup = guard.check(
            hk_order,
            pool_symbols=["SPY.US", "QQQ.US", "2800.HK"],
            data_age_days=2,
            market_equity=800_000,
            market_cash=800_000,
        )
        assert not dup.approved
        assert any("idempotency" in r for r in dup.failed_reasons)

    status = load_paper_status(paper_dir=paper_dir)
    assert status["initialized"] is True
    assert len(status["local_account"]["positions"]) == 3
    assert any(e["event"] == "order_submitted" for e in status["recent_audit"])


def test_unpassed_hypothesis_is_blocked(paper_env):
    _, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        plan = execute_plan("P002", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=now_utc)
    assert len(plan.orders) == 3
    assert all(not o.decision.approved for o in plan.orders)
    assert all(any("hypothesis_passed" in r for r in o.decision.failed_reasons) for o in plan.orders)
    assert plan.receipts == []


def test_kill_switch_halt_and_close_only_and_resume(paper_env):
    _, pools, db, ledger, _, _, _, ks, guard, broker, now_utc = paper_env
    # 先买入建立持仓
    with BarStore(db) as store:
        execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                     pools_file=pools, execute=True, now_utc=now_utc)

    # 全面熔断：买和卖都拒绝
    ks.trip("盘中异常波动", mode="halt", actor="test")
    buy_intent = OrderIntent("P001", "SPY.US", "US", "USD", "BUY", 10, 500.0, 1, "2025-01-03", "test", 0, 10)
    sell_intent = OrderIntent("P001", "SPY.US", "US", "USD", "SELL", 10, 500.0, 1, "2025-01-03", "test", 50, 40)
    for intent in (buy_intent, sell_intent):
        d = guard.check(intent, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=50_000)
        assert not d.approved and any("kill_switch" in r for r in d.failed_reasons)

    # close_only 模式：禁止买入，允许卖出平仓
    ks.trip("仅允许减仓", mode="close_only", actor="test")
    d_buy = guard.check(buy_intent, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=50_000)
    d_sell = guard.check(sell_intent, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=50_000)
    assert not d_buy.approved and d_sell.approved

    # 解除后恢复正常
    ks.resume(actor="test", note="复核完毕")
    d_buy2 = guard.check(buy_intent, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=50_000)
    assert d_buy2.approved


def test_risk_limits_and_drawdown_auto_halt(paper_env):
    _, _, _, _, _, _, _, ks, guard, _, _ = paper_env
    # 1. 过期数据拦截
    stale = OrderIntent("P001", "SPY.US", "US", "USD", "BUY", 10, 500.0, 1, "2025-01-03", "test")
    d = guard.check(stale, pool_symbols=["SPY.US"], data_age_days=10, market_equity=100_000, market_cash=50_000)
    assert not d.approved and any("data_freshness" in r for r in d.failed_reasons)

    # 2. 港股非整手拦截
    odd_hk = OrderIntent("P001", "2800.HK", "HK", "HKD", "BUY", 250, 20.0, 500, "2025-01-03", "test")
    d = guard.check(odd_hk, pool_symbols=["2800.HK"], data_age_days=1, market_equity=800_000, market_cash=800_000)
    assert not d.approved and any("lot_size" in r for r in d.failed_reasons)

    # 3. 单笔超额与超权重拦截
    huge = OrderIntent("P001", "SPY.US", "US", "USD", "BUY", 150, 500.0, 1, "2025-01-03", "test")
    d = guard.check(huge, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=100_000)
    assert not d.approved
    assert any("max_order_notional" in r for r in d.failed_reasons)
    assert any("max_position_weight" in r for r in d.failed_reasons)

    # 4. 账户回撤触及 -15% 自动触发全局熔断
    tripped = guard.check_drawdown_halt({"US": -0.16, "HK": -0.02})
    assert tripped is not None and tripped["active"] is True
    assert ks.status()["active"] is True and ks.status()["mode"] == "close_only"


def test_signal_flip_to_cash_executes_sell(paper_env):
    _, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                     pools_file=pools, execute=True, now_utc=now_utc)
        # 追加一根暴跌日线，使 SPY 跌破 20 日均线触发空仓卖出
        crash = pd.DataFrame({
            "trade_date": [date(2025, 1, 2)],
            "open": [200.0], "high": [201.0], "low": [199.0], "close": [200.0],
            "volume": [1_000_000.0], "turnover": [200_000_000.0],
        })
        store.ingest({"SPY.US": crash}, source="demo", adjust="forward")
        next_day = pd.Timestamp("2025-01-03 12:00:00", tz="UTC")
        plan = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=next_day)
    spy_sells = [r for r in plan.receipts if r.symbol == "SPY.US" and r.side == "SELL"]
    assert len(spy_sells) == 1
    assert "SPY.US" not in broker.snapshot({}).positions


def test_longbridge_paper_broker_hardcodes_enable_papertrading(monkeypatch, tmp_path: Path):
    captured = {}

    class FakeConfig:
        @staticmethod
        def from_apikey(**kwargs):
            captured["config_kwargs"] = kwargs
            return SimpleNamespace(**kwargs)

    class FakeTradeContext:
        def __init__(self, cfg):
            captured["ctx_cfg"] = cfg

        def submit_order(self, **kwargs):
            captured["submit_kwargs"] = kwargs
            return SimpleNamespace(order_id="LB-PAPER-001")

    import longbridge.openapi as lb_openapi

    monkeypatch.setattr(lb_openapi, "Config", FakeConfig)
    monkeypatch.setattr(lb_openapi, "TradeContext", FakeTradeContext)
    monkeypatch.setenv("LONGBRIDGE_PAPER_APP_KEY", "pk")
    monkeypatch.setenv("LONGBRIDGE_PAPER_APP_SECRET", "ps")
    monkeypatch.setenv("LONGBRIDGE_PAPER_ACCESS_TOKEN", "pt")

    broker = LongbridgePaperBroker(tmp_path / "peaks.json", env_file=tmp_path / "missing.env")
    assert captured["config_kwargs"]["enable_papertrading"] is True
    assert captured["config_kwargs"]["app_key"] == "pk"

    intent = OrderIntent("P001", "700.HK", "HK", "HKD", "BUY", 100, 347.6, 100, "2026-12-09", "test")
    receipt = broker.submit_order(intent)
    assert receipt.order_id == "LB-PAPER-001"
    assert captured["submit_kwargs"]["submitted_quantity"] == Decimal(100)
    assert "prism-trader:P001:2026-12-09" in captured["submit_kwargs"]["remark"]
