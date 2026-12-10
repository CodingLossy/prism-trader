"""模拟盘信号调仓引擎：从通过检验的假设生成目标仓位，经硬风控闸门后预演或提交。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from prism_trader.backtest.strategies import get_strategy
from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol
from prism_trader.paper.broker import AccountSnapshot, LocalPaperBroker, OrderReceipt, PaperBroker
from prism_trader.paper.risk import (
    DEFAULT_PAPER_DIR,
    DEFAULT_RISK_FILE,
    AuditLog,
    KillSwitch,
    OrderIntent,
    RiskConfig,
    RiskDecision,
    RiskGuard,
    load_risk_config,
)
from prism_trader.pools import DEFAULT_POOLS_FILE, load_pool
from prism_trader.research.hypothesis import LEDGER_FILE, Ledger


@dataclass
class CheckedOrder:
    intent: OrderIntent
    decision: RiskDecision


@dataclass
class ExecutionPlan:
    hypothesis_id: str
    strategy: str
    pool: str
    broker: str
    account: AccountSnapshot
    kill_switch: dict[str, Any]
    auto_halted: bool
    signals: list[dict[str, Any]]
    orders: list[CheckedOrder] = field(default_factory=list)
    receipts: list[OrderReceipt] = field(default_factory=list)
    executed: bool = False


def _ma_cross_state(close: pd.Series, fast: int, slow: int) -> dict[str, Any] | None:
    if len(close) < slow + 1:
        return None
    fast_ma = close.rolling(fast).mean()
    slow_ma = close.rolling(slow).mean()
    above_now = bool(fast_ma.iloc[-1] > slow_ma.iloc[-1])
    above_prev = bool(fast_ma.iloc[-2] > slow_ma.iloc[-2])
    return {
        "hold": above_now,
        "state": "持有" if above_now else "空仓",
        "changed": above_now != above_prev,
        "fast_ma": round(float(fast_ma.iloc[-1]), 4),
        "slow_ma": round(float(slow_ma.iloc[-1]), 4),
    }


def _load_hypothesis_spec(ledger: Ledger, hypothesis_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    entries = [e for e in ledger.entries() if e.get("id") == hypothesis_id]
    regs = [e for e in entries if e.get("event") == "register"]
    if not regs:
        raise ValueError(f"台账中找不到假设 {hypothesis_id}，请先使用 prism-trader hypo register 登记")
    tests = [e for e in entries if e.get("event") == "test"]
    return regs[-1], (tests[-1] if tests else None)


def plan_orders(
    hypothesis_id: str,
    *,
    store: BarStore,
    ledger: Ledger,
    broker: PaperBroker,
    risk_guard: RiskGuard,
    pools_file: Path = DEFAULT_POOLS_FILE,
    now_utc: pd.Timestamp | None = None,
) -> ExecutionPlan:
    """根据假设在最新收盘数据上的信号计算调仓清单并逐笔过风控（不下单）。"""
    reg, last_test = _load_hypothesis_spec(ledger, hypothesis_id)
    if reg["strategy"] != "ma_cross":
        raise ValueError(f"暂不支持将策略 {reg['strategy']} 接入模拟盘调仓")

    spec = get_strategy(reg["strategy"])
    raw_params = last_test["params"] if last_test else None
    params = spec.resolve(raw_params)
    pool = load_pool(reg["pool"], pools_file)
    bars = store.load(pool.symbols, adjust="forward")
    db_lots = store.lot_sizes(pool.symbols)
    now = now_utc or pd.Timestamp.now(tz="UTC")

    latest_prices: dict[str, float] = {}
    latest_dates: dict[str, str] = {}
    data_ages: dict[str, int] = {}
    signals: list[dict[str, Any]] = []

    for sym in pool.symbols:
        df = bars.get(sym)
        if df is None or df.empty:
            continue
        _, mkt = split_symbol(sym)
        last_px = round(float(df["close"].iloc[-1]), 4)
        last_date = df.index[-1].tz_convert(mkt.tz).date()
        age = int((now.tz_convert(mkt.tz).date() - last_date).days)
        latest_prices[sym] = last_px
        latest_dates[sym] = last_date.isoformat()
        data_ages[sym] = max(0, age)

        st = _ma_cross_state(df["close"], int(params["fast_period"]), int(params["slow_period"]))
        if st is None:
            continue
        signals.append({
            "symbol": sym,
            "market": mkt.code,
            "currency": mkt.currency,
            "last_close": last_px,
            "last_date": last_date.isoformat(),
            "days_since": max(0, age),
            **st,
        })

    account = broker.snapshot(latest_prices)
    # 先跑回撤自动熔断检查
    auto_tripped = risk_guard.check_drawdown_halt(account.drawdown)
    ks_state = risk_guard.kill_switch.status()

    # 按市场计算目标持仓股数：单标的权重 = min(等权, max_position_weight)
    syms_by_market: dict[str, list[str]] = {"US": [], "HK": []}
    for sym in pool.symbols:
        _, mkt = split_symbol(sym)
        syms_by_market[mkt.code].append(sym)

    intents: list[OrderIntent] = []
    for sig in signals:
        sym = sig["symbol"]
        mkt_code = sig["market"]
        px = sig["last_close"]
        lot = int(db_lots.get(sym, pool.lot_size(sym)))
        cur_pos = account.positions.get(sym)
        cur_qty = cur_pos.quantity if cur_pos else 0

        if sig["hold"]:
            n_syms = max(1, len(syms_by_market[mkt_code]))
            target_weight = min(1.0 / n_syms, risk_guard.config.max_position_weight)
            # 预留手续费缓冲，避免满额买入因手续费导致现金略微不足
            fee_buf = 1.0 + risk_guard.config.fee_rate.get(mkt_code, 0.0015)
            target_notional = account.equity[mkt_code] * target_weight / fee_buf
            raw_shares = math.floor(target_notional / px) if px > 0 else 0
            target_qty = (raw_shares // lot) * lot
        else:
            target_qty = 0

        delta = target_qty - cur_qty
        # 卖出优先清空全部；买入仅在差额至少 1 手且高于当前仓位 5% 门槛时调仓，避免细碎换手
        if delta < 0:
            sell_qty = (-delta // lot) * lot
            if target_qty == 0:
                sell_qty = cur_qty
            if sell_qty > 0:
                intents.append(
                    OrderIntent(
                        hypothesis_id=hypothesis_id,
                        symbol=sym,
                        market=mkt_code,
                        currency=sig["currency"],
                        side="SELL",
                        quantity=sell_qty,
                        ref_price=px,
                        lot_size=lot,
                        trade_date=sig["last_date"],
                        reason=f"{hypothesis_id} 信号为空仓（收盘 {px:.2f} <= {params['slow_period']} 日均线 {sig['slow_ma']:.2f}）",
                        current_quantity=cur_qty,
                        target_quantity=target_qty,
                    )
                )
        elif delta >= lot and (cur_qty == 0 or delta / max(1, target_qty) >= 0.15):
            buy_qty = (delta // lot) * lot
            if buy_qty > 0:
                intents.append(
                    OrderIntent(
                        hypothesis_id=hypothesis_id,
                        symbol=sym,
                        market=mkt_code,
                        currency=sig["currency"],
                        side="BUY",
                        quantity=buy_qty,
                        ref_price=px,
                        lot_size=lot,
                        trade_date=sig["last_date"],
                        reason=f"{hypothesis_id} 信号为持有（收盘 {px:.2f} > {params['slow_period']} 日均线 {sig['slow_ma']:.2f}）",
                        current_quantity=cur_qty,
                        target_quantity=target_qty,
                    )
                )

    # 先卖后买（释放现金），并逐笔过风控闸门
    intents.sort(key=lambda o: (0 if o.side == "SELL" else 1, o.symbol))
    checked: list[CheckedOrder] = []
    pending_orders = 0
    pending_notional = {"US": 0.0, "HK": 0.0}
    projected_cash = dict(account.cash)

    for intent in intents:
        decision = risk_guard.check(
            intent,
            pool_symbols=pool.symbols,
            data_age_days=data_ages.get(intent.symbol, 999),
            market_equity=account.equity[intent.market],
            market_cash=projected_cash[intent.market],
            pending_daily_orders=pending_orders,
            pending_daily_notional=pending_notional[intent.market],
        )
        checked.append(CheckedOrder(intent=intent, decision=decision))
        if decision.approved:
            pending_orders += 1
            pending_notional[intent.market] += intent.notional
            if intent.side == "SELL":
                projected_cash[intent.market] += intent.notional
            else:
                projected_cash[intent.market] -= intent.notional

    return ExecutionPlan(
        hypothesis_id=hypothesis_id,
        strategy=spec.describe(params),
        pool=pool.name,
        broker=broker.mode_label,
        account=account,
        kill_switch=ks_state,
        auto_halted=auto_tripped is not None,
        signals=signals,
        orders=checked,
    )


def execute_plan(
    hypothesis_id: str,
    *,
    store: BarStore,
    ledger: Ledger,
    broker: PaperBroker,
    risk_guard: RiskGuard,
    pools_file: Path = DEFAULT_POOLS_FILE,
    execute: bool = False,
    now_utc: pd.Timestamp | None = None,
) -> ExecutionPlan:
    """运行模拟盘调仓：默认仅预演（execute=False），加 execute=True 才提交风控通过的订单。"""
    plan = plan_orders(
        hypothesis_id,
        store=store,
        ledger=ledger,
        broker=broker,
        risk_guard=risk_guard,
        pools_file=pools_file,
        now_utc=now_utc,
    )

    if not execute:
        risk_guard.audit.append(
            "dry_run",
            hypothesis_id=hypothesis_id,
            broker=broker.mode_label,
            signals=len(plan.signals),
            proposed=len(plan.orders),
            approved=sum(1 for o in plan.orders if o.decision.approved),
            rejected=sum(1 for o in plan.orders if not o.decision.approved),
        )
        return plan

    plan.executed = True
    for item in plan.orders:
        intent = item.intent
        if not item.decision.approved:
            risk_guard.audit.append(
                "order_rejected",
                broker=broker.mode_label,
                **intent.to_dict(),
                reasons=item.decision.failed_reasons,
            )
            continue
        receipt = broker.submit_order(intent)
        plan.receipts.append(receipt)
        risk_guard.audit.append(
            "order_submitted",
            **intent.to_dict(),
            order_id=receipt.order_id,
            broker=receipt.broker,
            fee=receipt.fee,
            status=receipt.status,
        )

    return plan


def load_paper_status(
    *,
    paper_dir: Path = DEFAULT_PAPER_DIR,
    risk_file: Path = DEFAULT_RISK_FILE,
    latest_prices: dict[str, float] | None = None,
) -> dict[str, Any]:
    """只读读取模拟盘状态、全局熔断开关、风控阈值与近期审计记录（供 CLI 与看板展示）。"""
    config = load_risk_config(risk_file)
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    local_state = paper_dir / "local_account.json"
    initialized = local_state.exists() or (paper_dir / "audit.jsonl").exists() or (paper_dir / "kill_switch.json").exists()

    broker = LocalPaperBroker(local_state, config)
    snap = broker.snapshot(latest_prices or {}, persist_peaks=False)
    recent_audit = list(reversed(audit.entries(limit=20)))

    return {
        "initialized": initialized,
        "kill_switch": ks.status(),
        "limits": {
            "require_passed_hypothesis": config.require_passed_hypothesis,
            "max_data_age_days": config.max_data_age_days,
            "max_position_weight": config.max_position_weight,
            "max_daily_orders": config.max_daily_orders,
            "max_drawdown_halt": config.max_drawdown_halt,
            "auto_halt_mode": config.auto_halt_mode,
            "max_order_notional": config.max_order_notional,
            "max_daily_notional": config.max_daily_notional,
        },
        "local_account": {
            "cash": snap.cash,
            "equity": snap.equity,
            "peak_equity": snap.peak_equity,
            "drawdown": snap.drawdown,
            "updated_at": snap.updated_at,
            "positions": [
                {
                    "symbol": p.symbol,
                    "market": p.market,
                    "currency": p.currency,
                    "quantity": p.quantity,
                    "avg_cost": p.avg_cost,
                    "market_price": p.market_price,
                    "market_value": p.market_value,
                }
                for p in snap.positions.values()
            ],
        },
        "recent_audit": recent_audit,
        "sources": {
            "risk_config": str(risk_file).replace("\\", "/"),
            "state_dir": str(paper_dir).replace("\\", "/"),
        },
    }
