"""从长桥 OpenAPI 拉取日线。

凭证从环境变量或项目根目录的 ``.env`` 读取（长桥 SDK 自带的机制）：

    LONGBRIDGE_APP_KEY=...
    LONGBRIDGE_APP_SECRET=...
    LONGBRIDGE_ACCESS_TOKEN=...

在长桥开发者中心 (open.longbridge.com) 创建应用后获得。
``.env`` 已在 .gitignore 里，不会被提交。
"""

from __future__ import annotations

import logging
import time as _time
from datetime import date, datetime, timedelta

import pandas as pd

from prism_trader.markets import split_symbol

log = logging.getLogger(__name__)

# 单次请求的日期跨度。日线约 250 根/年，3 年约 750 根，低于接口单次上限
_CHUNK_DAYS = 365 * 3
# 两次请求之间的间隔，避免触发频率限制
_REQUEST_INTERVAL_S = 0.2


class LongbridgeSource:
    def __init__(self) -> None:
        from longbridge.openapi import Config, QuoteContext

        config = Config.from_apikey_env()
        self.ctx = QuoteContext(config)

    def lot_sizes(self, symbols: list[str]) -> dict[str, int]:
        """每手股数。港股每只股票不同（腾讯 100，汇丰 400），下单必须是整手。"""
        infos = self.ctx.static_info(symbols)
        return {info.symbol: int(info.lot_size) for info in infos if info.lot_size}

    def daily_bars(self, symbol: str, start: date, end: date, adjust: str = "forward") -> pd.DataFrame:
        """返回列 trade_date/open/high/low/close/volume/turnover 的 DataFrame。"""
        from longbridge.openapi import AdjustType, Period

        adjust_type = {"forward": AdjustType.ForwardAdjust, "none": AdjustType.NoAdjust}[adjust]
        _, market = split_symbol(symbol)

        rows = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(chunk_start + timedelta(days=_CHUNK_DAYS), end)
            candles = self.ctx.history_candlesticks_by_date(
                symbol, Period.Day, adjust_type, chunk_start, chunk_end
            )
            for c in candles:
                rows.append({
                    "trade_date": _trade_date(c.timestamp, market.tz),
                    "open": float(c.open),
                    "high": float(c.high),
                    "low": float(c.low),
                    "close": float(c.close),
                    "volume": float(c.volume),
                    "turnover": float(c.turnover),
                })
            chunk_start = chunk_end + timedelta(days=1)
            _time.sleep(_REQUEST_INTERVAL_S)

        df = pd.DataFrame(rows, columns=["trade_date", "open", "high", "low", "close", "volume", "turnover"])
        df = df.drop_duplicates("trade_date").sort_values("trade_date").reset_index(drop=True)
        _warn_if_weekend_dates(symbol, df)
        return df


def _trade_date(ts: datetime, tz) -> date:
    """把长桥K线时间戳换成市场交易日。

    长桥 Python SDK（5.x）返回的 ``Candlestick.timestamp`` 是不带时区信息
    （``tzinfo=None``）的本机系统墙钟时间，对应市场当地 00:00。
    ``ts.astimezone(tz)`` 对 naive datetime 会按本机时区解释再换算到 ``tz``，
    对 aware datetime 则直接换算到 ``tz``。
    """
    return ts.astimezone(tz).date()


def _warn_if_weekend_dates(symbol: str, df: pd.DataFrame) -> None:
    """日线落在周末，几乎一定是时区换算错了（日期整体偏了一天）。"""
    if df.empty:
        return
    weekend = pd.to_datetime(df["trade_date"]).dt.dayofweek >= 5
    if weekend.mean() > 0.05:
        log.warning(
            "%s: %.0f%% 的日线日期落在周末，可能是时间戳时区处理有误，请检查 _trade_date",
            symbol, weekend.mean() * 100,
        )
