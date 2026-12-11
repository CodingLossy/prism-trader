"""策略注册表。新策略在这里登记后，回测和假设检验就能按名字使用它。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from nautilus_trader.model.data import BarType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.strategy import Strategy

from prism_trader.backtest.strategies.all_weather_momentum import AllWeatherMomentum, AllWeatherMomentumConfig
from prism_trader.backtest.strategies.etf_vol_defense import EtfVolDefense, EtfVolDefenseConfig
from prism_trader.backtest.strategies.ma_cross import MaCross, MaCrossConfig
from prism_trader.backtest.strategies.momentum_rotation import MomentumRotation, MomentumRotationConfig
from prism_trader.backtest.strategies.vol_managed_momentum import VolManagedMomentum, VolManagedMomentumConfig


@dataclass(frozen=True)
class StrategySpec:
    name: str
    defaults: dict[str, Any]
    # 根据参数算出需要多少根K线预热指标
    warmup_bars: Callable[[dict[str, Any]], int]
    describe: Callable[[dict[str, Any]], str]
    build: Callable[..., Strategy]
    # "symbol" = 每只股票一个策略实例；"market" = 每个市场（US / HK）一个组合策略实例
    scope: str = "symbol"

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


def _build_momentum_rotation(
    params: dict[str, Any], *, tag: str, instrument_ids: tuple[InstrumentId, ...],
    bar_types: tuple[BarType, ...], market_tz: str, trade_start_ns: int, enter_on_start: bool = False,
) -> Strategy:
    _ = enter_on_start
    return MomentumRotation(MomentumRotationConfig(
        order_id_tag=tag,
        instrument_ids=instrument_ids,
        bar_types=bar_types,
        market_tz=market_tz,
        lookback_days=int(params["lookback_days"]),
        skip_days=int(params["skip_days"]),
        top_n=int(params["top_n"]),
        abs_filter=bool(params["abs_filter"]),
        rebalance_band=float(params["rebalance_band"]),
        trade_start_ns=trade_start_ns,
    ))


def _build_vol_managed_momentum(
    params: dict[str, Any], *, tag: str, instrument_ids: tuple[InstrumentId, ...],
    bar_types: tuple[BarType, ...], market_tz: str, trade_start_ns: int, enter_on_start: bool = False,
) -> Strategy:
    _ = enter_on_start
    return VolManagedMomentum(VolManagedMomentumConfig(
        order_id_tag=tag,
        instrument_ids=instrument_ids,
        bar_types=bar_types,
        market_tz=market_tz,
        lookback_days=int(params["lookback_days"]),
        skip_days=int(params["skip_days"]),
        vol_window=int(params["vol_window"]),
        top_n=int(params["top_n"]),
        buffer_ratio=float(params["buffer_ratio"]),
        target_vol=float(params["target_vol"]),
        abs_filter=bool(params["abs_filter"]),
        rebalance_band=float(params["rebalance_band"]),
        trade_start_ns=trade_start_ns,
    ))


def _build_etf_vol_defense(
    params: dict[str, Any], *, tag: str, instrument_ids: tuple[InstrumentId, ...],
    bar_types: tuple[BarType, ...], market_tz: str, trade_start_ns: int, enter_on_start: bool = False,
) -> Strategy:
    _ = enter_on_start
    return EtfVolDefense(EtfVolDefenseConfig(
        order_id_tag=tag,
        instrument_ids=instrument_ids,
        bar_types=bar_types,
        market_tz=market_tz,
        defensive_symbol=str(params["defensive_symbol"]),
        vol_window=int(params["vol_window"]),
        target_vol=float(params["target_vol"]),
        trend_days=int(params["trend_days"]),
        trend_floor=float(params["trend_floor"]),
        rebalance_band=float(params["rebalance_band"]),
        trade_start_ns=trade_start_ns,
    ))


def _build_all_weather_momentum(
    params: dict[str, Any], *, tag: str, instrument_ids: tuple[InstrumentId, ...],
    bar_types: tuple[BarType, ...], market_tz: str, trade_start_ns: int, enter_on_start: bool = False,
) -> Strategy:
    _ = enter_on_start
    return AllWeatherMomentum(AllWeatherMomentumConfig(
        order_id_tag=tag,
        instrument_ids=instrument_ids,
        bar_types=bar_types,
        market_tz=market_tz,
        defensive_symbol=str(params["defensive_symbol"]),
        lookback_days=int(params["lookback_days"]),
        vol_window=int(params["vol_window"]),
        target_vol=float(params["target_vol"]),
        max_asset_weight=float(params["max_asset_weight"]),
        rebalance_band=float(params["rebalance_band"]),
        trade_start_ns=trade_start_ns,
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
        scope="symbol",
    ),
    "momentum_rotation": StrategySpec(
        name="momentum_rotation",
        defaults={
            "lookback_days": 252,
            "skip_days": 21,
            "top_n": 5,
            "abs_filter": True,
            "rebalance_band": 0.25,
        },
        warmup_bars=lambda p: int(p["lookback_days"]) + 10,
        describe=lambda p: (
            f"月度动量轮动 {p['lookback_days']}-{p['skip_days']}日 Top{p['top_n']}"
            + ("（含绝对动量防守）" if p.get("abs_filter", True) else "")
        ),
        build=_build_momentum_rotation,
        scope="market",
    ),
    "vol_managed_momentum": StrategySpec(
        name="vol_managed_momentum",
        defaults={
            "lookback_days": 252,
            "skip_days": 21,
            "vol_window": 60,
            "top_n": 10,
            "buffer_ratio": 1.5,
            "target_vol": 0.15,
            "abs_filter": True,
            "rebalance_band": 0.25,
        },
        warmup_bars=lambda p: max(int(p["lookback_days"]), int(p["vol_window"])) + 10,
        describe=lambda p: (
            f"波动率目标风险动量 {p['lookback_days']}-{p['skip_days']}日 Top{p['top_n']} "
            f"目标波动 {float(p['target_vol']):.0%}"
        ),
        build=_build_vol_managed_momentum,
        scope="market",
    ),
    "etf_vol_defense": StrategySpec(
        name="etf_vol_defense",
        defaults={
            "defensive_symbol": "SHV.US",
            "vol_window": 20,
            "target_vol": 0.15,
            "trend_days": 0,
            "trend_floor": 0.25,
            "rebalance_band": 0.05,
        },
        warmup_bars=lambda p: max(int(p["vol_window"]), int(p["trend_days"])) + 10,
        describe=lambda p: (
            f"宽基ETF波动率管理 目标波动 {float(p['target_vol']):.0%}（窗口 {p['vol_window']}日）"
            + (f" + {p['trend_days']}日趋势衰减" if int(p["trend_days"]) > 0 else "")
            + f" / 防守 {p['defensive_symbol']}"
        ),
        build=_build_etf_vol_defense,
        scope="market",
    ),
    "all_weather_momentum": StrategySpec(
        name="all_weather_momentum",
        defaults={
            "defensive_symbol": "SHV.US",
            "lookback_days": 189,
            "vol_window": 60,
            "target_vol": 0.10,
            "max_asset_weight": 0.50,
            "rebalance_band": 0.05,
        },
        warmup_bars=lambda p: max(int(p["lookback_days"]), int(p["vol_window"])) + 10,
        describe=lambda p: (
            f"跨资产全天候动量 {p['lookback_days']}日超额动量 目标波动 {float(p['target_vol']):.0%}"
            f" / 防守 {p['defensive_symbol']}"
        ),
        build=_build_all_weather_momentum,
        scope="market",
    ),
}


def get_strategy(name: str) -> StrategySpec:
    if name not in STRATEGIES:
        raise KeyError(f"没有策略 {name!r}，可选: {', '.join(STRATEGIES)}")
    return STRATEGIES[name]
