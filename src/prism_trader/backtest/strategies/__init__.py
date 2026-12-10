"""策略注册表。新策略在这里登记后，回测和假设检验就能按名字使用它。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from nautilus_trader.model.data import BarType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.strategy import Strategy

from prism_trader.backtest.strategies.ma_cross import MaCross, MaCrossConfig


@dataclass(frozen=True)
class StrategySpec:
    name: str
    defaults: dict[str, Any]
    # 根据参数算出需要多少根K线预热指标
    warmup_bars: Callable[[dict[str, Any]], int]
    describe: Callable[[dict[str, Any]], str]
    build: Callable[..., Strategy]

    def resolve(self, params: dict[str, Any] | None) -> dict[str, Any]:
        merged = {**self.defaults, **(params or {})}
        unknown = set(merged) - set(self.defaults)
        if unknown:
            raise ValueError(f"策略 {self.name} 不认识这些参数: {', '.join(sorted(unknown))}")
        return merged


def _build_ma_cross(
    params: dict[str, Any], *, tag: str, instrument_id: InstrumentId, bar_type: BarType,
    trade_notional: Decimal, trade_start_ns: int, enter_on_start: bool = False,
) -> Strategy:
    return MaCross(MaCrossConfig(
        order_id_tag=tag,
        instrument_id=instrument_id,
        bar_type=bar_type,
        fast_period=int(params["fast_period"]),
        slow_period=int(params["slow_period"]),
        trade_notional=trade_notional,
        trade_start_ns=trade_start_ns,
        enter_on_start=enter_on_start,
    ))


STRATEGIES: dict[str, StrategySpec] = {
    "ma_cross": StrategySpec(
        name="ma_cross",
        defaults={"fast_period": 20, "slow_period": 60},
        warmup_bars=lambda p: int(p["slow_period"]) + 5,
        # fast_period=1 时快线就是收盘价本身，等价于"价格在 N 日均线上方才持有"的趋势过滤
        describe=lambda p: (f"价格/{p['slow_period']}日均线趋势过滤" if int(p["fast_period"]) == 1
                            else f"均线 {p['fast_period']}/{p['slow_period']}"),
        build=_build_ma_cross,
    ),
}


def get_strategy(name: str) -> StrategySpec:
    if name not in STRATEGIES:
        raise KeyError(f"没有策略 {name!r}，可选: {', '.join(STRATEGIES)}")
    return STRATEGIES[name]
