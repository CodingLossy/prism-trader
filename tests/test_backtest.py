from datetime import date

import pandas as pd
import pytest

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.markets import HK, US, split_symbol, trade_date_of
from prism_trader.pools import Pool

POOL = Pool("test", ["SPY.US", "AAPL.US", "2800.HK", "700.HK"], lot_sizes={"2800.HK": 500, "700.HK": 100})


@pytest.fixture(scope="module")
def result():
    store = BarStore(":memory:")
    raw = {s: demo_daily_bars(s, date(2020, 1, 1), date(2023, 12, 31)) for s in POOL.symbols}
    store.ingest(raw, source="demo", adjust="forward")
    res = run_backtest(store, POOL, BacktestParams(pool="test"))
    res.raw = {s: df.set_index("trade_date") for s, df in raw.items()}
    return res


def test_both_markets_trade(result):
    assert {m.market for m in result.markets} == {"US", "HK"}
    assert all(m.trades > 0 for m in result.markets)
    assert "demo" in result.data_sources


def test_fills_happen_at_next_open_not_signal_close(result):
    """防未来函数：所有成交都发生在开盘时刻，价格等于当天开盘价。"""
    for _, f in result.fills.iterrows():
        symbol = next(s for s in POOL.symbols if s.startswith(str(f["instrument_id"]).split(".")[0] + "."))
        _, market = split_symbol(symbol)
        ts = pd.Timestamp(f["ts_last"])
        local = ts.tz_convert(market.tz)
        d = trade_date_of(ts, market)
        if d == result.raw[symbol].index[-1] and local.hour == 16:
            continue  # 回测结束时按最后收盘价强制平仓，这是唯一允许的收盘成交
        assert (local.hour, local.minute) == (9, 30), f"{symbol} 在 {local} 成交，不是开盘"
        assert float(f["avg_px"]) == pytest.approx(result.raw[symbol].loc[d, "open"], abs=1e-6)


def test_hk_orders_are_whole_lots(result):
    lots = {"2800": 500, "700": 100}
    for _, f in result.fills.iterrows():
        ticker = str(f["instrument_id"]).split(".")[0]
        if ticker in lots:
            assert int(f["filled_qty"]) % lots[ticker] == 0


def test_equity_curve_matches_account_cash(result):
    """自己重算的权益曲线终值，应等于 Nautilus 账户现金（结束时已全部平仓）。"""
    for m in result.markets:
        assert m.final_equity == pytest.approx(m.account_cash, rel=1e-6)


def test_fees_charged(result):
    assert all(m.fees > 0 for m in result.markets)


def test_missing_data_raises():
    store = BarStore(":memory:")
    with pytest.raises(RuntimeError, match="没有这些股票的数据"):
        run_backtest(store, POOL, BacktestParams(pool="test"))
