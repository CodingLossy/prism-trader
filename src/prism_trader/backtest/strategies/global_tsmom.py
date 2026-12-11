"""全球多资产独立风险桶时间序列动量策略（global_tsmom，市场级多资产策略，只做多）。

方法论参考 Moskowitz, Ooi & Pedersen (2012, JFE) 的 Time Series Momentum 与 Faber (2007)
多资产战术配置，针对 H008 暴露出的“池内资产高度同质、空头期把剩余资产杠杆化集中到 50%”两个问题进行重构：

1. 多资产独立分散：覆盖美股、发达除美、新兴市场、地产、综合大宗商品、黄金、长期美债等不同宏观驱动的资产类别；
2. 独立风险桶（Fixed-Sleeve）自动降仓：
   - 每月第一个交易日收盘后，对池内每类风险资产独立计算过去 ``lookback_days`` 日相对短期美债
     （``defensive_symbol``，默认 ``SHV.US``）的超额收益；
   - 超额收益为负的资产权重直接清零，其对应风险桶资金自动转入 ``SHV.US`` 赚取短债利息，
     绝不把空出的风险预算强行集中到少数仍在上涨的资产上；
   - 超额收益为正的资产按 ``(target_vol / vol_i) / N`` 计算波动率倒数仓位（受 ``max_asset_weight``
     单资产上限与 ``invest_ratio`` 零杠杆总仓位上限约束），其余资金同样配置到 ``SHV.US``。
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy

_TRADING_DAYS = 252.0


class GlobalTsmomConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    defensive_symbol: str = "SHV.US"
    lookback_days: int = 210
    vol_window: int = 60
    target_vol: float = 0.12
    max_asset_weight: float = 0.25
    rebalance_band: float = 0.03
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_global_tsmom_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    defensive_id: InstrumentId | None,
    *,
    lookback_days: int,
    vol_window: int,
    target_vol: float,
    max_asset_weight: float,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：按独立风险桶时间序列动量与波动率倒数计算多资产目标权重。"""
    risk_ids = [iid for iid in closes_by_id if iid != defensive_id]
    if not risk_ids:
        return {}

    min_len = max(lookback_days + 1, vol_window + 1)
    def_closes = closes_by_id.get(defensive_id, []) if defensive_id is not None else []
    if defensive_id is not None and len(def_closes) < lookback_days + 1:
        return {}

    def_ret = 0.0
    if defensive_id is not None:
        base_def = def_closes[-(lookback_days + 1)]
        if base_def <= 0 or def_closes[-1] <= 0:
            return {}
        def_ret = def_closes[-1] / base_def - 1.0

    ready_risk = [iid for iid in risk_ids if len(closes_by_id[iid]) >= min_len]
    if not ready_risk:
        return {}

    n_slots = len(ready_risk)
    raw_weights: dict[InstrumentId, float] = {}

    for iid in ready_risk:
        closes = closes_by_id[iid]
        base_px = closes[-(lookback_days + 1)]
        cur_px = closes[-1]
        if base_px <= 0 or cur_px <= 0:
            continue
        excess_ret = (cur_px / base_px - 1.0) - def_ret
        if excess_ret <= 0.0:
            continue

        tail = np.asarray(closes[-(vol_window + 1):], dtype=float)
        if np.any(tail <= 0):
            continue
        rets = np.diff(tail) / tail[:-1]
        vol = float(np.std(rets, ddof=1) * np.sqrt(_TRADING_DAYS))
        if not np.isfinite(vol) or vol < 1e-4:
            continue

        # 独立风险桶：每类资产仅占 1/N 风险预算，不把空头资产的预算转嫁给剩余资产
        slot_w = min(max_asset_weight, (target_vol / vol) / n_slots)
        if slot_w > 1e-6:
            raw_weights[iid] = slot_w

    total_risk = sum(raw_weights.values())
    weights: dict[InstrumentId, float] = {}
    if total_risk > invest_ratio and total_risk > 0:
        scale = invest_ratio / total_risk
        weights = {iid: w * scale for iid, w in raw_weights.items()}
        total_risk = invest_ratio
    else:
        weights = dict(raw_weights)

    if defensive_id is not None and def_closes:
        def_w = max(0.0, invest_ratio - total_risk)
        if def_w > 1e-6:
            weights[defensive_id] = def_w

    return weights


