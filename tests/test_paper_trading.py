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


def test_public_engine_exports():
    from prism_trader import paper
    from prism_trader.paper import engine

    for name in ("ExecutionPlan", "execute_plan", "load_paper_status", "plan_orders"):
        assert getattr(paper, name) is getattr(engine, name)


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


def _add_bar(store: BarStore, symbol: str, d: date, px: float) -> None:
    store.ingest({symbol: pd.DataFrame({
        "trade_date": [d], "open": [px], "high": [px * 1.01], "low": [px * 0.99], "close": [px],
        "volume": [1_000_000.0], "turnover": [1_000_000.0 * px],
    })}, source="demo", adjust="forward")


def _add_next_day(store: BarStore, d: date, skip: tuple[str, ...] = ()) -> dict[str, float]:
    """给每只股票追加一根延续上涨的日线，返回各自的开盘价。"""
    opens = {}
    for sym in ("SPY.US", "QQQ.US", "2800.HK"):
        if sym in skip:
            continue
        last = store.load([sym])[sym]["close"].iloc[-1]
        opens[sym] = round(float(last) * 1.002, 3)
        _add_bar(store, sym, d, opens[sym])
    return opens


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
            hy.register(h, ledger, pools)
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

        # 正式执行本地模拟盘：订单先进入待成交队列，现金和持仓都不变
        live = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=now_utc)
        assert live.executed and len(live.receipts) == 3
        submitted = [r for r in audit.entries() if r["event"] == "order_submitted"]
        assert len(submitted) == 3
        for order in submitted:
            assert order["basis"]["rule"] == "ma_cross"
            assert order["basis"]["fast"] > order["basis"]["slow"]
            assert "收盘 " not in order["reason"]
        assert all(r.status == "PENDING_NEXT_OPEN" for r in live.receipts)
        snap = broker.snapshot({})
        assert snap.positions == {} and len(snap.pending_orders) == 3
        assert snap.cash == {"US": 100_000.0, "HK": 800_000.0}

        # 下一交易日行情入库后再运行：按开盘价结算，且不重复下单
        _add_next_day(store, date(2025, 1, 2))
        nxt = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                           pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-03 12:00", tz="UTC"))
        assert len(nxt.fills) == 3 and all(f["status"] == "FILLED" for f in nxt.fills)
        assert nxt.orders == []  # 已经持有，信号不变，不补仓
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

    # 3. 单笔超额与超权重拦截（单独用 60% 权重上限的配置测试权重规则）
    strict = RiskGuard(RiskConfig(max_position_weight=0.60), ks, guard.audit, guard.ledger)
    huge = OrderIntent("P001", "SPY.US", "US", "USD", "BUY", 150, 500.0, 1, "2025-01-03", "test")
    d = strict.check(huge, pool_symbols=["SPY.US"], data_age_days=1, market_equity=100_000, market_cash=100_000)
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
        # 追加一根暴跌日线：上一笔买单按这天开盘价 200 成交，同时 SPY 跌破 20 日均线触发卖出
        _add_bar(store, "SPY.US", date(2025, 1, 2), 200.0)
        _add_next_day(store, date(2025, 1, 2), skip=("SPY.US",))
        plan = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-03 12:00", tz="UTC"))
        spy_buy = next(f for f in plan.fills if f["symbol"] == "SPY.US")
        assert spy_buy["side"] == "BUY" and spy_buy["price"] == 200.0
        spy_sells = [r for r in plan.receipts if r.symbol == "SPY.US" and r.side == "SELL"]
        assert len(spy_sells) == 1
        assert "SPY.US" in broker.snapshot({}).positions  # 卖单要等下一个开盘

        _add_bar(store, "SPY.US", date(2025, 1, 3), 190.0)
        last = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-06 12:00", tz="UTC"))
    sell_fill = next(f for f in last.fills if f["symbol"] == "SPY.US")
    assert sell_fill["side"] == "SELL" and sell_fill["price"] == 190.0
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


def test_fills_at_next_open_not_signal_close(paper_env):
    """防未来函数：信号日收盘价只是参考价，成交价是下一交易日开盘价。"""
    _, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        first = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                             pools_file=pools, execute=True, now_utc=now_utc)
        ref = {r.symbol: r.price for r in first.receipts}
        opens = _add_next_day(store, date(2025, 1, 2))
        nxt = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                           pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-03 12:00", tz="UTC"))
    for f in nxt.fills:
        assert f["price"] == pytest.approx(opens[f["symbol"]])
        assert f["price"] != pytest.approx(ref[f["symbol"]])
        assert f["fill_date"] == "2025-01-02" and f["trade_date"] == "2024-12-31"


