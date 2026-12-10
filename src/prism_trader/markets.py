"""市场定义：美股 (US) 和港股 (HK)。

股票代码统一使用长桥格式 ``<ticker>.<market>``，例如 ``AAPL.US``、``700.HK``。

日线的时间戳统一记在**该市场当日收盘时刻**（转成 UTC）。
这是防未来函数的关键：如果把日线记在当天 00:00，
回测引擎会在开盘前就"看到"当天收盘价。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd


@dataclass(frozen=True)
class Market:
    code: str  # 长桥代码后缀，也用作 Nautilus 的 Venue
    currency: str
    tz: ZoneInfo
    open_time: time  # 常规交易时段开盘时间（当地时间）
    close_time: time  # 常规交易时段收盘时间（当地时间）
    price_precision: int
    price_increment: str
    default_lot_size: int


US = Market(
    code="US",
    currency="USD",
    tz=ZoneInfo("America/New_York"),
    open_time=time(9, 30),
    close_time=time(16, 0),
    price_precision=2,
    price_increment="0.01",
    default_lot_size=1,
)

# 港股价位表随价格变化（0.001 ~ 5），这里用最细的 0.001 以覆盖所有价位
HK = Market(
    code="HK",
    currency="HKD",
    tz=ZoneInfo("Asia/Hong_Kong"),
    open_time=time(9, 30),
    close_time=time(16, 0),
    price_precision=3,
    price_increment="0.001",
    default_lot_size=100,
)

MARKETS: dict[str, Market] = {m.code: m for m in (US, HK)}


def split_symbol(symbol: str) -> tuple[str, Market]:
    """``"700.HK"`` -> ``("700", HK)``。不支持的市场直接报错。"""
    ticker, sep, suffix = symbol.strip().rpartition(".")
    if not sep or not ticker:
        raise ValueError(f"股票代码格式应为 <ticker>.<market>，收到: {symbol!r}")
    market = MARKETS.get(suffix.upper())
    if market is None:
        raise ValueError(f"暂不支持的市场 {suffix!r}（目前只支持 US、HK）: {symbol!r}")
    return ticker.upper(), market


def close_timestamp(trade_date: date, market: Market) -> pd.Timestamp:
    """某个交易日的收盘时刻（UTC）。"""
    local = datetime.combine(trade_date, market.close_time, tzinfo=market.tz)
    return pd.Timestamp(local).tz_convert("UTC")


def open_timestamp(trade_date: date, market: Market) -> pd.Timestamp:
    """某个交易日的开盘时刻（UTC）。"""
    local = datetime.combine(trade_date, market.open_time, tzinfo=market.tz)
    return pd.Timestamp(local).tz_convert("UTC")


def trade_date_of(ts_close: pd.Timestamp, market: Market) -> date:
    """由收盘时刻（UTC）反推交易日。"""
    return pd.Timestamp(ts_close).tz_convert(market.tz).date()


# 港交所价位表（2023 年起的标准表）：(价格上限, 最小变动价位)
_HK_TICKS = [
    (0.25, 0.001), (0.50, 0.005), (10.0, 0.01), (20.0, 0.02), (100.0, 0.05),
    (200.0, 0.1), (500.0, 0.2), (1000.0, 0.5), (2000.0, 1.0), (5000.0, 2.0), (float("inf"), 5.0),
]


def tick_size(price: float, market: Market) -> float:
    if market.code == "HK":
        for upper, tick in _HK_TICKS:
            if price <= upper:
                return tick
    return 0.01 if price >= 1 else 0.0001


def round_to_tick(price: float, market: Market, *, up: bool) -> float:
    """把价格对齐到合法价位。up=True 向上取，False 向下取。"""
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

    tick = Decimal(str(tick_size(price, market)))
    steps = (Decimal(str(price)) / tick).quantize(Decimal(1), rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return float(steps * tick)
