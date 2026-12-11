"""月度波动率目标 + 风险调整动量轮动策略（市场级组合策略，只做多）。

针对 H004（原始涨幅 Top 5 无缓冲轮动）暴露出的三个结构性问题进行改进：

1. **风险调整动量排序**：用 ``动量收益 / 近期年化波动率`` 代替原始涨幅排序，
   惩罚高波动高贝塔标的，优先选择走势平稳的强势股。
2. **排名缓冲区（滞回机制）**：已持仓标的只要排名仍在前 ``round(top_n * buffer_ratio)``
   且自身动量为正就继续保留，避免卡在临界名次反复换仓、降低港股印花税损耗。
3. **波动率倒数加权 + 组合目标波动率控仓**：
   - 入选标的按 ``1 / vol_i`` 分配权重（单只上限 ``1.5 / top_n``），避免高波动个股主导组合风险；
   - 按目标篮子最近 ``vol_window`` 日的年化实现波动率动态缩放总仓位
     ``gross = min(invest_ratio, target_vol / port_vol)``：平稳牛市满仓，高波动熊市自动平滑降仓。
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

_MAX_STALE_CALENDAR_DAYS = 7
_TRADING_DAYS = 252.0


class VolManagedMomentumConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    lookback_days: int = 252
    skip_days: int = 21
    vol_window: int = 60
    top_n: int = 10
    buffer_ratio: float = 1.5
    target_vol: float = 0.15
    abs_filter: bool = True
    rebalance_band: float = 0.25
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_target_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    last_dates: dict[InstrumentId, date],
    held_ids: set[InstrumentId],
    signal_day: date,
    *,
    lookback_days: int,
    skip_days: int,
    vol_window: int,
    top_n: int,
    buffer_ratio: float,
    target_vol: float,
    abs_filter: bool,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：根据截至 signal_day 的已收盘价格计算每只入选标的的目标仓位权重。"""
    min_len = max(lookback_days + 1, vol_window + 1)
    scored: list[tuple[float, str, InstrumentId, float, float, np.ndarray]] = []
    for iid, closes in closes_by_id.items():
        last_d = last_dates.get(iid)
        if last_d is None or (signal_day - last_d).days > _MAX_STALE_CALENDAR_DAYS:
            continue
        if len(closes) < min_len:
            continue
        p_end = closes[-1 - skip_days]
        p_start = closes[-1 - lookback_days]
        if p_start <= 0 or p_end <= 0:
            continue
        tail = np.asarray(closes[-(vol_window + 1):], dtype=float)
        if np.any(tail <= 0):
            continue
        rets = np.diff(tail) / tail[:-1]
        vol = float(np.std(rets, ddof=1) * np.sqrt(_TRADING_DAYS))
        if not np.isfinite(vol) or vol <= 1e-6:
            continue
        mom = p_end / p_start - 1.0
        score = mom / vol
        scored.append((score, str(iid), iid, mom, vol, rets))

    if not scored:
        return {}

    scored.sort(key=lambda x: (-x[0], x[1]))
    exit_rank = max(top_n, int(round(top_n * buffer_ratio)))

    # 1. 保留区：已持仓且排名仍在 exit_rank 以内、且通过绝对动量过滤
    selected: list[tuple[InstrumentId, float, np.ndarray]] = []
    selected_set: set[InstrumentId] = set()
    for rank, (_, _, iid, mom, vol, rets) in enumerate(scored, 1):
        if rank > exit_rank:
            break
        if iid in held_ids and (not abs_filter or mom > 0.0):
            selected.append((iid, vol, rets))
            selected_set.add(iid)
            if len(selected) >= top_n:
                break

    # 2. 新入选：按风险调整动量排名补足至 top_n
    if len(selected) < top_n:
        for _, _, iid, mom, vol, rets in scored:
            if iid in selected_set:
                continue
            if abs_filter and mom <= 0.0:
                continue
            selected.append((iid, vol, rets))
            selected_set.add(iid)
            if len(selected) >= top_n:
                break

    if not selected:
        return {}

    # 3. 波动率倒数加权（带单只上限 1.5 / top_n，未满额部分留作现金）
    fill_ratio = len(selected) / float(top_n)
    inv_vols = np.array([1.0 / vol for _, vol, _ in selected], dtype=float)
    w_norm = inv_vols / inv_vols.sum()

    # 单只权重上限（按满额仓位口径为 1.5 / top_n，映射到 w_norm 上限为 1.5 / len(selected)）
    cap = min(1.0, 1.5 / len(selected))
    for _ in range(5):
        over = w_norm > cap + 1e-12
        if not np.any(over):
            break
        excess = float((w_norm[over] - cap).sum())
        w_norm[over] = cap
        under = ~over
        if np.any(under) and w_norm[under].sum() > 0:
            w_norm[under] += excess * (w_norm[under] / w_norm[under].sum())
        else:
            break

    # 4. 组合目标波动率缩放：按入选篮子过去 vol_window 日实现波动率计算
    ret_mat = np.vstack([rets for _, _, rets in selected])
    basket_rets = w_norm @ ret_mat
    basket_vol = float(np.std(basket_rets, ddof=1) * np.sqrt(_TRADING_DAYS))
    port_vol = fill_ratio * basket_vol
    vol_scale = min(1.0, target_vol / port_vol) if (target_vol > 0 and np.isfinite(port_vol) and port_vol > 1e-6) else 1.0

    gross = invest_ratio * fill_ratio * vol_scale
    return {iid: float(gross * w) for (iid, _, _), w in zip(selected, w_norm)}


