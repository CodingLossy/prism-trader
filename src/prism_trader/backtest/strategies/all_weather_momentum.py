"""跨资产月度风险平价 + 超额动量防守策略（市场级多资产策略，只做多）。

针对单资产股票策略在股债双杀或高利率通胀周期难以兼顾回撤与收益的问题，结合三类低相关风险资产
（股票 SPY/QQQ、黄金 GLD、中期美债 IEF）与无风险防守资产（短期美债 SHV）：

1. **超额动量过滤（相对短债 SHV）**：每月第一个交易日收盘后，计算每只风险资产过去 ``lookback_days``
   的累计收益率，仅保留跑赢同期 ``SHV.US`` 收益的风险资产（高利率环境下自动淘汰跑不赢现金的弱势资产）。
2. **风险平价（波动率倒数加权）**：对通过过滤的风险资产按过去 ``vol_window`` 日年化波动率倒数
   （``1 / vol_i``）分配基础权重。
3. **目标波动率控仓 + 单一资产上限**：
   - 计算入选风险篮子过去 ``vol_window`` 日的年化实现波动率 ``basket_vol``，按
     ``risk_gross = min(invest_ratio, target_vol / basket_vol)`` 平滑缩放风险资产总仓位；
   - 单只风险资产权重封顶于 ``max_asset_weight``（默认 50%），防止只有 1 只低波资产入选时过度集中；
   - 全部未分配给风险资产的资金自动配置到 ``SHV.US`` 赚取短债利息。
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


class AllWeatherMomentumConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    defensive_symbol: str = "SHV.US"
    lookback_days: int = 189
    vol_window: int = 60
    target_vol: float = 0.10
    max_asset_weight: float = 0.50
    rebalance_band: float = 0.05
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_all_weather_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    defensive_id: InstrumentId | None,
    *,
    lookback_days: int,
    vol_window: int,
    target_vol: float,
    max_asset_weight: float,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：根据已收盘价格计算跨资产风险平价 + 超额动量防守的目标权重。"""
    risk_ids = [iid for iid in closes_by_id if iid != defensive_id]
    if not risk_ids:
        return {}

    min_len = max(lookback_days + 1, vol_window + 1)

    # 基准门槛：若存在防守资产且数据就绪，要求风险资产跑赢同期短债 SHV；否则要求绝对收益 > 0
    hurdle = 0.0
    if defensive_id is not None:
        def_closes = closes_by_id.get(defensive_id) or []
        if len(def_closes) >= lookback_days + 1 and def_closes[-1 - lookback_days] > 0:
            hurdle = def_closes[-1] / def_closes[-1 - lookback_days] - 1.0

    passing: list[tuple[InstrumentId, float, np.ndarray]] = []
    any_ready = False
    for iid in risk_ids:
        closes = closes_by_id[iid]
        if len(closes) < min_len:
            continue
        any_ready = True
        p0, p1 = closes[-1 - lookback_days], closes[-1]
        if p0 <= 0 or p1 <= 0:
            continue
        mom = p1 / p0 - 1.0
        if mom <= hurdle:
            continue
        tail = np.asarray(closes[-(vol_window + 1):], dtype=float)
        if np.any(tail <= 0):
            continue
        rets = np.diff(tail) / tail[:-1]
        vol = float(np.std(rets, ddof=1) * np.sqrt(_TRADING_DAYS))
        if not np.isfinite(vol) or vol <= 1e-6:
            continue
        passing.append((iid, vol, rets))

    if not any_ready:
        return {}

    weights: dict[InstrumentId, float] = {}
    total_risk_w = 0.0

    if passing:
        inv_vols = np.array([1.0 / vol for _, vol, _ in passing], dtype=float)
        w_norm = inv_vols / inv_vols.sum()

        ret_mat = np.vstack([rets for _, _, rets in passing])
        basket_rets = w_norm @ ret_mat
        basket_vol = float(np.std(basket_rets, ddof=1) * np.sqrt(_TRADING_DAYS))
        risk_gross = (
            min(invest_ratio, target_vol / basket_vol)
            if (target_vol > 0 and np.isfinite(basket_vol) and basket_vol > 1e-6)
            else invest_ratio
        )

        # 在单资产上限 max_asset_weight 下按水桶重分配（若 N * max_asset_weight < risk_gross，多余仓位自然留给短债）
        raw_w = risk_gross * w_norm
        cap = min(max_asset_weight, invest_ratio)
        for _ in range(5):
            over = raw_w > cap + 1e-12
            if not np.any(over):
                break
            excess = float((raw_w[over] - cap).sum())
            raw_w[over] = cap
            under = ~over
            if np.any(under):
                room = np.maximum(0.0, cap - raw_w[under])
                if room.sum() <= 1e-12:
                    break
                if excess >= room.sum():
                    raw_w[under] = cap
                    break
                # 按剩余未满仓标的的相对比例分配多余预算
                raw_w[under] += excess * (raw_w[under] / raw_w[under].sum())
            else:
                break
        raw_w = np.minimum(raw_w, cap)

        for (iid, _, _), w in zip(passing, raw_w):
            if w > 1e-6:
                weights[iid] = float(w)
                total_risk_w += float(w)

    if defensive_id is not None and closes_by_id.get(defensive_id):
        def_w = max(0.0, invest_ratio - total_risk_w)
        if def_w > 1e-6:
            weights[defensive_id] = def_w

    return weights


class AllWeatherMomentum(Strategy):
    def __init__(self, config: AllWeatherMomentumConfig) -> None:
        if config.lookback_days < 5:
            raise ValueError("lookback_days 必须 >= 5")
        if config.vol_window < 5:
            raise ValueError("vol_window 必须 >= 5")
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

        weights = compute_all_weather_weights(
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
