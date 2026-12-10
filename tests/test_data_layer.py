from datetime import date

import pandas as pd
import pytest

from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore, validate_bars
from prism_trader.markets import HK, US, close_timestamp, open_timestamp, split_symbol, trade_date_of


def test_split_symbol():
    assert split_symbol("700.HK") == ("700", HK)
    assert split_symbol("aapl.us") == ("AAPL", US)
    with pytest.raises(ValueError):
        split_symbol("600519.SH")  # A 股不支持
    with pytest.raises(ValueError):
        split_symbol("AAPL")


def test_bars_are_stamped_at_market_close():
    # 美东冬令时 16:00 = UTC 21:00，夏令时 = UTC 20:00
    assert close_timestamp(date(2024, 1, 5), US) == pd.Timestamp("2024-01-05 21:00", tz="UTC")
    assert close_timestamp(date(2024, 7, 5), US) == pd.Timestamp("2024-07-05 20:00", tz="UTC")
    # 香港 16:00 = UTC 08:00
    assert close_timestamp(date(2024, 1, 5), HK) == pd.Timestamp("2024-01-05 08:00", tz="UTC")
    # 开盘早于收盘，且能反推回同一个交易日
    for m in (US, HK):
        ts = close_timestamp(date(2024, 3, 11), m)
        assert open_timestamp(date(2024, 3, 11), m) < ts
        assert trade_date_of(ts, m) == date(2024, 3, 11)


def test_validate_rejects_bad_rows():
    df = demo_daily_bars("AAPL.US", date(2024, 1, 1), date(2024, 1, 31))
    df.loc[2, "high"] = df.loc[2, "low"] - 1  # 最高价低于最低价
    df.loc[4, "close"] = -1  # 负价格
    df = pd.concat([df, df.iloc[[6]]])  # 重复交易日
    clean, issues = validate_bars("AAPL.US", df)
    assert len(clean) == len(df) - 3
    assert len(issues) == 3


def test_validate_fixes_tiny_rounding_and_rejects_weekends():
    df = pd.DataFrame({
        "trade_date": [date(2024, 1, 5), date(2024, 1, 8), date(2024, 1, 6)],  # 周五、周一、周六
        "open": [100.0, 100.0, 100.0],
        "high": [99.95, 110.0, 101.0],  # 第一行最高价比开盘价低 0.05%，四舍五入级别
        "low": [98.0, 80.0, 99.0],
        "close": [99.0, 105.0, 100.0],
    })
    clean, issues = validate_bars("AAPL.US", df)
    assert clean["trade_date"].tolist() == [date(2024, 1, 5), date(2024, 1, 8)]
    assert clean.iloc[0]["high"] == 100.0  # 已修正
    assert any("已修正" in i for _, _, i in issues)
    assert any("周末" in i for _, _, i in issues)


def _store_with_two_versions():
    store = BarStore(":memory:")
    v1 = {"AAPL.US": demo_daily_bars("AAPL.US", date(2024, 1, 1), date(2024, 2, 29), seed=1)}
    v2 = {"AAPL.US": demo_daily_bars("AAPL.US", date(2024, 1, 1), date(2024, 2, 29), seed=2)}
    store.ingest(v1, source="demo", adjust="forward", ingested_at=pd.Timestamp("2024-03-01", tz="UTC"))
    store.ingest(v2, source="demo", adjust="forward", ingested_at=pd.Timestamp("2024-03-10", tz="UTC"))
    return store, v1["AAPL.US"], v2["AAPL.US"]


def test_store_is_append_only_and_returns_latest_version():
    store, _, v2 = _store_with_two_versions()
    total = store.con.execute("SELECT count(*) FROM daily_bars").fetchone()[0]
    assert total == 2 * len(v2)  # 旧版本没有被覆盖
    latest = store.load(["AAPL.US"])["AAPL.US"]
    assert len(latest) == len(v2)
    assert latest["close"].tolist() == v2["close"].tolist()


def test_as_of_reproduces_old_data():
    store, v1, _ = _store_with_two_versions()
    old = store.load(["AAPL.US"], as_of=pd.Timestamp("2024-03-05", tz="UTC"))["AAPL.US"]
    assert old["close"].tolist() == v1["close"].tolist()


def test_as_of_hides_bars_not_yet_closed():
    store = BarStore(":memory:")
    bars = {"AAPL.US": demo_daily_bars("AAPL.US", date(2024, 1, 1), date(2024, 1, 31))}
    store.ingest(bars, source="demo", adjust="forward", ingested_at=pd.Timestamp("2023-12-01", tz="UTC"))
    # 1 月 10 日美东 15:00（UTC 20:00）：当天还没收盘，最后一根应是 1 月 9 日
    df = store.load(["AAPL.US"], as_of=pd.Timestamp("2024-01-10 20:00", tz="UTC"))["AAPL.US"]
    assert trade_date_of(df.index[-1], US) == date(2024, 1, 9)


def test_adjust_types_are_kept_separate():
    store = BarStore(":memory:")
    bars = {"700.HK": demo_daily_bars("700.HK", date(2024, 1, 1), date(2024, 1, 31))}
    store.ingest(bars, source="demo", adjust="forward")
    assert not store.load(["700.HK"], adjust="forward")["700.HK"].empty
    assert store.load(["700.HK"], adjust="none")["700.HK"].empty


def test_lot_sizes_roundtrip():
    store = BarStore(":memory:")
    store.save_lot_sizes({"5.HK": 400, "700.HK": 100})
    store.save_lot_sizes({"5.HK": 400, "700.HK": 200})  # 更新
    assert store.lot_sizes(["5.HK", "700.HK", "AAPL.US"]) == {"5.HK": 400, "700.HK": 200}


def test_reingest_skips_unchanged_rows_but_keeps_changes():
    store = BarStore(":memory:")
    bars = demo_daily_bars("AAPL.US", date(2024, 1, 1), date(2024, 3, 29), seed=7)
    store.ingest({"AAPL.US": bars}, source="demo", adjust="forward", ingested_at=pd.Timestamp("2024-04-01", tz="UTC"))
    # 第二天重拉：只有最后一根K线变了（比如分红导致复权），外加一根新K线
    changed = bars.copy()
    changed.loc[changed.index[-1], "close"] += 1
    changed.loc[changed.index[-1], "high"] += 1
    extra = demo_daily_bars("AAPL.US", date(2024, 4, 1), date(2024, 4, 1), seed=8)
    r = store.ingest({"AAPL.US": pd.concat([changed, extra], ignore_index=True)}, source="demo", adjust="forward",
                     ingested_at=pd.Timestamp("2024-04-02", tz="UTC"))
    assert r.rows_written == 2 and r.rows_unchanged == len(bars) - 1
    latest = store.load(["AAPL.US"])["AAPL.US"]
    assert len(latest) == len(bars) + 1
    assert latest["close"].iloc[-2] == pytest.approx(changed["close"].iloc[-1])
    # as-of 复现旧版本仍然正确
    old = store.load(["AAPL.US"], as_of=pd.Timestamp("2024-04-01 12:00", tz="UTC"))["AAPL.US"]
    assert old["close"].tolist() == bars["close"].tolist()
