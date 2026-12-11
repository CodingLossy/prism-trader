"""低波动防守 + 独立风险桶趋势过滤策略（low_vol_defense，市场级组合策略，只做多）。

经济学逻辑（Blitz & van Vliet 2007；Baker, Bradley & Wurgler 2011）：
1. **低波动率排序（天然降换手）**：每月第一个交易日收盘后，按过去 ``vol_window`` 日年化实现波动率
   从低到高排序，优先选择走势平稳、现金流稳健的大盘蓝筹（如港股电信、公用事业、银行、能源等），
   避开高贝塔板块剧烈回撤；同时波动率排名变化远慢于动量排名，显著压低港股 0.26% 双边印花税损耗。
2. **排名滞回缓冲区**：已持仓标的只要波动率排名仍在前 ``round(top_n * buffer_ratio)`` 以内就保留
   其篮子名额，防止卡在临界名次反复换仓。
3. **独立风险桶（Fixed-Sleeve）趋势防守**：
   - 先在入选的 ``top_n`` 只低波篮子内部按波动率倒数（``1 / vol_i``，单只上限 ``1.5 / top_n``）
     分配总计 ``invest_ratio``（98%）的风险预算；
   - 若开启 ``trend_days > 0``，再对每只入选标的独立检查收盘价是否高于其 ``trend_days`` 日均线：
     跌破趋势的标的直接把自身风险桶清零并保留现金，绝不把空出的预算转嫁给其余标的，实现熊市自动平滑降仓。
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


class LowVolDefenseConfig(StrategyConfig, frozen=True):
    instrument_ids: tuple[InstrumentId, ...]
    bar_types: tuple[BarType, ...]
    market_tz: str
    vol_window: int = 252
    top_n: int = 10
    buffer_ratio: float = 1.5
    trend_days: int = 150
    rebalance_band: float = 0.20
    invest_ratio: float = 0.98
    trade_start_ns: int = 0


def compute_low_vol_defense_weights(
    closes_by_id: dict[InstrumentId, list[float]],
    last_dates: dict[InstrumentId, date],
    held_ids: set[InstrumentId],
    signal_day: date,
    *,
    vol_window: int,
    top_n: int,
    buffer_ratio: float,
    trend_days: int,
    invest_ratio: float,
) -> dict[InstrumentId, float]:
    """纯函数：按最低实现波动率选篮、波动率倒数定桶、再逐只执行独立趋势防守。"""
    min_len = max(vol_window + 1, trend_days if trend_days > 0 else 0)
    ranked: list[tuple[float, str, InstrumentId, bool]] = []

    for iid, closes in closes_by_id.items():
        last_d = last_dates.get(iid)
        if last_d is None or (signal_day - last_d).days > _MAX_STALE_CALENDAR_DAYS:
            continue
        if len(closes) < min_len:
            continue
        tail = np.asarray(closes[-(vol_window + 1):], dtype=float)
        if np.any(tail <= 0):
            continue
        rets = np.diff(tail) / tail[:-1]
        vol = float(np.std(rets, ddof=1) * np.sqrt(_TRADING_DAYS))
        if not np.isfinite(vol) or vol <= 1e-6:
            continue

        trend_ok = True
        if trend_days > 0:
            sma = float(np.mean(closes[-trend_days:]))
            trend_ok = bool(closes[-1] > sma)

        ranked.append((vol, str(iid), iid, trend_ok))

    if not ranked:
        return {}

    # 按实现波动率从低到高排序（稳定排序键：vol 升序，其次代码字典序）
    ranked.sort(key=lambda x: (x[0], x[1]))
    exit_rank = max(top_n, int(round(top_n * buffer_ratio)))

    # 1. 保留区：已持仓且波动率排名仍在 exit_rank 以内的标的优先保留篮子席位
    basket: list[tuple[InstrumentId, float, bool]] = []
    basket_set: set[InstrumentId] = set()
    for rank, (vol, _, iid, trend_ok) in enumerate(ranked, 1):
        if rank > exit_rank:
            break
        if iid in held_ids:
            basket.append((iid, vol, trend_ok))
            basket_set.add(iid)
            if len(basket) >= top_n:
                break

    # 2. 新入选：按波动率从低到高补足至 top_n 个低波席位
    if len(basket) < top_n:
        for vol, _, iid, trend_ok in ranked:
            if iid in basket_set:
                continue
            basket.append((iid, vol, trend_ok))
            basket_set.add(iid)
            if len(basket) >= top_n:
                break

    if not basket:
        return {}

    # 3. 篮子内部按波动率倒数预分配独立风险桶（单只上限 1.5 / top_n）
    fill_ratio = len(basket) / float(top_n)
    inv_vols = np.array([1.0 / vol for _, vol, _ in basket], dtype=float)
    w_norm = inv_vols / inv_vols.sum()

    cap = min(1.0, 1.5 / len(basket))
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

    gross = invest_ratio * fill_ratio
    # 4. 独立风险桶趋势防守：仅保留高于长期均线的低波席位，跌破均线的席位直接转为现金
    out: dict[InstrumentId, float] = {}
    for (iid, _, trend_ok), w in zip(basket, w_norm):
        if trend_ok and gross * float(w) > 1e-6:
            out[iid] = float(gross * w)
    return out


class LowVolDefense(Strategy):
    def __init__(self, config: LowVolDefenseConfig) -> None:
        if config.vol_window < 20:
            raise ValueError("vol_window 必须 >= 20")
        if config.top_n < 1:
            raise ValueError("top_n 必须 >= 1")
        if config.buffer_ratio < 1.0:
            raise ValueError("buffer_ratio 必须 >= 1.0")
        if config.trend_days < 0:
            raise ValueError("trend_days 必须 >= 0")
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
        weights = compute_low_vol_defense_weights(
            self._closes,
            self._last_bar_date,
            held_ids,
            signal_day,
            vol_window=self.config.vol_window,
            top_n=self.config.top_n,
            buffer_ratio=self.config.buffer_ratio,
            trend_days=self.config.trend_days,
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
        self._buy_equity = 0.0
