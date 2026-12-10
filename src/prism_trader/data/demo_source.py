"""演示数据：用随机游走生成的**假行情**。

只用于在没有长桥账户凭证时跑通流程、跑测试。
入库时 source 标记为 ``demo``，回测报告也会提示数据是合成的。
不要拿它的回测结果做任何判断。
"""

from __future__ import annotations

import zlib
from datetime import date

import numpy as np
import pandas as pd

from prism_trader.markets import split_symbol

# 演示用的起始价格，大致贴近真实价位，便于手数和资金计算看起来合理
_START_PRICES = {"US": 150.0, "HK": 80.0}


def demo_daily_bars(symbol: str, start: date, end: date, seed: int | None = None) -> pd.DataFrame:
    _, market = split_symbol(symbol)
    # 用 crc32 而不是 hash()：hash() 每次启动都会变，结果就不可复现了
    rng = np.random.default_rng(seed if seed is not None else zlib.crc32(symbol.encode()))

    days = pd.bdate_range(start, end)  # 只取工作日，忽略节假日
    n = len(days)
    if n == 0:
        return pd.DataFrame(columns=["trade_date", "open", "high", "low", "close", "volume", "turnover"])

    # 每只股票给一个随机的年化漂移和波动率，让不同股票走势有差别
    drift = rng.uniform(-0.05, 0.15) / 252
    vol = rng.uniform(0.18, 0.40) / np.sqrt(252)
    closes = _START_PRICES[market.code] * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    opens = np.concatenate([[closes[0]], closes[:-1]]) * np.exp(rng.normal(0, vol / 3, n))
    spread = np.abs(rng.normal(0, vol, n)) * closes
    highs = np.maximum(opens, closes) + spread
    lows = np.maximum(np.minimum(opens, closes) - spread, 0.01)
    volume = rng.integers(1_000_000, 20_000_000, n).astype(float)

    decimals = market.price_precision
    df = pd.DataFrame({
        "trade_date": days.date,
        "open": opens.round(decimals),
        "high": highs.round(decimals),
        "low": lows.round(decimals),
        "close": closes.round(decimals),
        "volume": volume,
    })
    # 四舍五入后再保证一次高低价包住开收盘价
    df["high"] = df[["open", "high", "close"]].max(axis=1)
    df["low"] = df[["open", "low", "close"]].min(axis=1)
    df["turnover"] = df["close"] * df["volume"]
    return df