class GlobalTsmom(Strategy):
    def __init__(self, config: GlobalTsmomConfig) -> None:
        if config.lookback_days < 20:
            raise ValueError("lookback_days 必须 >= 20")
        if config.vol_window < 10:
            raise ValueError("vol_window 必须 >= 10")
        if config.target_vol <= 0:
            raise ValueError("target_vol 必须 > 0")
        if not (0.0 < config.max_asset_weight <= 1.0):
            raise ValueError("max_asset_weight 必须在 (0, 1] 之间")
        if len(config.instrument_ids) != len(config.bar_types):
            raise ValueError("instrument_ids 与 bar_types 长度必须一致")
        super().__init__(config)

        self._defensive_id: InstrumentId | None = None
        for iid in config.instrument_ids:
            if str(iid) == config.defensive_symbol:
                self._defensive_id = iid
                break

        self._closes: dict[InstrumentId, list[float]] = {iid: [] for iid in config.instrument_ids}
        self._last_seen_month: tuple[int, int] | None = None
        self._signal_pending_date: date | None = None

        self._pending_sells: dict[InstrumentId, int | None] = {}
        self._buy_weights: dict[InstrumentId, float] = {}
        self._buy_ready_after: date | None = None
        self._buy_equity_date: date | None = None
        self._buy_equity: float = 0.0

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

        if bar.ts_event < self.config.trade_start_ns:
            return
        ym = (d.year, d.month)
        if self._last_seen_month != ym:
            self._last_seen_month = ym
            self._signal_pending_date = d

    def on_trade_tick(self, tick: TradeTick) -> None:
        if tick.ts_event < self.config.trade_start_ns:
            return
        iid = tick.instrument_id
        if iid not in self._instruments:
            return
        today = self._local_date(tick.ts_event)

        if self._signal_pending_date is not None and today > self._signal_pending_date:
            self._signal_pending_date = None
            self._build_rebalance_plan(today)

        if iid in self._pending_sells:
            qty_to_sell = self._pending_sells.pop(iid)
            cur_qty = int(self.portfolio.net_position(iid))
            if cur_qty > 0:
                if qty_to_sell is None or qty_to_sell >= cur_qty:
                    self.close_all_positions(iid)
                elif qty_to_sell > 0:
                    self._market(iid, OrderSide.SELL, qty_to_sell)

        if iid in self._buy_weights:
            if self._buy_ready_after is not None and today <= self._buy_ready_after:
                return
            if self._buy_equity_date != today:
                self._pending_sells.clear()
                self._buy_equity_date = today
                _, self._buy_equity = self._market_equity()
            weight = self._buy_weights.pop(iid)
            self._execute_buy(iid, float(tick.price), self._buy_equity * weight)

    def _market_equity(self) -> tuple[float, float]:
        first_inst = self._instruments[self.config.instrument_ids[0]]
        account = self.portfolio.account(first_inst.id.venue)
        free_cash = float(account.balance_free(first_inst.quote_currency).as_double())
        pos_value = 0.0
        for iid in self.config.instrument_ids:
            qty = int(self.portfolio.net_position(iid))
            if qty > 0 and self._closes[iid]:
                pos_value += qty * self._closes[iid][-1]
        return free_cash, free_cash + pos_value

    def _build_rebalance_plan(self, exec_day: date) -> None:
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_equity_date = None

        weights = compute_global_tsmom_weights(
            self._closes,
            self._defensive_id,
            lookback_days=self.config.lookback_days,
            vol_window=self.config.vol_window,
            target_vol=self.config.target_vol,
            max_asset_weight=self.config.max_asset_weight,
            invest_ratio=self.config.invest_ratio,
        )
        if not weights:
            return

        _, equity = self._market_equity()
        if equity <= 0:
            return
        band = self.config.rebalance_band

        for iid in self.config.instrument_ids:
            cur_qty = int(self.portfolio.net_position(iid))
            last_px = self._closes[iid][-1] if self._closes[iid] else 0.0
            cur_w = (cur_qty * last_px) / equity if last_px > 0 else 0.0
            target_w = weights.get(iid, 0.0)

            if target_w <= 1e-6:
                if cur_qty > 0:
                    self._pending_sells[iid] = None
            elif cur_w - target_w > band and last_px > 0:
                inst = self._instruments[iid]
                lot = int(inst.lot_size)
                sell_val = (cur_w - target_w) * equity
                sell_qty = int(sell_val // (last_px * lot)) * lot
                if sell_qty >= cur_qty:
                    self._pending_sells[iid] = None
                elif sell_qty > 0:
                    self._pending_sells[iid] = sell_qty
            elif target_w - cur_w > band:
                self._buy_weights[iid] = target_w

        self._buy_ready_after = exec_day if self._pending_sells else None

    def _execute_buy(self, iid: InstrumentId, open_price: float, target_notional: float) -> None:
        if open_price <= 0 or target_notional <= 0:
            return
        inst = self._instruments[iid]
        cur_qty = int(self.portfolio.net_position(iid))
        deficit = target_notional - cur_qty * open_price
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
        self._last_seen_month = None
        self._signal_pending_date = None
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_ready_after = None
        self._buy_equity_date = None
