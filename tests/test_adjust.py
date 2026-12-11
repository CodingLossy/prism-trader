"""等比前复权重建：用已知的分红、拆股构造"长桥式"前复权数据，检查能否还原真实总收益。"""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.data.adjust import derive_ratio, ratio_adjust, summarize_events
from prism_trader.data.store import BarStore
from prism_trader.markets import HK, close_timestamp


def _hk_case(seed: int = 0):
    """构造港股：两次被"减掉"的现金分红、一次按比例处理的分红、一次 1 拆 2，长桥式四舍五入到 3 位小数。

    返回 (不复权 DataFrame, 前复权 DataFrame, 真实的等比前复权收盘价)。
    """
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2020-01-01", "2023-12-29")
    n = len(days)
    # 真实价格过程：先生成"含分红总收益"的价格，再按事件扣出不复权价格
    ret = rng.normal(0.0003, 0.015, n)
    events = {200: ("cash_sub", 1.2), 450: ("cash_mul", 0.9), 600: ("split", 2.0), 800: ("cash_sub", 0.7)}
    raw = np.empty(n)
    raw[0] = 40.0
    for t in range(1, n):
        p = raw[t - 1] * (1 + ret[t])
        if t in events:
            kind, x = events[t]
            p = p / x if kind == "split" else p - x
        raw[t] = p
    raw = np.round(raw, 3)
    # 真实总收益：除息日把分红加回，拆股日乘回拆股比例
    true_ret = np.zeros(n)
    for t in range(1, n):
        num = raw[t]
        if t in events:
            kind, x = events[t]
            num = raw[t] * x if kind == "split" else raw[t] + x
        true_ret[t] = num / raw[t - 1] - 1
    growth = np.cumprod(1 + true_ret)
    truth = raw[-1] * growth / growth[-1]

    # 长桥式前复权：fwd = k × raw − D，事件之前的日子受影响
    k = np.ones(n)
    d = np.zeros(n)
    for t, (kind, x) in sorted(events.items(), reverse=True):
        before = slice(0, t)
        if kind == "cash_sub":
            d[before] += x * k[t]          # 减法：之后的单位里减掉分红
        elif kind == "cash_mul":
            f = 1 - x / raw[t - 1]
            k[before] *= f
            d[before] *= f
        else:  # split：只缩放价格本身，之后已减掉的分红按今天的单位计，不跟着缩放
            k[before] /= x
    fwd = np.round(k * raw - d, 3)

    idx = pd.DatetimeIndex([close_timestamp(x.date(), HK) for x in days])

    def frame(close):
        return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                             "volume": 1e6, "turnover": 1e6 * close}, index=idx)
    return frame(raw), frame(fwd), pd.Series(truth, index=idx), events


def test_reconstructs_true_total_return_hk():
    raw, fwd, truth, _ = _hk_case()
    out = ratio_adjust(raw, fwd, "HK")
    assert (out["close"] > 0).all()
    np.testing.assert_allclose(out["close"].to_numpy(), truth.to_numpy(), rtol=2e-3)
    assert out["close"].iloc[-1] / out["close"].iloc[0] == pytest.approx(truth.iloc[-1] / truth.iloc[0], rel=2e-3)
    # 每天的收益都和真实总收益一致。按比例处理的除息日两种算法有二阶差异（分红率 × 当日涨跌），容差放到 0.1%
    np.testing.assert_allclose(out["close"].pct_change().dropna(), truth.pct_change().dropna(), atol=1e-3)


def test_detects_events():
    raw, fwd, _, events = _hk_case(seed=3)
    ev = summarize_events(raw, fwd)
    found = {raw.index.get_loc(ts) for ts in ev["date"]}
    assert found == set(events)
    split = ev.loc[ev["date"] == raw.index[600]].iloc[0]
    assert split["split_ratio"] == pytest.approx(2.0, rel=1e-3)
    cash = ev.loc[ev["date"] == raw.index[200]].iloc[0]
    assert cash["cash_dividend"] == pytest.approx(1.2, abs=0.05)  # 金额由区间截距推算，是近似值


def test_ohlc_scaled_consistently():
    raw, fwd, _, _ = _hk_case(seed=3)
    out = ratio_adjust(raw, fwd, "HK")
    factor = out["close"] / raw["close"]
    for col in ("open", "high", "low"):
        np.testing.assert_allclose(out[col], raw[col] * factor)
    assert (out["high"] >= out[["open", "close"]].max(axis=1) - 1e-9).all()


def test_us_uses_longbridge_forward_directly():
    raw, fwd, _, _ = _hk_case()
    out = ratio_adjust(raw, fwd, "US")
    pd.testing.assert_series_equal(out["close"], fwd["close"])


def test_derive_ratio_into_store():
    raw, fwd, truth, _ = _hk_case()
    store = BarStore(":memory:")
    for adjust, df in (("none", raw), ("forward", fwd)):
        frame = df.reset_index(drop=True)
        frame.insert(0, "trade_date", [ts.tz_convert(HK.tz).date() for ts in df.index])
        store.ingest({"2800.HK": frame}, source="test", adjust=adjust)
    res = derive_ratio(store, ["2800.HK", "700.HK"])
    assert res.rows_written == len(raw)
    assert any(s == "700.HK" for s, _, _ in res.issues)  # 缺数据的股票记成问题
    got = store.load(["2800.HK"], adjust="ratio")["2800.HK"]["close"]
    np.testing.assert_allclose(got.to_numpy(), truth.to_numpy(), rtol=2e-3)
    # 再算一次：没有变化，不重复写入
    assert derive_ratio(store, ["2800.HK"]).rows_written == 0


def test_hk_negative_subtractive_forward_ingests_and_rebuilds_ratio():
    """高分红港股（如 1088.HK）长桥减法前复权早年为负数，入库不应被拒，且能重建正的等比前复权。"""
    days = pd.bdate_range("2020-01-02", "2020-06-30")
    n = len(days)
    raw_close = np.linspace(10.0, 12.0, n)
    # 模拟第 60 天派发 15 元巨额现金分红，前 60 天长桥减法前复权变成 -5 ~ -4 元
    fwd_close = raw_close.copy()
    fwd_close[:60] -= 15.0
    assert (fwd_close[:60] < 0).all()

    def make_df(c):
        return pd.DataFrame({
            "trade_date": [d.date() for d in days],
            "open": c, "high": c + 0.1, "low": c - 0.1, "close": c,
            "volume": 1e6, "turnover": 1e7,
        })

    with BarStore(":memory:") as store:
        r_none = store.ingest({"1088.HK": make_df(raw_close)}, source="test", adjust="none")
        r_fwd = store.ingest({"1088.HK": make_df(fwd_close)}, source="test", adjust="forward")
        assert r_none.rows_rejected == 0 and r_fwd.rows_rejected == 0
        r_ratio = derive_ratio(store, ["1088.HK"])
        assert r_ratio.rows_written == n and r_ratio.rows_rejected == 0
        ratio = store.load(["1088.HK"], adjust="ratio")["1088.HK"]["close"]
        assert len(ratio) == n and (ratio > 0).all()

        # 美股 forward 仍不允许非正价格
        r_us = store.ingest({"AAPL.US": make_df(fwd_close)}, source="test", adjust="forward")
        assert r_us.rows_rejected == 60
