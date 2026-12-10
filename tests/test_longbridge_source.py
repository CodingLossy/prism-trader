"""用假的长桥接口测试拉取逻辑（分段请求、时区、去重），不需要网络和账户。"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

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
    # 不带时区的按当地日期处理
    assert _trade_date(datetime(2024, 3, 11), HK.tz) == date(2024, 3, 11)


def test_weekend_dates_trigger_warning(caplog):
    df = pd.DataFrame({"trade_date": pd.date_range("2024-03-02", periods=10, freq="7D").date})  # 全是周六
    longbridge_source._warn_if_weekend_dates("700.HK", df)
    assert "周末" in caplog.text
