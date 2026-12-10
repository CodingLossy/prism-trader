"""把本地行情库的数据转换成 NautilusTrader 的 Instrument 和行情数据。

每个交易日会生成两条数据：

1. **开盘成交**（TradeTick，时间 = 当日开盘时刻，价格 = 开盘价）
2. **日线**（Bar，时间 = 当日收盘时刻）

策略在收盘后看到日线、算出信号，但要等到**下一个交易日开盘**才能成交。
如果没有第 1 条，Nautilus 会让订单直接按刚看到的收盘价成交，
相当于"看到收盘价之后还能用收盘价买"，这是一种隐蔽的未来函数。
"""

from __future__ import annotations

from decimal import Decimal

import pandas as pd
from nautilus_trader.model.currencies import HKD, USD
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, Symbol, TradeId, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Price, Quantity

from prism_trader.markets import open_timestamp, split_symbol, trade_date_of

CURRENCIES = {"USD": USD, "HKD": HKD}


def venue_for(symbol: str) -> Venue:
    _, market = split_symbol(symbol)
    return Venue(market.code)


def make_equity(symbol: str, lot_size: int, taker_fee: Decimal) -> Equity:
    """``"700.HK"`` -> Nautilus 的 ``Equity``，InstrumentId 为 ``700.HK``。"""
    ticker, market = split_symbol(symbol)
    return Equity(
        instrument_id=InstrumentId(Symbol(ticker), Venue(market.code)),
        raw_symbol=Symbol(ticker),
        currency=CURRENCIES[market.currency],
        price_precision=market.price_precision,
        price_increment=Price.from_str(market.price_increment),
        lot_size=Quantity.from_int(lot_size),
        maker_fee=taker_fee,
        taker_fee=taker_fee,
        ts_event=0,
        ts_init=0,
    )


def daily_bar_type(instrument: Equity) -> BarType:
    return BarType.from_str(f"{instrument.id}-1-DAY-LAST-EXTERNAL")


def to_market_data(symbol: str, instrument: Equity, df: pd.DataFrame) -> list[TradeTick | Bar]:
    """``df`` 的 index 必须是收盘时刻（UTC），列为 open/high/low/close/volume。"""
    # 直接构造对象，不用 BarDataWrangler：它和 pandas 3 的只读数组不兼容
    _, market = split_symbol(symbol)
    bar_type = daily_bar_type(instrument)
    make_px = instrument.make_price
    data: list[TradeTick | Bar] = []
    for i, (ts, row) in enumerate(zip(df.index, df.itertuples(index=False))):
        close_ns = pd.Timestamp(ts).value
        open_ns = open_timestamp(trade_date_of(ts, market), market).value
        volume = row.volume if row.volume == row.volume else 0.0  # NaN -> 0
        # 开盘成交的数量用全天成交量，保证个人规模的订单能按开盘价完整成交
        data.append(TradeTick(
            instrument.id, make_px(row.open), Quantity.from_int(max(int(volume), 1_000_000)),
            AggressorSide.NO_AGGRESSOR, TradeId(f"OPEN-{i}"), open_ns, open_ns,
        ))
        data.append(Bar(
            bar_type,
            make_px(row.open),
            make_px(row.high),
            make_px(row.low),
            make_px(row.close),
            Quantity.from_int(int(volume)),
            close_ns,
            close_ns,
        ))
    return data
