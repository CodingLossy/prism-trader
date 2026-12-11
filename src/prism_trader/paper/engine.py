"""模拟盘信号调仓引擎：从通过检验的假设生成目标仓位，经硬风控闸门后预演或提交。

仓位规则与回测（``backtest/runner.py``）保持一致，模拟盘结果才能和样本外检验对照：
- 每只股票的开仓金额 = 该市场起始资金 × 98% ÷ 该市场股票数，再按可用现金封顶
- 只在"应持有且当前空仓"时买入，"应空仓且有持仓"时全部卖出，中途不补仓、不减仓
- 收盘后产生信号，下一交易日开盘成交
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.strategies import get_strategy
from prism_trader.backtest.strategies.global_tsmom import compute_global_tsmom_weights
from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol, trade_date_of
from prism_trader.paper.broker import AccountSnapshot, LocalPaperBroker, NextOpenLookup, OrderReceipt, PaperBroker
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
from prism_trader.research.hypothesis import LEDGER_FILE, Ledger, check_pool, registered_adjust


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
    fills: list[dict[str, Any]] = field(default_factory=list)  # 本次运行结算的待成交订单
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


def compute_global_tsmom_signals(
    bars: dict[str, pd.DataFrame],
    pool_symbols: tuple[str, ...] | list[str],
    params: dict[str, Any],
    *,
    now_utc: pd.Timestamp | None = None,
) -> list[dict[str, Any]]:
    """计算 global_tsmom 策略在最新收盘数据上的各资产目标权重与明细信号（模拟盘与看板共用）。"""
    now = now_utc or pd.Timestamp.now(tz="UTC")
    lookback_days = int(params["lookback_days"])
    vol_window = int(params["vol_window"])
    target_vol = float(params["target_vol"])
    max_asset_weight = float(params["max_asset_weight"])
    rebalance_band = float(params["rebalance_band"])
    defensive_symbol = str(params["defensive_symbol"])
    invest_ratio = 0.98

    closes_now: dict[InstrumentId, list[float]] = {}
    closes_prev: dict[InstrumentId, list[float]] = {}
    dates_by_sym: dict[str, list] = {}
    id_by_sym: dict[str, InstrumentId] = {}

    for sym in pool_symbols:
        df = bars.get(sym)
        if df is None or df.empty:
            continue
        _, mkt = split_symbol(sym)
        iid = InstrumentId.from_str(sym)
        id_by_sym[sym] = iid
        vals = [float(x) for x in df["close"].tolist()]
        closes_now[iid] = vals
        closes_prev[iid] = vals[:-1] if len(vals) > 1 else []
        dates_by_sym[sym] = [ts.tz_convert(mkt.tz).date() for ts in df.index]

    def_id = id_by_sym.get(defensive_symbol)
    weights_now = compute_global_tsmom_weights(
        closes_now, def_id,
        lookback_days=lookback_days, vol_window=vol_window,
        target_vol=target_vol, max_asset_weight=max_asset_weight, invest_ratio=invest_ratio,
    )
    weights_prev = compute_global_tsmom_weights(
        closes_prev, def_id,
        lookback_days=lookback_days, vol_window=vol_window,
        target_vol=target_vol, max_asset_weight=max_asset_weight, invest_ratio=invest_ratio,
    )

    def_ret: float | None = None
    if def_id is not None and len(closes_now.get(def_id, [])) >= lookback_days + 1:
        dc = closes_now[def_id]
        if dc[-(lookback_days + 1)] > 0:
            def_ret = dc[-1] / dc[-(lookback_days + 1)] - 1.0

    # 是否为新月份第一个交易日（与 GlobalTsmom.on_bar 的月度调仓触发条件一致）
    rebalance_day = False
    for ds in dates_by_sym.values():
        if len(ds) >= 2 and (ds[-1].year, ds[-1].month) != (ds[-2].year, ds[-2].month):
            rebalance_day = True
            break

    signals: list[dict[str, Any]] = []
    for sym in pool_symbols:
        df = bars.get(sym)
        if df is None or df.empty:
            continue
        _, mkt = split_symbol(sym)
        iid = id_by_sym[sym]
        last_px = round(float(df["close"].iloc[-1]), 4)
        last_date = dates_by_sym[sym][-1]
        age = max(0, int((now.tz_convert(mkt.tz).date() - last_date).days))
        w_now = round(float(weights_now.get(iid, 0.0)), 4)
        w_prev = round(float(weights_prev.get(iid, 0.0)), 4)
        is_def = sym == defensive_symbol

        excess_ret: float | None = None
        vol_60d: float | None = None
        vals = closes_now[iid]
        if not is_def and len(vals) >= lookback_days + 1 and def_ret is not None and vals[-(lookback_days + 1)] > 0:
            excess_ret = round((vals[-1] / vals[-(lookback_days + 1)] - 1.0) - def_ret, 4)
        if not is_def and len(vals) >= vol_window + 1:
            tail = np.asarray(vals[-(vol_window + 1):], dtype=float)
            if np.all(tail > 0):
                vol_val = float(np.std(np.diff(tail) / tail[:-1], ddof=1) * np.sqrt(252.0))
                if np.isfinite(vol_val):
                    vol_60d = round(vol_val, 4)

        w_delta = w_now - w_prev
        changed = abs(w_delta) > rebalance_band or ((w_now > 1e-6) != (w_prev > 1e-6))
        next_action: str | None = None
        if rebalance_day and abs(w_delta) > rebalance_band:
            next_action = "月初调仓 · 下一交易日开盘增配" if w_delta > 0 else "月初调仓 · 下一交易日开盘减配"
        elif changed:
            next_action = "目标权重变动（待下月初调仓）"

        signals.append({
            "symbol": sym,
            "market": mkt.code,
            "currency": mkt.currency,
            "last_close": last_px,
            "last_date": last_date.isoformat(),
            "days_since": age,
            "hold": w_now > 1e-6,
            "state": "持有" if w_now > 1e-6 else "空仓",
            "changed": changed,
            "target_weight": w_now,
            "prev_weight": w_prev,
            "excess_ret": excess_ret,
            "vol_60d": vol_60d,
            "is_defensive": is_def,
            "rebalance_day": rebalance_day,
            "next_action": next_action,
        })
    return signals


def resolve_local_account_path(
    paper_dir: Path,
    hypothesis_id: str | None = None,
    *,
    isolated: bool = False,
) -> Path:
    """解析本地模拟盘账户状态文件路径。

    单假设场景沿用 ``local_account.json``；多假设并行或已建独立账本时使用
    ``accounts/<hypothesis_id>.json``，避免不同假设在同一只标的上互相覆盖仓位。
    """
    if hypothesis_id:
        per_hypo = paper_dir / "accounts" / f"{hypothesis_id}.json"
        if isolated or per_hypo.exists():
            return per_hypo
    return paper_dir / "local_account.json"


def next_open_lookup(store: BarStore, adjust: str = "forward") -> NextOpenLookup:
    """返回一个函数：给定股票和订单所在交易日，找该日之后第一个交易日的开盘价。"""
    cache: dict[str, pd.DataFrame] = {}

    def lookup(symbol: str, trade_date: str):
        if symbol not in cache:
            cache[symbol] = store.load([symbol], adjust=adjust)[symbol]
        df = cache[symbol]
        if df.empty:
            return None
        _, mkt = split_symbol(symbol)
        dates = [trade_date_of(ts, mkt) for ts in df.index]
        after = [(d, float(o)) for d, o in zip(dates, df["open"]) if d.isoformat() > trade_date]
        return after[0] if after else None

    return lookup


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
    strategy_name = reg["strategy"]
    if strategy_name not in ("ma_cross", "global_tsmom"):
        raise ValueError(f"暂不支持将策略 {strategy_name} 接入模拟盘调仓")

    spec = get_strategy(strategy_name)
    raw_params = last_test["params"] if last_test else None
    params = spec.resolve(raw_params)
    # 股票池必须和登记时一致，否则这不是检验过的策略，拒绝下单
    pool = check_pool(hypothesis_id, reg["pool"], ledger, pools_file)
    adjust = registered_adjust(hypothesis_id, ledger)  # 和检验时用同一种复权数据
    bars = store.load(pool.symbols, adjust=adjust)
    db_lots = store.lot_sizes(pool.symbols)
    now = now_utc or pd.Timestamp.now(tz="UTC")

    latest_prices: dict[str, float] = {}
    data_ages: dict[str, int] = {}
    signals: list[dict[str, Any]] = []

    if strategy_name == "ma_cross":
        for sym in pool.symbols:
            df = bars.get(sym)
            if df is None or df.empty:
                continue
            _, mkt = split_symbol(sym)
            last_px = round(float(df["close"].iloc[-1]), 4)
            last_date = df.index[-1].tz_convert(mkt.tz).date()
            age = max(0, int((now.tz_convert(mkt.tz).date() - last_date).days))
            latest_prices[sym] = last_px
            data_ages[sym] = age

            st = _ma_cross_state(df["close"], int(params["fast_period"]), int(params["slow_period"]))
            if st is None:
                continue
            signals.append({
                "symbol": sym,
                "market": mkt.code,
                "currency": mkt.currency,
                "last_close": last_px,
                "last_date": last_date.isoformat(),
                "days_since": age,
                **st,
            })
    else:
        signals = compute_global_tsmom_signals(bars, pool.symbols, params, now_utc=now)
        for sig in signals:
            latest_prices[sig["symbol"]] = sig["last_close"]
            data_ages[sig["symbol"]] = sig["days_since"]

    # persist_peaks=True：每次运行都记录最高权益，回撤才是相对真实峰值计算的
    account = broker.snapshot(latest_prices, persist_peaks=True)
    pending_symbols = {o["symbol"] for o in account.pending_orders}
    # 先跑回撤自动熔断检查
    auto_tripped = risk_guard.check_drawdown_halt(account.drawdown)
    ks_state = risk_guard.kill_switch.status()

    intents: list[OrderIntent] = []
    if strategy_name == "ma_cross":
        # 每个市场里每只股票的开仓金额（与回测 runner 的默认规则相同）
        n_by_market: dict[str, int] = {"US": 0, "HK": 0}
        for sym in pool.symbols:
            n_by_market[split_symbol(sym)[1].code] += 1
        per_symbol_notional = {
            m: risk_guard.config.starting_cash[m] * 0.98 / n for m, n in n_by_market.items() if n > 0
        }
        projected_buy_cash = dict(account.cash)

        for sig in signals:
            sym = sig["symbol"]
            if sym in pending_symbols:
                continue  # 上一次的订单还在等开盘成交，不重复下单
            mkt_code = sig["market"]
            px = sig["last_close"]
            lot = int(db_lots.get(sym, pool.lot_size(sym)))
            cur_pos = account.positions.get(sym)
            cur_qty = cur_pos.quantity if cur_pos else 0
            common = dict(
                hypothesis_id=hypothesis_id, symbol=sym, market=mkt_code, currency=sig["currency"],
                ref_price=px, lot_size=lot, trade_date=sig["last_date"], current_quantity=cur_qty,
            )

            if not sig["hold"] and cur_qty > 0:
                intents.append(OrderIntent(
                    **common, side="SELL", quantity=cur_qty, target_quantity=0,
                    reason=f"{hypothesis_id} 信号为空仓（收盘 {px:.2f} <= {params['slow_period']} 日均线 {sig['slow_ma']:.2f}）",
                ))
            elif sig["hold"] and cur_qty == 0:
                fee_buf = 1.0 + risk_guard.config.fee_rate.get(mkt_code, 0.0015)
                budget = min(per_symbol_notional[mkt_code], projected_buy_cash[mkt_code] / fee_buf * 0.995)
                qty = int(budget // (px * lot)) * lot if px > 0 else 0
                if qty > 0:
                    projected_buy_cash[mkt_code] -= qty * px * fee_buf
                    intents.append(OrderIntent(
                        **common, side="BUY", quantity=qty, target_quantity=qty,
                        reason=f"{hypothesis_id} 信号为持有（收盘 {px:.2f} > {params['slow_period']} 日均线 {sig['slow_ma']:.2f}）",
                    ))
    else:
        # global_tsmom：首次建仓或每月初第一个交易日按目标权重先卖后买调仓
        band = float(params["rebalance_band"])
        pool_set = set(pool.symbols)
        has_positions = any(
            pos.quantity > 0 for sym, pos in account.positions.items() if sym in pool_set
        )
        has_pending = any(o["symbol"] in pool_set for o in account.pending_orders)
        rebalance_due = (not has_positions and not has_pending) or any(s.get("rebalance_day") for s in signals)

        if rebalance_due:
            projected_buy_cash = dict(account.cash)
            buy_candidates: list[tuple[dict[str, Any], int, int, float]] = []

            # 第一遍：生成卖出单并估算释放后的可用现金
            for sig in signals:
                sym = sig["symbol"]
                if sym in pending_symbols:
                    continue
                mkt_code = sig["market"]
                px = sig["last_close"]
                equity = account.equity.get(mkt_code, 0.0)
                if px <= 0 or equity <= 0:
                    continue
                lot = int(db_lots.get(sym, pool.lot_size(sym)))
                cur_pos = account.positions.get(sym)
                cur_qty = cur_pos.quantity if cur_pos else 0
                cur_w = (cur_qty * px) / equity
                target_w = float(sig["target_weight"])
                fee_rate = risk_guard.config.fee_rate.get(mkt_code, 0.0015)

                common = dict(
                    hypothesis_id=hypothesis_id, symbol=sym, market=mkt_code, currency=sig["currency"],
                    ref_price=px, lot_size=lot, trade_date=sig["last_date"], current_quantity=cur_qty,
                )
                if target_w <= 1e-6 and cur_qty > 0:
                    intents.append(OrderIntent(
                        **common, side="SELL", quantity=cur_qty, target_quantity=0,
                        reason=f"{hypothesis_id} 月度调仓清仓（目标权重 0.0%，当前 {cur_w:.1%}）",
                    ))
                    projected_buy_cash[mkt_code] += cur_qty * px * (1.0 - fee_rate)
                elif cur_w - target_w > band and cur_qty > 0:
                    sell_val = (cur_w - target_w) * equity
                    sell_qty = min(cur_qty, int(sell_val // (px * lot)) * lot)
                    if sell_qty > 0:
                        intents.append(OrderIntent(
                            **common, side="SELL", quantity=sell_qty, target_quantity=cur_qty - sell_qty,
                            reason=f"{hypothesis_id} 月度调仓减配（目标权重 {target_w:.1%}，当前 {cur_w:.1%}）",
                        ))
                        projected_buy_cash[mkt_code] += sell_qty * px * (1.0 - fee_rate)
                elif target_w - cur_w > band:
                    buy_candidates.append((sig, lot, cur_qty, target_w))

            # 第二遍：按目标权重从高到低生成买入单
            buy_candidates.sort(key=lambda x: x[3], reverse=True)
            for sig, lot, cur_qty, target_w in buy_candidates:
                sym = sig["symbol"]
                mkt_code = sig["market"]
                px = sig["last_close"]
                equity = account.equity.get(mkt_code, 0.0)
                cur_w = (cur_qty * px) / equity if equity > 0 else 0.0
                deficit = target_w * equity - cur_qty * px
                fee_buf = 1.0 + risk_guard.config.fee_rate.get(mkt_code, 0.0015)
                budget = min(deficit, projected_buy_cash[mkt_code] / fee_buf * 0.995)
                qty = int(budget // (px * lot)) * lot if budget > 0 and px > 0 else 0
                if qty > 0:
                    projected_buy_cash[mkt_code] -= qty * px * fee_buf
                    intents.append(OrderIntent(
                        hypothesis_id=hypothesis_id, symbol=sym, market=mkt_code, currency=sig["currency"],
                        side="BUY", quantity=qty, target_quantity=cur_qty + qty, current_quantity=cur_qty,
                        ref_price=px, lot_size=lot, trade_date=sig["last_date"],
                        reason=f"{hypothesis_id} 组合配置买入（目标权重 {target_w:.1%}，当前 {cur_w:.1%}）",
                    ))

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
    """运行模拟盘调仓：默认仅预演（execute=False），加 execute=True 才提交风控通过的订单。

    正式执行时，先用行情库里已有的开盘价结算之前的待成交订单，再按最新信号生成新订单。
    预演不结算、不改账户。
    """
    fills: list[dict[str, Any]] = []
    if execute:
        fills = broker.settle(next_open_lookup(store, registered_adjust(hypothesis_id, ledger)))
        for f in fills:
            risk_guard.audit.append("order_filled" if f["quantity"] > 0 else "order_cancelled",
                                    broker=broker.mode_label, **f)

    plan = plan_orders(
        hypothesis_id,
        store=store,
        ledger=ledger,
        broker=broker,
        risk_guard=risk_guard,
        pools_file=pools_file,
        now_utc=now_utc,
    )
    plan.fills = fills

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
    # 记录每次正式运行看到的跨市场共同最新收盘日（取各标的最新日期的最小值，避免港股已收盘而美股未开盘导致对账缺日）
    signal_dates = sorted({s["last_date"] for s in plan.signals})
    risk_guard.audit.append(
        "paper_run", hypothesis_id=hypothesis_id, broker=broker.mode_label,
        signal_date=signal_dates[0] if signal_dates else None,
        settled=len(fills), proposed=len(plan.orders),
    )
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

    accounts: dict[str, Any] = {}
    acct_dir = paper_dir / "accounts"
    if acct_dir.exists():
        for path in sorted(acct_dir.glob("*.json")):
            sub = LocalPaperBroker(path, config).snapshot(latest_prices or {}, persist_peaks=False)
            accounts[path.stem] = {
                "cash": sub.cash,
                "equity": sub.equity,
                "drawdown": sub.drawdown,
                "pending_orders": sub.pending_orders,
                "updated_at": sub.updated_at,
                "positions": [
                    {
                        "symbol": p.symbol, "market": p.market, "currency": p.currency,
                        "quantity": p.quantity, "avg_cost": p.avg_cost,
                        "market_price": p.market_price, "market_value": p.market_value,
                    }
                    for p in sub.positions.values()
                ],
            }
        initialized = initialized or bool(accounts)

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
            "pending_orders": snap.pending_orders,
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
        "hypothesis_accounts": accounts,
        "recent_audit": recent_audit,
        "sources": {
            "risk_config": str(risk_file).replace("\\", "/"),
            "state_dir": str(paper_dir).replace("\\", "/"),
        },
    }
