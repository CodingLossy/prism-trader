"""用假的长桥接口测试拉取逻辑（分段请求、时区、去重），不需要网络和账户。"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd

from prism_trader.data import longbridge_source
from prism_trader.data.longbridge_source import LongbridgeSource, _trade_date
from prism_trader.markets import HK, US


class FakeQuoteContext:
    def __init__(self, tz):
        self.calls = []
        self.tz = tz

    def history_candlesticks_by_date(self, symbol, period, adjust, start, end):
        self.calls.append((start, end))
        out = []
        for d in pd.bdate_range(start, end).date:
            out.append(SimpleNamespace(
                timestamp=datetime(d.year, d.month, d.day, tzinfo=self.tz),
                open=Decimal("10"), high=Decimal("11"), low=Decimal("9"), close=Decimal("10.5"),
                volume=1000, turnover=Decimal("10500"),
            ))
        return out


def _source(tz):
    src = LongbridgeSource.__new__(LongbridgeSource)  # 跳过真实的连接
    src.ctx = FakeQuoteContext(tz)
    return src


def test_long_ranges_are_split_into_chunks(monkeypatch):
    monkeypatch.setattr(longbridge_source, "_REQUEST_INTERVAL_S", 0)
    src = _source(US.tz)
    df = src.daily_bars("AAPL.US", date(2010, 1, 1), date(2020, 12, 31))
    assert len(src.ctx.calls) == 4  # 11 年，每段 3 年
    # 分段之间不重叠、不遗漏
    for (_, prev_end), (next_start, _) in zip(src.ctx.calls, src.ctx.calls[1:]):
        assert next_start == prev_end + timedelta(days=1)
    assert df["trade_date"].is_unique
    assert len(df) == len(pd.bdate_range("2010-01-01", "2020-12-31"))


def test_trade_date_uses_market_timezone():
    # 港股当地 0 点的时间戳，UTC 是前一天 16:00，必须换回当地日期
    ts = datetime(2024, 3, 11, tzinfo=HK.tz).astimezone(timezone.utc)
    assert ts.date() == date(2024, 3, 10)
    assert _trade_date(ts, HK.tz) == date(2024, 3, 11)


def test_trade_date_handles_naive_local_timestamps_from_sdk():
    # 长桥 SDK 5.x 返回的 Candlestick.timestamp 是不带 tzinfo 的本机墙钟时间，
    # 代表市场当地 00:00 换算到本机时区后的时刻。必须先按本机时区还原，再换回市场日期。
    for target_date, market_tz in [
        (date(2026, 1, 2), US.tz),   # 冬令时美股周五
        (date(2026, 1, 5), HK.tz),   # 冬令时港股周一
        (date(2026, 3, 9), US.tz),   # 夏令时切换后首日美股周一
        (date(2026, 7, 6), HK.tz),   # 夏令时港股周一
        (date(2026, 11, 2), US.tz),  # 冬令时切换后首日美股周一
        # 无论运行本测试的机器处于全球哪个时区，UTC+14 与 UTC-12 至少有一个与本机跨日
        (date(2026, 1, 5), ZoneInfo("Pacific/Kiritimati")),
        (date(2026, 1, 5), ZoneInfo("Etc/GMT+12")),
    ]:
        sdk_naive = datetime(
            target_date.year, target_date.month, target_date.day, tzinfo=market_tz
        ).astimezone().replace(tzinfo=None)
        assert _trade_date(sdk_naive, market_tz) == target_date


def test_weekend_dates_trigger_warning(caplog):
    df = pd.DataFrame({"trade_date": pd.date_range("2024-03-02", periods=10, freq="7D").date})  # 全是周六
    longbridge_source._warn_if_weekend_dates("700.HK", df)
    assert "周末" in caplog.text
