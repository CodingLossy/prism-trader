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
