"""月度横截面双动量轮动策略（市场级组合策略，只做多）。

在一个市场（US 或 HK）的全部股票池内按月轮动，避免单标的日频均线在震荡市里反复进出：

1. **调仓节奏**：每月第一个交易日收盘后确认调仓信号（严格只用已收盘价格，不预知月末日期）。
2. **相对动量排序**：计算每只股票剔除最近 ``skip_days`` 个交易日后的过去 ``lookback_days`` 动量收益：
   ``close[t - skip_days] / close[t - lookback_days] - 1``，选排名前 ``top_n`` 只。
   剔除近 1 个月（默认 21 个交易日）用于避开短期反转效应。
3. **绝对动量防守**：若开启 ``abs_filter``，只有自身动量收益大于 0 的入选标的才持有，
   未达标的名额保留现金（熊市自动降仓，牛市满仓轮动）。
4. **先卖后买与换手控制**：
   - 有卖出或超重减仓时，在信号日次日（T+1）开盘执行卖出，T+2 开盘用已回笼现金执行买入；
     无卖出时直接在 T+1 开盘买入。
   - 保留持仓在目标权重 ±``rebalance_band`` 范围内不反复微调，减少港股印花税损耗。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy

# 允许标的最新收盘日滞后于市场最新收盘日的最大自然日数（过滤长期停牌股）
_MAX_STALE_CALENDAR_DAYS = 7


class MomentumRotationConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    lookback_days: int = 252
    skip_days: int = 21
    top_n: int = 5
    abs_filter: bool = True
    rebalance_band: float = 0.25
    # 留 2% 现金缓冲用于覆盖手续费与开盘跳空波动
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


class MomentumRotation(Strategy):
    def __init__(self, config: MomentumRotationConfig) -> None:
        if config.lookback_days <= config.skip_days or config.skip_days < 0:
            raise ValueError("必须满足 lookback_days > skip_days >= 0")
        if config.top_n < 1:
            raise ValueError("top_n 必须 >= 1")
        if len(config.instrument_ids) != len(config.bar_types):
            raise ValueError("instrument_ids 与 bar_types 长度必须一致")
        super().__init__(config)

        self._closes: dict[InstrumentId, list[float]] = {iid: [] for iid in config.instrument_ids}
        self._last_bar_date: dict[InstrumentId, date] = {}
        self._last_seen_month: tuple[int, int] | None = None
        self._signal_pending_date: date | None = None

        # 待执行计划
        self._planned_for_date: date | None = None
        self._pending_sells: dict[InstrumentId, int | None] = {}  # None = 全平，正整数 = 减仓股数
        self._buy_targets: set[InstrumentId] = set()
        self._buy_ready_after: date | None = None  # 必须晚于该日期（卖单结算后）才买；None 表示当日即可买
        self._buy_budget_date: date | None = None
        self._buy_slot_notional: float = 0.0

    def on_start(self) -> None:
        self._instruments = {}
        for iid, bt in zip(self.config.instrument_ids, self.config.bar_types):
            inst = self.cache.instrument(iid)
            if inst is None:
                self.log.error(f"找不到 {iid}")
                self.stop()
                return
            self._instruments[iid] = inst
            self.subscribe_bars(bt)
            self.subscribe_trade_ticks(iid)

    def _local_date(self, ts_ns: int) -> date:
        return pd.Timestamp(ts_ns, unit="ns", tz="UTC").tz_convert(self.config.market_tz).date()

    def on_bar(self, bar: Bar) -> None:
        iid = bar.bar_type.instrument_id
        if iid not in self._closes:
            return
        d = self._local_date(bar.ts_event)
        self._closes[iid].append(float(bar.close))
        self._last_bar_date[iid] = d

        if bar.ts_event < self.config.trade_start_ns:
            return
        ym = (d.year, d.month)
        if self._last_seen_month != ym:
            self._last_seen_month = ym
            # 只记录信号日，不在此刻排序：同日其它股票的收盘 Bar 此时可能尚未全部到达；
            # 等次日第一笔开盘 Tick 到达时，该日全部股票的收盘 Bar 必然已经收齐。
            self._signal_pending_date = d

    def on_trade_tick(self, tick: TradeTick) -> None:
        if tick.ts_event < self.config.trade_start_ns:
            return
        iid = tick.instrument_id
        if iid not in self._instruments:
            return
        today = self._local_date(tick.ts_event)

        # 1. 新调仓信号已就绪（今日晚于信号日，说明信号日全部股票收盘 Bar 已收齐）
        if self._signal_pending_date is not None and today > self._signal_pending_date:
            signal_day = self._signal_pending_date
            self._signal_pending_date = None
            self._build_rebalance_plan(signal_day, today)

        # 2. 执行卖出（在各标的自己的开盘 Tick 上按开盘价成交）
        if iid in self._pending_sells:
            qty_to_sell = self._pending_sells.pop(iid)
            cur_qty = int(self.portfolio.net_position(iid))
            if cur_qty > 0:
                if qty_to_sell is None or qty_to_sell >= cur_qty:
                    self.close_all_positions(iid)
                elif qty_to_sell > 0:
                    self._market(iid, OrderSide.SELL, qty_to_sell)

        # 3. 执行买入（若本轮有卖出，则等到次日卖单全部结算后按最新可用现金计算单槽金额）
        if iid in self._buy_targets:
            if self._buy_ready_after is not None and today <= self._buy_ready_after:
                return
            if self._buy_budget_date != today:
                # 兜底：若某只待卖股票前一日停牌未能卖出，清掉残留卖单，以实际现金为准
                self._pending_sells.clear()
                self._buy_budget_date = today
                self._buy_slot_notional = self._target_slot_notional()
            self._buy_targets.discard(iid)
            self._execute_buy(iid, float(tick.price), self._buy_slot_notional)

    def _market_equity(self) -> tuple[float, float]:
        """返回 (可用现金, 估算总权益 = 可用现金 + 持仓按最新收盘价估值)。"""
        first_inst = self._instruments[self.config.instrument_ids[0]]
        account = self.portfolio.account(first_inst.id.venue)
        free_cash = float(account.balance_free(first_inst.quote_currency).as_double())
        pos_value = 0.0
        for iid in self.config.instrument_ids:
            qty = int(self.portfolio.net_position(iid))
            if qty > 0 and self._closes[iid]:
                pos_value += qty * self._closes[iid][-1]
        return free_cash, free_cash + pos_value

    def _target_slot_notional(self) -> float:
        _, equity = self._market_equity()
        return max(0.0, equity * self.config.invest_ratio / self.config.top_n)

    def _select_targets(self, signal_day: date) -> list[InstrumentId]:
        lb = self.config.lookback_days
        skip = self.config.skip_days
        scored: list[tuple[float, str, InstrumentId]] = []
        for iid in self.config.instrument_ids:
            closes = self._closes[iid]
            last_d = self._last_bar_date.get(iid)
            if last_d is None or (signal_day - last_d).days > _MAX_STALE_CALENDAR_DAYS:
                continue
            if len(closes) <= lb:
                continue
            p_end = closes[-1 - skip]
            p_start = closes[-1 - lb]
            if p_start <= 0 or p_end <= 0:
                continue
            mom = p_end / p_start - 1.0
            scored.append((mom, str(iid), iid))
        scored.sort(key=lambda x: (-x[0], x[1]))
        top = scored[:self.config.top_n]
        if self.config.abs_filter:
            return [iid for mom, _, iid in top if mom > 0.0]
        return [iid for _, _, iid in top]

    def _build_rebalance_plan(self, signal_day: date, exec_day: date) -> None:
        self._pending_sells.clear()
        self._buy_targets.clear()
        self._buy_budget_date = None
        self._planned_for_date = exec_day

        targets = set(self._select_targets(signal_day))
        slot = self._target_slot_notional()
        band = self.config.rebalance_band

        for iid in self.config.instrument_ids:
            cur_qty = int(self.portfolio.net_position(iid))
            last_px = self._closes[iid][-1] if self._closes[iid] else 0.0
            cur_val = cur_qty * last_px

            if iid not in targets:
                if cur_qty > 0:
                    self._pending_sells[iid] = None
            else:
                if cur_qty == 0:
                    self._buy_targets.add(iid)
                elif slot > 0 and cur_val > slot * (1.0 + band) and last_px > 0:
                    inst = self._instruments[iid]
                    lot = int(inst.lot_size)
                    excess_val = cur_val - slot
                    sell_qty = int(excess_val // (last_px * lot)) * lot
                    if 0 < sell_qty < cur_qty:
                        self._pending_sells[iid] = sell_qty
                elif slot > 0 and cur_val < slot * (1.0 - band):
                    self._buy_targets.add(iid)

        # 本轮有卖出时，等卖单在 exec_day 开盘成交结算后，再于下一个交易日开盘买入
        self._buy_ready_after = exec_day if self._pending_sells else None

    def _execute_buy(self, iid: InstrumentId, open_price: float, slot_notional: float) -> None:
        if open_price <= 0 or slot_notional <= 0:
            return
        inst = self._instruments[iid]
        cur_qty = int(self.portfolio.net_position(iid))
        deficit = slot_notional - cur_qty * open_price
        if deficit <= 0:
            return
        account = self.portfolio.account(inst.id.venue)
        free_cash = float(account.balance_free(inst.quote_currency).as_double())
        fee_rate = float(inst.taker_fee)
        budget = min(deficit, free_cash / (1.0 + fee_rate) * 0.995)
        lot = int(inst.lot_size)
        lots = int(budget // (open_price * lot))
        qty = max(lots, 0) * lot
        if qty > 0:
            self._market(iid, OrderSide.BUY, qty)

    def _market(self, iid: InstrumentId, side: OrderSide, qty: int) -> None:
        order = self.order_factory.market(
            instrument_id=iid,
            order_side=side,
            quantity=Quantity.from_int(qty),
            time_in_force=TimeInForce.DAY,
        )
        self.submit_order(order)

    def on_stop(self) -> None:
        for iid in self.config.instrument_ids:
            if not self.portfolio.is_flat(iid):
                self.close_all_positions(iid)

    def on_reset(self) -> None:
        for iid in self._closes:
            self._closes[iid].clear()
        self._last_bar_date.clear()
        self._last_seen_month = None
        self._signal_pending_date = None
        self._pending_sells.clear()
        self._buy_targets.clear()
        self._buy_ready_after = None
        self._buy_budget_date = None
