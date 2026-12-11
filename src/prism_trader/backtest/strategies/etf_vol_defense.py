"""宽基 ETF 月度波动率管理 + 短期美债防守策略（市场级多资产策略，只做多）。

针对 H002/H003/H005 在美股上暴露出的两个问题进行设计：
1. 个股动量选股在高效的美股大盘蓝筹上持续跑输买入持有，改用宽基 ETF（如 SPY + QQQ）承载股票风险敞口；
2. 避免日频均线 0/1 硬开关导致的上涨市洗盘踏空，也避免防守期持有零息现金：
   - 每月第一个交易日收盘后计算股票篮子过去 ``vol_window`` 日的年化实现波动率 ``equity_vol``，
     按目标波动率平滑缩放股票仓位 ``eq_scale = min(1.0, target_vol / equity_vol)``；
   - 可选趋势衰减（``trend_days > 0``）：若某只股票 ETF 收盘低于其 ``trend_days`` 日均线，
     将其股票权重乘以 ``trend_floor``（默认 0.25），保留低仓位防踏空而非一刀切清仓；
   - 全部未分配给股票的资金自动配置到防守型短期国债 ETF（``defensive_symbol``，默认 ``SHV.US``）赚取无风险利息。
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


class EtfVolDefenseConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    defensive_symbol: str = "SHV.US"
    vol_window: int = 20
    target_vol: float = 0.15
    trend_days: int = 0
    trend_floor: float = 0.25
    # 组合权重变动超过该绝对幅度（占总权益）才调仓，避免微小漂移产生无效换手
    rebalance_band: float = 0.05
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_etf_defense_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    defensive_id: InstrumentId | None,
    *,
    vol_window: int,
    target_vol: float,
    trend_days: int,
    trend_floor: float,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：根据已收盘价格计算股票 ETF 与防守短债 ETF 的目标仓位权重。"""
    risk_ids = [iid for iid in closes_by_id if iid != defensive_id]
    if not risk_ids:
        return {}

    min_len = max(vol_window + 1, trend_days if trend_days > 0 else 0)
    ready_risk = [iid for iid in risk_ids if len(closes_by_id[iid]) >= min_len]
    if not ready_risk:
        return {}

    # 1. 计算股票风险篮子（等权）过去 vol_window 日的年化实现波动率
    ret_rows = []
    for iid in ready_risk:
        tail = np.asarray(closes_by_id[iid][-(vol_window + 1):], dtype=float)
        if np.any(tail <= 0):
            continue
        ret_rows.append(np.diff(tail) / tail[:-1])
    if not ret_rows:
        return {}
    basket_rets = np.mean(np.vstack(ret_rows), axis=0)
    equity_vol = float(np.std(basket_rets, ddof=1) * np.sqrt(_TRADING_DAYS))
    vol_scale = min(1.0, target_vol / equity_vol) if (np.isfinite(equity_vol) and equity_vol > 1e-6) else 1.0

    # 2. 各股票 ETF 基础权重 = invest_ratio * vol_scale / N；若启用趋势衰减且跌破均线，乘以 trend_floor
    base_per_risk = invest_ratio * vol_scale / len(ready_risk)
    weights: dict[InstrumentId, float] = {}
    total_risk_w = 0.0
    for iid in ready_risk:
        w = base_per_risk
        if trend_days > 0:
            closes = closes_by_id[iid]
            ma = float(np.mean(closes[-trend_days:]))
            if closes[-1] <= ma:
                w *= trend_floor
        weights[iid] = w
        total_risk_w += w

    # 3. 剩余仓位全部转入防守短债 ETF（要求短债 ETF 已有收盘数据）
    if defensive_id is not None and closes_by_id.get(defensive_id):
        def_w = max(0.0, invest_ratio - total_risk_w)
        if def_w > 1e-6:
            weights[defensive_id] = def_w

    return weights


class EtfVolDefense(Strategy):
    def __init__(self, config: EtfVolDefenseConfig) -> None:
        if config.vol_window < 5:
            raise ValueError("vol_window 必须 >= 5")
        if config.target_vol <= 0:
            raise ValueError("target_vol 必须 > 0")
        if config.trend_days < 0:
            raise ValueError("trend_days 必须 >= 0")
        if not (0.0 <= config.trend_floor <= 1.0):
            raise ValueError("trend_floor 必须在 [0, 1] 之间")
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

        weights = compute_etf_defense_weights(
            self._closes,
            self._defensive_id,
            vol_window=self.config.vol_window,
            target_vol=self.config.target_vol,
            trend_days=self.config.trend_days,
            trend_floor=self.config.trend_floor,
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
