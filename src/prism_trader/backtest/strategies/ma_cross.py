"""示例策略：双均线交叉，只做多。

这是用来**跑通流程**的示例，不是推荐的赚钱策略。
均线交叉在大多数市场上扣掉交易成本后都很难跑赢买入持有。

规则：
- 快线上穿慢线，且没有持仓 -> 用固定金额买入（按整手取整）
- 快线下穿慢线，且有持仓   -> 全部卖出

信号在收盘后算出，订单在**下一个交易日开盘**提交，按开盘价成交。
"""

from __future__ import annotations

from decimal import Decimal

from nautilus_trader.config import StrategyConfig
from nautilus_trader.indicators import SimpleMovingAverage
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy


class MaCrossConfig(StrategyConfig, frozen=True):
    instrument_id: InstrumentId
    bar_type: BarType
    fast_period: int = 20
    slow_period: int = 60
    # 每次开仓的目标金额（股票自身的计价货币：美股是美元，港股是港币）
    trade_notional: Decimal = Decimal("10000")
    # 这个时刻（UTC 纳秒）之前只计算指标、不交易，用于样本外检验前的指标预热
    trade_start_ns: int = 0
    # 开始交易时如果已经处于"应持有"状态，直接按下一个开盘买入，而不是等下一次金叉。
    # 模拟盘就是这么做的；对账时用这个选项让回测和模拟盘口径一致。样本外检验不用它。
    enter_on_start: bool = False


class MaCross(Strategy):
    def __init__(self, config: MaCrossConfig) -> None:
        if config.fast_period >= config.slow_period:
            raise ValueError("fast_period 必须小于 slow_period")
        super().__init__(config)
        self.fast = SimpleMovingAverage(config.fast_period)
        self.slow = SimpleMovingAverage(config.slow_period)
        self._prev_fast_above: bool | None = None
        self._pending: OrderSide | None = None  # 等下一个开盘执行的信号
        self._pending_bar_ns = 0  # 产生这个信号的K线收盘时间
        self._start_checked = False

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"找不到 {self.config.instrument_id}")
            self.stop()
            return
        self.register_indicator_for_bars(self.config.bar_type, self.fast)
        self.register_indicator_for_bars(self.config.bar_type, self.slow)
        self.subscribe_bars(self.config.bar_type)
        self.subscribe_trade_ticks(self.config.instrument_id)

    def on_bar(self, bar: Bar) -> None:
        if not (self.fast.initialized and self.slow.initialized):
            return
        fast_above = self.fast.value > self.slow.value
        crossed_up = self._prev_fast_above is False and fast_above
        crossed_down = self._prev_fast_above is True and not fast_above
        self._prev_fast_above = fast_above

        flat = self.portfolio.is_flat(self.config.instrument_id)
        self._pending_bar_ns = bar.ts_event
        if (self.config.enter_on_start and not self._start_checked
                and bar.ts_event >= self.config.trade_start_ns):
            self._start_checked = True
            if fast_above and flat:
                self._pending = OrderSide.BUY
                return
        if crossed_up and flat:
            self._pending = OrderSide.BUY
        elif crossed_down and not flat:
            self._pending = OrderSide.SELL

    def on_trade_tick(self, tick: TradeTick) -> None:
        # 开盘成交价：执行上一个收盘时留下的信号
        side, self._pending = self._pending, None
        if tick.ts_event < self.config.trade_start_ns:
            return  # 还在预热期
        if self.config.enter_on_start and self._pending_bar_ns < self.config.trade_start_ns:
            return  # 对账口径：开始日之前的K线产生的信号，模拟盘没见过，不执行
        if side == OrderSide.BUY and self.portfolio.is_flat(self.config.instrument_id):
            qty = self._lots_for_notional(float(tick.price))
            if qty > 0:
                self._market(OrderSide.BUY, qty)
        elif side == OrderSide.SELL and not self.portfolio.is_flat(self.config.instrument_id):
            self.close_all_positions(self.config.instrument_id)

    def _lots_for_notional(self, price: float) -> int:
        """目标金额和可用现金取小，按整手向下取整。

        只看目标金额不够：之前亏过钱的话，现金可能已经不够目标金额，
        硬买会让账户变成负数。
        """
        account = self.portfolio.account(self.config.instrument_id.venue)
        free = float(account.balance_free(self.instrument.quote_currency).as_double())
        fee_rate = float(self.instrument.taker_fee)
        budget = min(float(self.config.trade_notional), free / (1 + fee_rate) * 0.995)
        lot = int(self.instrument.lot_size)
        lots = int(budget // (price * lot))
        return max(lots, 0) * lot

    def _market(self, side: OrderSide, qty: int) -> None:
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=Quantity.from_int(qty),
            time_in_force=TimeInForce.DAY,
        )
        self.submit_order(order)

    def on_stop(self) -> None:
        self.close_all_positions(self.config.instrument_id)

    def on_reset(self) -> None:
        self.fast.reset()
        self.slow.reset()
        self._prev_fast_above = None
        self._pending = None
        self._start_checked = False
