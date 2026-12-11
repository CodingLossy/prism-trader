"""美联储官方高收益债期权调整利差（FRED BAMLH0A0HYM2）+ 周频股票趋势双确认防守策略。

直接针对 H009 样本外复盘定位出的“HYG/IEF 久期错配”根因进行对照检验：
1. 用美联储圣路易斯分行官方发布的 ICE BofA 美国高收益债期权调整利差（``BAMLH0A0HYM2``，
   已剔除国债久期影响）替代 ``HYG/IEF``；利差低于其移动均值代表信用环境偏松（风险偏好），
   利差高于均值代表信用利差走阔（信用承压）。
2. 硬性执行 ``T+1`` 发布滞后约束：任意交易日 ``d`` 收盘计算信号时，只允许读取 ``obs_date < d``
   的官方观测值，从结构上杜绝使用次日才公布的 FRED 观测值。
3. 每周第一个交易日收盘后结合信用利差方向与宽基股票趋势做双确认：双向上满仓股票、
   单项走弱降至 ``caution_scale``（默认 50%）半仓、双走弱全部转入短期美债 ``SHV.US`` 生息。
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


class MacroOasDefenseConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    defensive_symbol: str = "SHV.US"
    oas_series_id: str = "BAMLH0A0HYM2"
    oas_dates: tuple[str, ...] = ()
    oas_values: tuple[float, ...] = ()
    oas_ma_days: int = 50
    trend_days: int = 150
    caution_scale: float = 0.5
    rebalance_band: float = 0.05
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_macro_oas_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    defensive_id: InstrumentId | None,
    oas_series: list[tuple[date, float]],
    as_of_date: date,
    *,
    oas_ma_days: int,
    trend_days: int,
    caution_scale: float,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：严格按 ``obs_date < as_of_date``（T+1 发布滞后）读取官方 HY OAS 并计算目标权重。"""
    risk_ids = [iid for iid in closes_by_id if iid != defensive_id]
    if not risk_ids:
        return {}

    ready_risk = [iid for iid in risk_ids if len(closes_by_id[iid]) >= trend_days]
    if not ready_risk:
        return {}

    # 严格排除 obs_date >= as_of_date，确保绝不使用尚未公布的当日/未来 FRED 观测值
    lagged_oas = [val for d, val in oas_series if d < as_of_date]
    if len(lagged_oas) < oas_ma_days:
        return {}

    recent_oas = lagged_oas[-oas_ma_days:]
    oas_ma = sum(recent_oas) / len(recent_oas)
    # 利差收窄（低于均值）为信用风险偏好，利差走阔（高于等于均值）为信用承压
    credit_risk_on = recent_oas[-1] < oas_ma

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


class MacroOasDefense(Strategy):
    def __init__(self, config: MacroOasDefenseConfig) -> None:
        if config.oas_ma_days < 10:
            raise ValueError("oas_ma_days 必须 >= 10")
        if config.trend_days < 20:
            raise ValueError("trend_days 必须 >= 20")
        if not (0.0 <= config.caution_scale <= 1.0):
            raise ValueError("caution_scale 必须在 [0, 1] 之间")
        if len(config.instrument_ids) != len(config.bar_types):
            raise ValueError("instrument_ids 与 bar_types 长度必须一致")
        if len(config.oas_dates) != len(config.oas_values):
            raise ValueError("oas_dates 与 oas_values 长度必须一致")
        super().__init__(config)

        self._defensive_id: InstrumentId | None = None
        for iid in config.instrument_ids:
            if str(iid) == config.defensive_symbol:
                self._defensive_id = iid
                break

        self._oas_series: list[tuple[date, float]] = sorted(
            ((date.fromisoformat(d), float(v)) for d, v in zip(config.oas_dates, config.oas_values)),
            key=lambda x: x[0],
        )
        self._closes: dict[InstrumentId, list[float]] = {iid: [] for iid in config.instrument_ids}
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
            signal_day = self._signal_pending_date
            self._signal_pending_date = None
            self._build_rebalance_plan(signal_day, today)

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

    def _build_rebalance_plan(self, signal_day: date, exec_day: date) -> None:
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_equity_date = None

        weights = compute_macro_oas_weights(
            self._closes,
            self._defensive_id,
            self._oas_series,
            signal_day,
            oas_ma_days=self.config.oas_ma_days,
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
        self._last_seen_week = None
        self._signal_pending_date = None
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_ready_after = None
        self._buy_equity_date = None
