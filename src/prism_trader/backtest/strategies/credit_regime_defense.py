"""美股信用利差宏观状态 + 周频股票趋势双确认防守策略（市场级多资产策略，只做多）。

经济逻辑与前序假设（H001–H008）的本质区别：
1. 引入独立于股票自身价格的机构信用市场信息：高收益公司债 ETF（``HYG.US``）相对中期国债 ETF
   （``IEF.US``）的比值 ``HYG / IEF``。信用利差收窄（比值高于均线）代表信用与流动性环境健康；
   信用利差走阔（比值跌破均线）代表机构债券市场开始定价违约与紧缩风险。
2. 用周频评估（每周第一个交易日收盘触发、下一交易日开盘执行）平衡响应速度与换手摩擦：
   比月频（H007/H008）更能及时应对 2020/2022 级别的急跌，同时大幅减少日频均线（H002/H003）的洗盘噪音。
3. 双维度分级仓位 + 短债生息：
   - 股票趋势向上 且 信用状态健康：该股票 ETF 满配（权重系数 1.0）；
   - 股票趋势与信用状态仅一项走弱：降为谨慎半仓（权重系数 ``caution_scale``，默认 0.5）；
   - 股票趋势跌破均线 且 信用利差同时恶化：全面转入防守（权重系数 0.0）；
   - 所有未分配给股票 ETF 的资金自动配置到短期美国国债 ETF（``defensive_symbol``，默认 ``SHV.US``）。
4. 外生宏观信号标的（``HYG.US``、``IEF.US``）仅订阅日线用于状态判断，绝不下单交易。
"""

from __future__ import annotations

from datetime import date

import pandas as pd
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy


class CreditRegimeDefenseConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    signal_instrument_ids: tuple[InstrumentId, ...]
    signal_bar_types: tuple[BarType, ...]
    market_tz: str
    defensive_symbol: str = "SHV.US"
    credit_risk_symbol: str = "HYG.US"
    credit_safe_symbol: str = "IEF.US"
    credit_ma_days: int = 50
    trend_days: int = 150
    caution_scale: float = 0.5
    rebalance_band: float = 0.05
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_credit_defense_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    defensive_id: InstrumentId | None,
    credit_risk_by_date: dict[date, float],
    credit_safe_by_date: dict[date, float],
    *,
    credit_ma_days: int,
    trend_days: int,
    caution_scale: float,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：结合信用利差比值（HYG/IEF）与股票趋势计算目标仓位权重。"""
    risk_ids = [iid for iid in closes_by_id if iid != defensive_id]
    if not risk_ids:
        return {}

    ready_risk = [iid for iid in risk_ids if len(closes_by_id[iid]) >= trend_days]
    if not ready_risk:
        return {}

    common_dates = sorted(set(credit_risk_by_date) & set(credit_safe_by_date))
    if len(common_dates) < credit_ma_days:
        return {}

    recent_dates = common_dates[-credit_ma_days:]
    ratios: list[float] = []
    for d in recent_dates:
        r_px = credit_risk_by_date[d]
        s_px = credit_safe_by_date[d]
        if r_px <= 0 or s_px <= 0:
            return {}
        ratios.append(r_px / s_px)

    credit_ma = sum(ratios) / len(ratios)
    credit_risk_on = ratios[-1] > credit_ma

    base_per_risk = invest_ratio / len(ready_risk)
    weights: dict[InstrumentId, float] = {}
    total_risk_w = 0.0

    for iid in ready_risk:
        closes = closes_by_id[iid]
        tail = closes[-trend_days:]
        eq_ma = sum(tail) / len(tail)
        eq_trend_up = closes[-1] > eq_ma

        if eq_trend_up and credit_risk_on:
            scale = 1.0
        elif eq_trend_up or credit_risk_on:
            scale = caution_scale
        else:
            scale = 0.0

        w = base_per_risk * scale
        if w > 1e-6:
            weights[iid] = w
            total_risk_w += w

    if defensive_id is not None and closes_by_id.get(defensive_id):
        def_w = max(0.0, invest_ratio - total_risk_w)
        if def_w > 1e-6:
            weights[defensive_id] = def_w

    return weights


class CreditRegimeDefense(Strategy):
    def __init__(self, config: CreditRegimeDefenseConfig) -> None:
        if config.credit_ma_days < 10:
            raise ValueError("credit_ma_days 必须 >= 10")
        if config.trend_days < 20:
            raise ValueError("trend_days 必须 >= 20")
        if not (0.0 <= config.caution_scale <= 1.0):
            raise ValueError("caution_scale 必须在 [0, 1] 之间")
        if len(config.instrument_ids) != len(config.bar_types):
            raise ValueError("instrument_ids 与 bar_types 长度必须一致")
        if len(config.signal_instrument_ids) != len(config.signal_bar_types):
            raise ValueError("signal_instrument_ids 与 signal_bar_types 长度必须一致")
        super().__init__(config)

        self._defensive_id: InstrumentId | None = None
        for iid in config.instrument_ids:
            if str(iid) == config.defensive_symbol:
                self._defensive_id = iid
                break

        self._credit_risk_id: InstrumentId | None = None
        self._credit_safe_id: InstrumentId | None = None
        for iid in (*config.signal_instrument_ids, *config.instrument_ids):
            if str(iid) == config.credit_risk_symbol:
                self._credit_risk_id = iid
            if str(iid) == config.credit_safe_symbol:
                self._credit_safe_id = iid
        if self._credit_risk_id is None or self._credit_safe_id is None:
            raise ValueError(
                f"缺少信用利差信号标的：{config.credit_risk_symbol} / {config.credit_safe_symbol}"
            )

        self._tradable_set = set(config.instrument_ids)
        self._closes: dict[InstrumentId, list[float]] = {iid: [] for iid in config.instrument_ids}
        self._credit_risk_by_date: dict[date, float] = {}
        self._credit_safe_by_date: dict[date, float] = {}

        self._last_seen_week: tuple[int, int] | None = None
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
                self.log.error(f"找不到可交易标的 {iid}")
                self.stop()
                return
            self._instruments[iid] = inst
            self.subscribe_bars(bt)
            self.subscribe_trade_ticks(iid)

        # 外生宏观信号标的只订阅日线，不订阅成交 tick，确保绝不下单
        subscribed_bars = set(self.config.bar_types)
        for iid, bt in zip(self.config.signal_instrument_ids, self.config.signal_bar_types):
            if self.cache.instrument(iid) is None:
                self.log.error(f"找不到宏观信号标的 {iid}")
                self.stop()
                return
            if bt not in subscribed_bars:
                self.subscribe_bars(bt)
                subscribed_bars.add(bt)

    def _local_date(self, ts_ns: int) -> date:
        return pd.Timestamp(ts_ns, unit="ns", tz="UTC").tz_convert(self.config.market_tz).date()

    def on_bar(self, bar: Bar) -> None:
        iid = bar.bar_type.instrument_id
        d = self._local_date(bar.ts_event)
        px = float(bar.close)

        if iid == self._credit_risk_id:
            self._credit_risk_by_date[d] = px
        if iid == self._credit_safe_id:
            self._credit_safe_by_date[d] = px
        if iid not in self._tradable_set:
            return

        self._closes[iid].append(px)
        if bar.ts_event < self.config.trade_start_ns:
            return

        iso = d.isocalendar()
        yw = (iso.year, iso.week)
        if self._last_seen_week != yw:
            self._last_seen_week = yw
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

        weights = compute_credit_defense_weights(
            self._closes,
            self._defensive_id,
            self._credit_risk_by_date,
            self._credit_safe_by_date,
            credit_ma_days=self.config.credit_ma_days,
            trend_days=self.config.trend_days,
            caution_scale=self.config.caution_scale,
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
        self._credit_risk_by_date.clear()
        self._credit_safe_by_date.clear()
        self._last_seen_week = None
        self._signal_pending_date = None
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_ready_after = None
        self._buy_equity_date = None