class VolManagedMomentum(Strategy):
    def __init__(self, config: VolManagedMomentumConfig) -> None:
        if config.lookback_days <= config.skip_days or config.skip_days < 0:
            raise ValueError("必须满足 lookback_days > skip_days >= 0")
        if config.vol_window < 5:
            raise ValueError("vol_window 必须 >= 5")
        if config.top_n < 1:
            raise ValueError("top_n 必须 >= 1")
        if config.buffer_ratio < 1.0:
            raise ValueError("buffer_ratio 必须 >= 1.0")
        if config.target_vol <= 0:
            raise ValueError("target_vol 必须 > 0")
        if len(config.instrument_ids) != len(config.bar_types):
            raise ValueError("instrument_ids 与 bar_types 长度必须一致")
        super().__init__(config)

        self._closes: dict[InstrumentId, list[float]] = {iid: [] for iid in config.instrument_ids}
        self._last_bar_date: dict[InstrumentId, date] = {}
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
        self._last_bar_date[iid] = d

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

        held_ids = {iid for iid in self.config.instrument_ids if int(self.portfolio.net_position(iid)) > 0}
        weights = compute_target_weights(
            self._closes,
            self._last_bar_date,
            held_ids,
            signal_day,
            lookback_days=self.config.lookback_days,
            skip_days=self.config.skip_days,
            vol_window=self.config.vol_window,
            top_n=self.config.top_n,
            buffer_ratio=self.config.buffer_ratio,
            target_vol=self.config.target_vol,
            abs_filter=self.config.abs_filter,
            invest_ratio=self.config.invest_ratio,
        )

        _, equity = self._market_equity()
        band = self.config.rebalance_band

        for iid in self.config.instrument_ids:
            cur_qty = int(self.portfolio.net_position(iid))
            last_px = self._closes[iid][-1] if self._closes[iid] else 0.0
            cur_val = cur_qty * last_px
            w = weights.get(iid, 0.0)
            target_val = equity * w

            if w <= 0.0:
                if cur_qty > 0:
                    self._pending_sells[iid] = None
            elif cur_qty == 0:
                self._buy_weights[iid] = w
            elif cur_val > target_val * (1.0 + band) and last_px > 0:
                inst = self._instruments[iid]
                lot = int(inst.lot_size)
                sell_qty = int((cur_val - target_val) // (last_px * lot)) * lot
                if sell_qty >= cur_qty:
                    self._pending_sells[iid] = None
                elif sell_qty > 0:
                    self._pending_sells[iid] = sell_qty
            elif cur_val < target_val * (1.0 - band):
                self._buy_weights[iid] = w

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
        self._last_bar_date.clear()
        self._last_seen_month = None
        self._signal_pending_date = None
        self._pending_sells.clear()
        self._buy_weights.clear()
        self._buy_ready_after = None
        self._buy_equity_date = None