def test_dry_run_does_not_settle(paper_env):
    _, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                     pools_file=pools, execute=True, now_utc=now_utc)
        _add_next_day(store, date(2025, 1, 2))
        dry = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                           pools_file=pools, execute=False, now_utc=pd.Timestamp("2025-01-03 12:00", tz="UTC"))
    assert dry.fills == [] and dry.orders == []  # 还有待成交单，不重复下单
    assert len(broker.snapshot({}).pending_orders) == 3


def test_sizing_matches_backtest(paper_env):
    """开仓金额 = 起始资金 × 98% ÷ 该市场股票数，港股按整手向下取整。"""
    _, pools, db, ledger, _, cfg, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        plan = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                            pools_file=pools, execute=False, now_utc=now_utc)
    by_sym = {o.intent.symbol: o.intent for o in plan.orders}
    hk = by_sym["2800.HK"]
    assert hk.quantity == int(800_000 * 0.98 / hk.ref_price // 500) * 500
    spy = by_sym["SPY.US"]
    assert spy.quantity == int(100_000 * 0.98 / 2 // spy.ref_price)
    assert all(o.decision.approved for o in plan.orders)


def test_buy_reduced_when_open_gaps_up(paper_env):
    """开盘跳空高开导致现金不够时，按整手减量成交，账户不会透支。"""
    _, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    with BarStore(db) as store:
        execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                     pools_file=pools, execute=True, now_utc=now_utc)
        last = float(store.load(["2800.HK"])["2800.HK"]["close"].iloc[-1])
        _add_bar(store, "2800.HK", date(2025, 1, 2), round(last * 1.10, 3))  # 高开 10%
        nxt = execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                           pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-03 12:00", tz="UTC"))
    hk = next(f for f in nxt.fills if f["symbol"] == "2800.HK")
    assert hk["status"] == "PARTIALLY_FILLED" and hk["quantity"] % 500 == 0
    assert hk["quantity"] < hk["requested_quantity"]
    assert broker.snapshot({}).cash["HK"] >= 0


def test_peak_equity_tracks_rises_between_trades(tmp_path: Path):
    """峰值权益在两次下单之间也要更新，否则回撤熔断会失灵。"""
    broker = LocalPaperBroker(tmp_path / "acct.json", RiskConfig())
    state = {"cash": {"US": 50_000.0, "HK": 800_000.0}, "peak_equity": {"US": 100_000.0, "HK": 800_000.0},
             "positions": {"SPY.US": {"quantity": 100, "avg_cost": 500.0}}, "pending_orders": []}
    (tmp_path / "acct.json").write_text(json.dumps(state), encoding="utf-8")
    broker.snapshot({"SPY.US": 700.0}, persist_peaks=True)  # 涨到 12 万
    snap = broker.snapshot({"SPY.US": 560.0}, persist_peaks=True)  # 跌回 10.6 万
    assert snap.peak_equity["US"] == 120_000.0
    assert snap.drawdown["US"] == pytest.approx(106_000 / 120_000 - 1, abs=1e-4)


def test_longbridge_refuses_live_credentials(monkeypatch, tmp_path: Path):
    """只配了实盘凭证、没配模拟盘凭证时必须拒绝运行，不能回退。"""
    from prism_trader.paper.broker import _resolve_longbridge_paper_creds

    for k in ("LONGBRIDGE_PAPER_APP_KEY", "LONGBRIDGE_PAPER_APP_SECRET", "LONGBRIDGE_PAPER_ACCESS_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LONGBRIDGE_APP_KEY", "live-key")
    monkeypatch.setenv("LONGBRIDGE_APP_SECRET", "live-secret")
    monkeypatch.setenv("LONGBRIDGE_ACCESS_TOKEN", "live-token")
    env = tmp_path / ".env"
    env.write_text("LONGBRIDGE_APP_KEY=live-key\nLONGBRIDGE_ACCESS_TOKEN=live-token\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="LONGBRIDGE_PAPER_APP_KEY"):
        _resolve_longbridge_paper_creds(env)


def test_paper_refuses_when_pool_changed(paper_env):
    tmp_path, pools, db, ledger, _, _, _, _, guard, broker, now_utc = paper_env
    pools.write_text(POOLS.replace('"SPY.US", "QQQ.US", "2800.HK"', '"SPY.US", "2800.HK"'), encoding="utf-8")
    with BarStore(db) as store, pytest.raises(hy.PoolChangedError, match="删除 QQQ.US"):
        execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                     pools_file=pools, execute=True, now_utc=now_utc)
    assert broker.snapshot({}).pending_orders == []


def test_hk_tick_rounding():
    from prism_trader.markets import HK, US, round_to_tick, tick_size

    assert tick_size(22.64, HK) == 0.05 and tick_size(347.6, HK) == 0.2 and tick_size(9.5, HK) == 0.01
    assert round_to_tick(23.3192, HK, up=False) == pytest.approx(23.30)
    assert round_to_tick(21.96, HK, up=True) == pytest.approx(22.0)
    assert round_to_tick(746.493, US, up=False) == pytest.approx(746.49)


def test_longbridge_uses_marketable_limit_with_buffer(monkeypatch, tmp_path: Path):
    captured = {}

    class FakeConfig:
        @staticmethod
        def from_apikey(**kwargs):
            return SimpleNamespace(**kwargs)

    class FakeTradeContext:
        def __init__(self, cfg):
            pass

        def submit_order(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(order_id="LB-1")

    import longbridge.openapi as lb_openapi

    monkeypatch.setattr(lb_openapi, "Config", FakeConfig)
    monkeypatch.setattr(lb_openapi, "TradeContext", FakeTradeContext)
    for k, v in (("LONGBRIDGE_PAPER_APP_KEY", "pk"), ("LONGBRIDGE_PAPER_APP_SECRET", "ps"),
                 ("LONGBRIDGE_PAPER_ACCESS_TOKEN", "pt")):
        monkeypatch.setenv(k, v)
    broker = LongbridgePaperBroker(tmp_path / "peaks.json", env_file=tmp_path / "x.env", limit_buffer=0.03)

    buy = OrderIntent("P001", "700.HK", "HK", "HKD", "BUY", 100, 347.6, 100, "2026-12-09", "t")
    broker.submit_order(buy)
    assert captured["submitted_price"] == Decimal("358.0")  # 347.6×1.03=358.03，按 0.2 价位向下取
    first_id = captured["client_request_id"]
    broker.submit_order(buy)
    assert captured["client_request_id"] == first_id  # 同一意图同一个请求号，券商端可去重

    sell = OrderIntent("P001", "SPY.US", "US", "USD", "SELL", 10, 724.75, 1, "2026-12-09", "t")
    broker.submit_order(sell)
    assert captured["submitted_price"] == Decimal("703.01")  # 724.75×0.97=703.0075，向上取到 0.01

    with pytest.raises(ValueError):
        LongbridgePaperBroker(tmp_path / "peaks.json", env_file=tmp_path / "x.env", limit_buffer=0.5)


def _run(store, ledger, broker, guard, pools, now):
    return execute_plan("P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
                        pools_file=pools, execute=True, now_utc=pd.Timestamp(now, tz="UTC"))


def test_reconcile_matches_backtest_when_run_every_day(paper_env):
    from prism_trader.ops.reconcile import reconcile

    _, pools, db, ledger, paper_dir, cfg, _, _, guard, broker, _ = paper_env
    with BarStore(db) as store:
        _run(store, ledger, broker, guard, pools, "2025-01-01 12:00")      # 12-31 收盘信号：全部持有
        _add_next_day(store, date(2025, 1, 2))
        _run(store, ledger, broker, guard, pools, "2025-01-03 12:00")      # 按 01-02 开盘结算
        _add_bar(store, "SPY.US", date(2025, 1, 3), 300.0)                 # SPY 暴跌，跌破均线
        _add_next_day(store, date(2025, 1, 3), skip=("SPY.US",))
        _run(store, ledger, broker, guard, pools, "2025-01-04 12:00")      # 生成 SPY 卖单
        _add_bar(store, "SPY.US", date(2025, 1, 6), 290.0)
        _add_next_day(store, date(2025, 1, 6), skip=("SPY.US",))
        _run(store, ledger, broker, guard, pools, "2025-01-07 12:00")      # 按 01-06 开盘卖出
        report = reconcile("P001", store=store, ledger=ledger, paper_dir=paper_dir, config=cfg, pools_file=pools)
    assert report.start_date == "2024-12-31"
    assert [f.status for f in report.fills] == ["一致"] * 4, report.fills
    sell = next(f for f in report.fills if f.side == "SELL")
    assert sell.symbol == "SPY.US" and sell.fill_date == "2025-01-06" and sell.paper_price == 290.0
    for m in report.equity.values():
        assert abs(m["diff_pct"]) < 0.005


def test_reconcile_flags_missed_day(paper_env):
    from prism_trader.ops.reconcile import reconcile

    _, pools, db, ledger, paper_dir, cfg, _, _, guard, broker, _ = paper_env
    with BarStore(db) as store:
        _run(store, ledger, broker, guard, pools, "2025-01-01 12:00")
        _add_next_day(store, date(2025, 1, 2))
        _run(store, ledger, broker, guard, pools, "2025-01-03 12:00")
        _add_bar(store, "SPY.US", date(2025, 1, 3), 300.0)
        _add_next_day(store, date(2025, 1, 3), skip=("SPY.US",))
        # 01-03 收盘后忘了运行，直到 01-06 收盘后才运行
        _add_bar(store, "SPY.US", date(2025, 1, 6), 290.0)
        _add_next_day(store, date(2025, 1, 6), skip=("SPY.US",))
        _run(store, ledger, broker, guard, pools, "2025-01-07 12:00")
        _add_bar(store, "SPY.US", date(2025, 1, 7), 280.0)
        _add_next_day(store, date(2025, 1, 7), skip=("SPY.US",))
        _run(store, ledger, broker, guard, pools, "2025-01-08 12:00")
        report = reconcile("P001", store=store, ledger=ledger, paper_dir=paper_dir, config=cfg, pools_file=pools)
    statuses = {(f.side, f.fill_date): f.status for f in report.fills if f.symbol == "SPY.US"}
    assert statuses[("SELL", "2025-01-06")] == "只在回测"
    assert statuses[("SELL", "2025-01-07")] == "只在模拟盘"


def test_reconcile_without_runs(paper_env):
    from prism_trader.ops.reconcile import reconcile

    _, pools, db, ledger, paper_dir, cfg, *_ = paper_env
    with BarStore(db) as store:
        report = reconcile("P001", store=store, ledger=ledger, paper_dir=paper_dir, config=cfg, pools_file=pools)
    assert report.fills == [] and "还没有正式运行" in report.message


def _fake_fetcher(store_path, new_day: date | None):
    def fetch(symbols, start, end):
        with BarStore(store_path) as s:
            data = s.load(symbols)
        out = {}
        for sym, df in data.items():
            _, mkt = __import__("prism_trader.markets", fromlist=["x"]).split_symbol(sym)
            frame = df.reset_index(drop=True).assign(
                trade_date=[ts.tz_convert(mkt.tz).date() for ts in df.index])
            if new_day is not None:
                px = float(frame["close"].iloc[-1]) * 1.001
                frame.loc[len(frame)] = {"trade_date": new_day, "open": px, "high": px * 1.01, "low": px * 0.99,
                                         "close": px, "volume": 1e6, "turnover": 1e6 * px}
            out[sym] = frame
        return {"forward": out}, {"2800.HK": 500}
    return fetch


def test_daily_runs_full_cycle(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, *_ = paper_env
    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")
    common = dict(db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
                  extra_pools=(), report_dir=tmp_path / "daily")
    r1 = run_daily(**common, fetcher=_fake_fetcher(db, None), today=date(2025, 1, 1),
                   now_utc=pd.Timestamp("2025-01-01 22:30", tz="UTC"))
    assert r1.fetched["rows_written"] == 0 and r1.fetched["rows_unchanged"] > 0  # 没变化的历史不重复写
    assert [p["hypothesis_id"] for p in r1.paper] == ["P001"]  # 只跑通过的假设
    assert r1.paper[0]["submitted"] == 3 and not r1.has_errors

    r2 = run_daily(**common, fetcher=_fake_fetcher(db, date(2025, 1, 2)), today=date(2025, 1, 3),
                   now_utc=pd.Timestamp("2025-01-02 22:30", tz="UTC"))
    assert r2.fetched["rows_written"] == 3
    assert len(r2.paper[0]["fills"]) == 3
    assert r2.reconcile[0]["matched"] == 3 and r2.reconcile[0]["mismatched"] == 0
    assert not r2.has_errors
    assert (tmp_path / "daily" / "2025-01-03.txt").read_text(encoding="utf-8").startswith("prism-trader 日报")


def test_daily_reports_errors_but_keeps_going(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, _, _, ks, *_ = paper_env

    def broken(symbols, start, end):
        raise ConnectionError("长桥连接超时")

    ks.trip("测试熔断", mode="halt", actor="test")
    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")
    r = run_daily(db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
                  extra_pools=(), fetcher=broken, today=date(2025, 1, 10),
                  now_utc=pd.Timestamp("2025-01-09 22:30", tz="UTC"), report_dir=tmp_path / "daily")
    steps = {(a.level, a.step) for a in r.alerts}
    assert ("错误", "拉取数据") in steps
    assert ("错误", "模拟盘") in steps          # 熔断
    assert ("警告", "数据新鲜度") in steps      # 最新数据是 12-31
    assert r.has_errors and r.paper and r.paper[0]["submitted"] == 0


def test_daily_falls_back_to_tencent_when_longbridge_fails(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, *_ = paper_env
    with BarStore(db) as s:  # 长桥已有的不复权历史（这里和前复权相同）
        data = s.load(["SPY.US", "QQQ.US", "2800.HK"], adjust="forward")
        s.ingest({sym: df.reset_index(drop=True).assign(
            trade_date=[ts.tz_convert(__import__("prism_trader.markets", fromlist=["x"]).split_symbol(sym)[1].tz).date()
                        for ts in df.index]) for sym, df in data.items()}, source="longbridge", adjust="none")

    def broken(symbols, start, end):
        raise ConnectionError("长桥连接超时")

    seen = {}
    new_day = _fake_fetcher(db, date(2025, 1, 2))

    def tencent(symbols, start, end):  # 腾讯备用：只有不复权
        seen["start"] = start
        by_adj, _ = new_day(symbols, start, end)
        return {"none": by_adj["forward"]}, {}

    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")
    r = run_daily(db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
                  extra_pools=(), fetcher=broken, fallback_fetcher=tencent,
                  today=date(2025, 1, 3), now_utc=pd.Timestamp("2025-01-02 22:30", tz="UTC"),
                  report_dir=tmp_path / "daily")
    assert seen["start"] == date(2024, 12, 4)  # 备用只拉最近 30 天
    fetch_alerts = [a for a in r.alerts if a.step == "拉取数据"]
    assert {a.level for a in fetch_alerts} == {"警告"}  # 长桥失败 + 改用备用，都不是错误
    # 新的 1 天：不复权 3 只 + 前复权顺延 3 只（ratio 没有历史，不顺延）
    assert r.fetched["source"] == "tencent" and r.fetched["rows_written"] == 6
    assert "腾讯备用源" in r.text()
    assert not r.has_errors and r.paper[0]["submitted"] == 3
    with BarStore(db) as s:
        assert set(s.latest_sources(["SPY.US", "2800.HK"], adjust="forward").values()) == {"tencent"}


def test_daily_xcheck_flags_price_difference(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, *_ = paper_env
    base = _fake_fetcher(db, date(2025, 1, 2))

    def both(symbols, start, end):  # 长桥：不复权和前复权都返回
        by_adj, lots = base(symbols, start, end)
        return {"none": by_adj["forward"], "forward": by_adj["forward"]}, lots

    class Ref:  # 腾讯：和长桥一样，但 SPY 有一天收盘价不同
        name = "tencent"

        def daily_bars(self, symbol, start, end, adjust):
            with BarStore(db) as s:
                df = s.load([symbol], adjust="none", start=start, end=end)[symbol]
            from prism_trader.markets import split_symbol
            tz = split_symbol(symbol)[1].tz
            frame = df.reset_index(drop=True).assign(trade_date=[ts.tz_convert(tz).date() for ts in df.index])
            if symbol == "SPY.US":
                frame.loc[len(frame) - 3, ["close", "high"]] *= 1.03
            return frame

    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")
    r = run_daily(db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
                  extra_pools=(), fetcher=both, xcheck_days=30, reference_factory=Ref,
                  today=date(2025, 1, 3), now_utc=pd.Timestamp("2025-01-02 22:30", tz="UTC"),
                  report_dir=tmp_path / "daily")
    assert r.xcheck == {"days": 30, "ok": 2, "diff": 1, "missing": 0}
    xa = [a for a in r.alerts if a.step == "交叉核对"]
    assert len(xa) == 1 and xa[0].message.startswith("SPY.US：1 天价格不一致")
    assert not r.has_errors
    with BarStore(db) as s:  # 核对数据没有进入主数据
        main = s.load(["SPY.US"], adjust="none")["SPY.US"]
        ref = s.load(["SPY.US"], adjust="none", reference=True)["SPY.US"]
    assert len(ref) < 30 < len(main)  # 日常核对只拉最近 30 天
    assert (main["close"].reindex(ref.index) != ref["close"]).sum() == 1
    with BarStore(db) as s:  # 每日核对的结果记成可疑数据标记
        flags = s.flags()
    assert list(flags["symbol"]) == ["SPY.US"] and list(flags["kind"]) == ["价格不一致"]


def test_global_tsmom_paper_rebalance_and_multi_hypothesis_isolation(tmp_path: Path):
    from prism_trader.ops.daily import run_daily

    pools = tmp_path / "pools.toml"
    pools.write_text(
        '[pools.idx]\nsymbols = ["SPY.US", "2800.HK"]\n[pools.idx.lot_sizes]\n"2800.HK" = 500\n\n'
        '[pools.gma]\nsymbols = ["SPY.US", "DBC.US", "SHV.US"]\n',
        encoding="utf-8",
    )
    db = tmp_path / "m.duckdb"
    start, end = date(2023, 6, 1), date(2024, 12, 31)
    with BarStore(db) as store:
        # SPY 上涨跑赢 SHV，DBC 下跌跑输 SHV -> global_tsmom 应只配 SPY + 防守 SHV
        spy = _rising_bars(start, end, 400.0, 0.35)
        hk = _rising_bars(start, end, 16.0, 0.02)
        dbc = _rising_bars(start, end, 30.0, -0.02)
        shv = _rising_bars(start, end, 110.0, 0.01)
        # 给 SPY/DBC 加一点可控日波动，使 60 日波动率有限且稳定
        spy["close"] = spy["close"] * [1.004 if i % 2 == 0 else 0.996 for i in range(len(spy))]
        spy["open"] = spy["close"]
        spy["high"] = spy["close"] * 1.01
        spy["low"] = spy["close"] * 0.99
        store.save_lot_sizes({"2800.HK": 500})
        store.ingest({"SPY.US": spy, "2800.HK": hk, "DBC.US": dbc, "SHV.US": shv}, source="demo", adjust="ratio")
        store.ingest({"SPY.US": spy, "2800.HK": hk, "DBC.US": dbc, "SHV.US": shv}, source="demo", adjust="forward")

    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "P001.toml").write_text(HYPO_PASS, encoding="utf-8")
    (hdir / "G001.toml").write_text(
        'id = "G001"\ntitle = "全球动量测试"\nstatement = "测试"\nstrategy = "global_tsmom"\npool = "gma"\nadjust = "ratio"\n'
        '[param_grid]\ndefensive_symbol = ["SHV.US"]\nlookback_days = [60]\nvol_window = [30]\ntarget_vol = [0.14]\nmax_asset_weight = [0.25]\nrebalance_band = [0.03]\n'
        '[split]\ntrain = ["2024-01-01", "2024-06-30"]\ntest = ["2024-07-01", "2024-12-31"]\n[criteria]\nmin_trades = 0\n',
        encoding="utf-8",
    )
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        for hid in ("P001", "G001"):
            h = hy.find_hypothesis(hid, hdir)
            hy.register(h, ledger, pools)
            hy.train(h, store, ledger, pools_file=pools)
            assert hy.test(h, store, ledger, pools_file=pools)["passed"]

    paper_dir = tmp_path / "paper"
    risk = tmp_path / "risk.toml"
    risk.write_text("[max_order_notional]\nUS = 100000\nHK = 800000\n[max_daily_notional]\nUS = 200000\nHK = 1600000\n", encoding="utf-8")

    # 1. 多假设每日运行：P001 和 G001 自动隔离到各自账本，互不冲突
    r1 = run_daily(
        db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
        extra_pools=(), fetcher=None, today=date(2025, 1, 1),
        now_utc=pd.Timestamp("2025-01-01 22:30", tz="UTC"), report_dir=tmp_path / "daily",
    )
    assert not r1.has_errors
    assert [p["hypothesis_id"] for p in r1.paper] == ["G001", "P001"]
    g_rep = next(p for p in r1.paper if p["hypothesis_id"] == "G001")
    assert g_rep["submitted"] == 2  # SPY.US + SHV.US，DBC.US 为 0% 不买入
    assert (paper_dir / "accounts" / "G001.json").exists()
    assert (paper_dir / "accounts" / "P001.json").exists()

    # 2. 月中普通交易日追加新 K 线结算后不再重复调仓
    with BarStore(db) as store:
        for sym in ("SPY.US", "2800.HK", "DBC.US", "SHV.US"):
            last = float(store.load([sym], adjust="ratio")[sym]["close"].iloc[-1])
            bar = pd.DataFrame({
                "trade_date": [date(2025, 1, 2)], "open": [last], "high": [last * 1.01],
                "low": [last * 0.99], "close": [last], "volume": [1e6], "turnover": [1e6 * last],
            })
            store.ingest({sym: bar}, source="demo", adjust="ratio")
            store.ingest({sym: bar}, source="demo", adjust="forward")
        bar2 = pd.DataFrame({
            "trade_date": [date(2025, 1, 3)], "open": [450.0], "high": [455.0],
            "low": [445.0], "close": [450.0], "volume": [1e6], "turnover": [4.5e8],
        })
        store.ingest({"SPY.US": bar2}, source="demo", adjust="ratio")
        for sym in ("DBC.US", "SHV.US", "2800.HK"):
            last = float(store.load([sym], adjust="ratio")[sym]["close"].iloc[-1])
            b = pd.DataFrame({
                "trade_date": [date(2025, 1, 3)], "open": [last], "high": [last * 1.01],
                "low": [last * 0.99], "close": [last], "volume": [1e6], "turnover": [1e6 * last],
            })
            store.ingest({sym: b}, source="demo", adjust="ratio")
            store.ingest({sym: b}, source="demo", adjust="forward")

    r2 = run_daily(
        db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
        extra_pools=(), fetcher=None, today=date(2025, 1, 4),
        now_utc=pd.Timestamp("2025-01-04 12:00", tz="UTC"), report_dir=tmp_path / "daily",
    )
    assert not r2.has_errors
    g_rep2 = next(p for p in r2.paper if p["hypothesis_id"] == "G001")
    assert len(g_rep2["fills"]) == 2 and g_rep2["submitted"] == 0
    st = load_paper_status(paper_dir=paper_dir, risk_file=risk)
    assert set(st["hypothesis_accounts"]) == {"G001", "P001"}
    assert {p["symbol"] for p in st["hypothesis_accounts"]["G001"]["positions"]} == {"SPY.US", "SHV.US"}


def test_daily_refreshes_fred_macro_incrementally_without_blocking(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, *_ = paper_env
    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")

    # 1. 正常拉取宏观序列写入 DuckDB
    r_ok = run_daily(
        db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
        extra_pools=(), fetcher=_fake_fetcher(db, None),
        macro_fetcher=lambda sids, s, e: {"VIXCLS": [(date(2024, 12, 31), 17.5)]},
        today=date(2025, 1, 1), now_utc=pd.Timestamp("2025-01-01 22:30", tz="UTC"),
        report_dir=tmp_path / "daily",
    )
    assert r_ok.macro == {"series": 1, "rows_written": 1, "rows_skipped": 0}
    assert "宏观：FRED 1 条序列" in r_ok.text()
    assert not r_ok.has_errors

    # 2. FRED 临时失败时仅记“提示”且不影响主流程成功退出
    def broken_macro(_sids, _s, _e):
        raise RuntimeError("FRED timeout")

    r_err = run_daily(
        db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
        extra_pools=(), fetcher=_fake_fetcher(db, None),
        macro_fetcher=broken_macro,
        today=date(2025, 1, 1), now_utc=pd.Timestamp("2025-01-01 22:30", tz="UTC"),
        report_dir=tmp_path / "daily",
    )
    assert not r_err.has_errors
    assert any(a.level == "提示" and a.step == "宏观数据" for a in r_err.alerts)


def test_reconcile_handles_hk_ahead_of_us_timezone_gap(paper_env):
    from prism_trader.ops.reconcile import reconcile

    _, pools, db, ledger, paper_dir, cfg, _, _, guard, broker, _ = paper_env
    with BarStore(db) as store:
        # 模拟港股已出 2025-01-02 收盘而美股仍停在 2024-12-31 的跨时区窗口
        _add_bar(store, "2800.HK", date(2025, 1, 2), 23.0)
        execute_plan(
            "P001", store=store, ledger=ledger, broker=broker, risk_guard=guard,
            pools_file=pools, execute=True, now_utc=pd.Timestamp("2025-01-02 08:30", tz="UTC"),
        )
        rep = reconcile("P001", store=store, ledger=ledger, paper_dir=paper_dir, config=cfg, pools_file=pools)
    assert rep.start_date == "2024-12-31"
    assert not rep.message
    assert set(rep.equity) == {"US", "HK"}


def test_daily_evaluates_watch_journal_and_includes_in_report(paper_env, tmp_path):
    from prism_trader.ops.daily import run_daily

    _, pools, db, ledger, paper_dir, *_ = paper_env
    risk = tmp_path / "risk.toml"
    risk.write_text("", encoding="utf-8")
    journal = tmp_path / "watch_events.jsonl"
    journal.write_text(
        json.dumps(
            {
                "event_id": "ev-001",
                "symbol": "SPY.US",
                "kind": "BUY_ZONE",
                "trade_date": "2024-12-10",
                "price_at_event": 100.0,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    rep = run_daily(
        db_path=db, ledger_path=ledger.path, paper_dir=paper_dir, risk_file=risk, pools_file=pools,
        extra_pools=(), fetcher=None, macro_fetcher=None,
        watch_journal=journal,
        today=date(2025, 1, 1), now_utc=pd.Timestamp("2025-01-01 22:30", tz="UTC"),
        report_dir=tmp_path / "daily",
    )
    assert not rep.has_errors
    assert rep.watch_review["total_events"] == 1
    assert rep.watch_review["evaluated_events"] == 1
    assert "短线复盘：事件账本总计 1 条，已结算 1 条" in rep.text()


def test_longbridge_paper_broker_isolation_and_capital_cap(paper_env):
    from prism_trader.paper.broker import AccountSnapshot

    _, pools, db, ledger, paper_dir, cfg, audit, ks, _, local_broker, now = paper_env
    capped_cfg = RiskConfig(
        max_order_notional={"US": 100_000.0, "HK": 800_000.0},
        max_daily_notional={"US": 200_000.0, "HK": 1_600_000.0},
        longbridge_capital_cap={"US": 100_000.0, "HK": 800_000.0},
    )
    guard = RiskGuard(capped_cfg, ks, audit, ledger)

    class _HugeLongbridgeStub:
        mode_label = "longbridge-paper"

        def snapshot(self, latest_prices, *, persist_peaks=False):
            return AccountSnapshot(
                broker=self.mode_label,
                cash={"US": 5_000_000.0, "HK": 14_000_000.0},
                equity={"US": 5_000_000.0, "HK": 14_000_000.0},
                peak_equity={"US": 5_000_000.0, "HK": 14_000_000.0},
                drawdown={"US": 0.0, "HK": 0.0},
                positions={},
            )

        def submit_order(self, intent):
            raise AssertionError("dry-run should not submit")

        def settle(self, next_open):
            return []

    # 先在 local 模拟盘提交当日订单，再验证同一天切到 longbridge-paper 不会触发跨通道幂等拦截且受资金上限约束
    with BarStore(db) as store:
        local_plan = execute_plan(
            "P001", store=store, ledger=ledger, broker=local_broker, risk_guard=guard,
            pools_file=pools, execute=True, now_utc=now,
        )
        assert len(local_plan.receipts) >= 1
        lb_plan = plan_orders(
            "P001", store=store, ledger=ledger, broker=_HugeLongbridgeStub(), risk_guard=guard,
            pools_file=pools, now_utc=now,
        )
    assert lb_plan.orders
    assert all(o.decision.approved for o in lb_plan.orders), [o.decision.failed_reasons for o in lb_plan.orders]
    for o in lb_plan.orders:
        cap = capped_cfg.longbridge_capital_cap[o.intent.market]
        assert o.intent.notional <= cap


def test_optional_buy_budget_rejects_without_resizing(paper_env):
    from dataclasses import replace
    from prism_trader.paper.risk import BudgetPolicy

    _, pools, db, ledger, _, cfg, audit, ks, _, broker, now = paper_env
    guard = RiskGuard(replace(cfg, budget=BudgetPolicy(enabled=True)), ks, audit, ledger)
    with BarStore(db) as store:
        plan = execute_plan("P001", store=store, ledger=ledger, broker=broker,
                            risk_guard=guard, pools_file=pools, now_utc=now, execute=True)
    assert len(plan.orders) == 3 and not plan.receipts
    for item in plan.orders:
        check = item.decision.checks[-1]
        assert check["name"] == "risk_budget" and not check["passed"]
        assert 0 < check["estimate"]["max_buy"] < item.intent.quantity
    assert len([r for r in audit.entries() if r["event"] == "risk_budget"]) == 3
    assert not broker.snapshot({}).pending_orders


def test_budget_counts_other_orders_and_allows_exit(paper_env):
    from dataclasses import replace
    from prism_trader.paper.risk import BudgetPolicy

    _, pools, db, ledger, _, cfg, audit, ks, _, broker, now = paper_env
    policy = BudgetPolicy(enabled=True, risk_fraction=.2, cluster_weight=.75)
    guard = RiskGuard(replace(cfg, budget=policy), ks, audit, ledger)
    with BarStore(db) as store:
        plan = plan_orders("P001", store=store, ledger=ledger, broker=broker,
                           risk_guard=guard, pools_file=pools, now_utc=now)
        first, second = [order for order in plan.orders if order.intent.market == "US"]
        assert first.decision.approved and not second.decision.approved
        result = second.decision.checks[-1]["estimate"]
        assert result["binding"] == "correlated"
        assert result["correlated_value"] == pytest.approx(first.intent.notional)
        sym = first.intent.symbol
        broker._save(dict(cash={"US": 99000, "HK": 800000}, positions={sym: {"quantity": 1, "avg_cost": 500}}))
        _add_bar(store, sym, date(2025, 1, 2), 440)
        plan = plan_orders("P001", store=store, ledger=ledger, broker=broker,
                           risk_guard=guard, pools_file=pools, now_utc=pd.Timestamp("2025-01-03T12:00Z"))
        sell = next(item for item in plan.orders if item.intent.side == "SELL")
        assert sell.decision.approved
        assert not any(c["name"] == "risk_budget" for c in sell.decision.checks)


@pytest.mark.parametrize("mode", ["halt", "close_only"])
def test_halt_prevents_pending_simulated_buys_at_settlement(paper_env, mode):
    _, pools, db, ledger, _, _, audit, switch, guard, broker, _ = paper_env
    with BarStore(db) as store:
        first = _run(store, ledger, broker, guard, pools, "2025-01-02 12:00")
        assert len(first.receipts) == 3
        switch.trip("test", mode=mode)
        _add_next_day(store, date(2025, 1, 2))
        second = _run(store, ledger, broker, guard, pools, "2025-01-03 12:00")
        assert len(second.fills) == 3
        assert all(f["status"] == "CANCELLED" and f["quantity"] == 0 for f in second.fills)
        assert not broker.snapshot({}).positions and not broker.snapshot({}).pending_orders
        assert not any(r["event"] == "order_filled" for r in audit.entries())


def test_paper_marks_only_known_closes(paper_env):
    from prism_trader.paper.engine import closing_equity

    _, pools, db, ledger, _, _, audit, _, guard, broker, _ = paper_env
    with BarStore(db) as store:
        _run(store, ledger, broker, guard, pools, "2025-01-02 12:00")
        _add_next_day(store, date(2025, 1, 2))
        plan = _run(store, ledger, broker, guard, pools, "2025-01-03 12:00")
    records = [e for e in audit.entries() if e["event"] == "paper_close"]
    assert len(records) == 2
    assert records[-1]["markets"]["HK"]["equity"] == plan.account.equity["HK"]
    assert not closing_equity(plan, pd.Timestamp("2025-03-10", tz="UTC"), 4)
    plan.signals = [s for s in plan.signals if s["symbol"] != "SPY.US"]
    assert "US" not in closing_equity(plan, pd.Timestamp("2025-01-03", tz="UTC"), 4)
