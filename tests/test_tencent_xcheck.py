"""腾讯数据源解析、交叉核对、核对表隔离。不联网：用假的 HTTP 返回。"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from prism_trader.data.store import BarStore
from prism_trader.data.tencent_source import TencentSource, candidate_codes, parse_kline
from prism_trader.data.xcheck import compare_symbol, fetch_reference, run_xcheck

NOW = pd.Timestamp("2030-01-01", tz="UTC")


def _trading_days(start: date, end: date) -> list[date]:
    return [d.date() for d in pd.bdate_range(start, end)]


def _series(start: date, end: date, p0: float = 100.0, seed: int = 0) -> pd.DataFrame:
    days = _trading_days(start, end)
    rng = np.random.default_rng(seed)
    close = p0 * np.cumprod(1 + rng.normal(0, 0.01, len(days)))
    close = np.round(close, 2)
    return pd.DataFrame({
        "trade_date": days,
        "open": close, "high": np.round(close * 1.01, 2), "low": np.round(close * 0.99, 2),
        "close": close, "volume": 1e6, "turnover": None,
    })


class FakeTencent:
    """模拟腾讯接口：按 param 里的代码、日期、条数返回数据；只认 ``known`` 里的代码。

    ``cap`` 模拟单次条数上限：区间内超过上限时只返回最新的 cap 条（接口的实际行为）。
    """

    def __init__(self, known: dict[str, dict[str, pd.DataFrame]], cap: int = 640) -> None:
        self.known, self.cap, self.urls = known, cap, []

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        code, _, s, e, _count, fq = re.search(r"param=([^&]+)", url).group(1).split(",")
        data = self.known.get(code)
        if data is None:
            return json.dumps({"code": 0, "msg": "", "data": {code: "无此股票"}})
        adjust = "forward" if fq == "qfq" else "none"
        df = data[adjust]
        df = df[(df["trade_date"] >= date.fromisoformat(s)) & (df["trade_date"] <= date.fromisoformat(e))].tail(self.cap)
        rows = [[d.isoformat(), f"{o:.3f}", f"{c:.3f}", f"{h:.3f}", f"{lo:.3f}", f"{v:.0f}", {}]
                for d, o, h, lo, c, v in zip(df.trade_date, df.open, df.high, df.low, df.close, df.volume)]
        key = "qfqday" if fq == "qfq" else "day"
        return "kline_day=" + json.dumps({"code": 0, "msg": "", "data": {code: {key: rows, "qt": {}}}})


# ---------------------------------------------------------------- 解析


def test_candidate_codes():
    assert candidate_codes("700.HK") == ["hk00700"]
    assert candidate_codes("3968.HK") == ["hk03968"]
    assert candidate_codes("aapl.US")[0] == "usAAPL.OQ"
    assert "usSPY.AM" in candidate_codes("SPY.US")


def test_parse_kline_column_order_and_errors():
    text = json.dumps({"code": 0, "data": {"hk00700": {"qfqday": [
        ["2024-01-02", "290.0", "285.4", "291.8", "283.0", "12345.0", {"nd": "x"}],
        ["2024-01-03", "285.0", "bad", "290", "280", "1"],
    ]}}})
    rows = parse_kline(text, "hk00700", "forward")
    assert len(rows) == 1  # 无法解析的行跳过
    r = rows[0]
    # 腾讯是 日期、开、收、高、低、量
    assert (r["open"], r["close"], r["high"], r["low"], r["volume"]) == (290.0, 285.4, 291.8, 283.0, 12345.0)
    assert parse_kline(json.dumps({"code": 0, "data": {"hk09999": "no"}}), "hk09999", "none") == []
    with pytest.raises(ValueError, match="不是 JSON"):
        parse_kline("<html>blocked</html>{", "hk00700", "none")
    with pytest.raises(ValueError, match="code=-1"):
        parse_kline(json.dumps({"code": -1, "msg": "param error"}), "hk00700", "none")


# ---------------------------------------------------------------- 数据源


def test_source_resolves_us_suffix_and_recovers_from_row_cap():
    start, end = date(2016, 1, 1), date(2020, 12, 31)
    aapl = _series(start, end, 30, seed=1)
    hk = _series(start, end, 200, seed=2)
    fake = FakeTencent({"usAAPL.N": {"none": aapl, "forward": aapl},  # 故意放在第二个候选后缀
                        "hk00700": {"none": hk, "forward": hk}}, cap=100)
    src = TencentSource(get=fake, interval_s=0)

    df = src.daily_bars("AAPL.US", start, end, "none")
    assert src.resolve("AAPL.US") == "usAAPL.N"
    # 每年约 260 根，上限 100 条：必须拆段才能拿全
    assert list(df["trade_date"]) == list(aapl["trade_date"])
    assert np.allclose(df["close"], aapl["close"])

    df = src.daily_bars("700.HK", start, end, "forward")
    assert len(df) == len(hk) and df["trade_date"].is_monotonic_increasing

    assert src.daily_bars("NOPE.US", start, end, "none").empty


def test_source_late_listing_is_not_treated_as_truncation():
    listed = _series(date(2019, 6, 3), date(2020, 12, 31), seed=3)
    fake = FakeTencent({"hk09988": {"none": listed, "forward": listed}})
    df = TencentSource(get=fake, interval_s=0).daily_bars("9988.HK", date(2016, 1, 1), date(2020, 12, 31), "none")
    assert len(df) == len(listed)
    # 识别代码 1 次 + 6 段（365 天一段）+ 上市前补请求 1 次，没有无谓的拆段
    assert len(fake.urls) <= 1 + 6 + 1


def test_network_errors_are_retried_then_raised():
    calls = []

    def flaky(url):
        calls.append(url)
        raise OSError("timed out")

    with pytest.raises(ConnectionError, match="腾讯接口请求失败"):
        TencentSource(get=flaky, interval_s=0).daily_bars("700.HK", date(2024, 1, 1), date(2024, 2, 1), "none")
    assert len(calls) == 3


# ---------------------------------------------------------------- 核对


def _load(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    with BarStore(":memory:") as s:
        s.ingest({symbol: df}, source="t", adjust="none")
        return s.load([symbol], adjust="none")[symbol]


def test_compare_identical_mismatch_and_missing_days():
    base = _series(date(2024, 1, 1), date(2024, 6, 30), 50, seed=4)
    sym = "700.HK"
    assert compare_symbol(sym, _load(base, sym), _load(base, sym)).status == "一致"

    ref = base.copy()
    ref.loc[10, ["close", "high"]] = [ref.loc[10, "close"] * 1.02, ref.loc[10, "high"] * 1.02]  # 一天收盘不同
    ref.loc[11, "close"] = ref.loc[11, "close"] + 0.05  # 一个价位以内：50 元附近价位是 0.05，不算差异
    primary = base.drop(index=[20])                      # 长桥缺一天
    ref = ref.drop(index=[30])                           # 腾讯缺一天
    res = compare_symbol(sym, _load(primary, sym), _load(ref, sym),
                         primary_issues={base.loc[20, "trade_date"]: "长桥该日入库时被拒：高低价矛盾"})
    assert res.status == "有差异"
    assert res.price_mismatch_days == 1
    assert res.price_samples[0]["date"] == base.loc[10, "trade_date"].isoformat()
    assert res.only_primary == [base.loc[30, "trade_date"].isoformat()]
    assert res.only_reference[0]["note"].startswith("长桥该日入库时被拒")


def test_compare_ratio_returns_catches_missed_dividend():
    sym = "5.HK"
    base = _series(date(2024, 1, 1), date(2024, 6, 30), 60, seed=5)
    p_ratio = base.copy()
    r_ratio = base.copy()
    # 腾讯漏了一次 3% 的分红调整：除息日之前的价格没有按比例下调
    cut = 50
    p_ratio.loc[:cut - 1, ["open", "high", "low", "close"]] *= 0.97
    res = compare_symbol(sym, _load(base, sym), _load(base, sym),
                         primary_ratio=_load(p_ratio, sym), reference_ratio=_load(r_ratio, sym))
    assert res.return_mismatch_days == 1
    assert res.return_samples[0]["date"] == base.loc[cut, "trade_date"].isoformat()
    assert res.status == "有差异"


def test_reference_table_is_isolated_and_full_xcheck_runs():
    start, end = date(2020, 1, 1), date(2021, 12, 31)
    raw = _series(start, end, 40, seed=6)
    fwd = raw.copy()
    fwd[["open", "high", "low", "close"]] = (fwd[["open", "high", "low", "close"]] - 1.0).round(3)  # 减法前复权

    with BarStore(":memory:") as store:
        store.ingest({"2800.HK": raw}, source="longbridge", adjust="none")
        store.ingest({"2800.HK": fwd}, source="longbridge", adjust="forward")
        from prism_trader.data.adjust import derive_ratio
        derive_ratio(store, ["2800.HK"])

        bad = raw.copy()
        bad.loc[100, "close"] = round(bad.loc[100, "close"] * 1.05, 2)
        bad.loc[100, "high"] = max(bad.loc[100, "high"], bad.loc[100, "close"])
        fake = FakeTencent({"hk02800": {"none": bad, "forward": bad}})
        errors = fetch_reference(store, TencentSource(get=fake, interval_s=0), ["2800.HK"], start, end)
        assert errors == {}

        # 回测读的主数据没有被核对数据改动
        main = store.load(["2800.HK"], adjust="none")["2800.HK"]
        assert np.allclose(main["close"].to_numpy(), raw["close"].to_numpy())
        assert set(store.coverage(reference=True)["adjust"]) == {"none", "forward", "ratio"}
        assert store.latest_sources(["2800.HK"]) == {"2800.HK": "longbridge"}

        rep = run_xcheck(store, ["2800.HK"], start=start, end=end, with_returns=True, run_at="t", now_utc=NOW)
    s = rep.symbols[0]
    assert s.price_mismatch_days == 1
    assert s.return_mismatch_days == 2  # 那一天涨得多，第二天跌回来
    assert "长桥 vs 腾讯" in rep.text()


def test_unreachable_reference_fails_fast():
    calls = []

    def down(url):
        calls.append(url)
        raise OSError("403 Forbidden")

    syms = ["700.HK", "5.HK", "2800.HK", "9988.HK"]
    with BarStore(":memory:") as store:
        errors = fetch_reference(store, TencentSource(get=down, interval_s=0), syms,
                                 date(2024, 1, 1), date(2024, 2, 1), adjusts=("none",))
        rep = run_xcheck(store, syms, start=date(2024, 1, 1), end=date(2024, 2, 1), with_returns=False,
                         run_at="t", now_utc=NOW, fetch_errors=errors)
    assert len(calls) == 2 * 3  # 前两只各重试 3 次，后面直接跳过
    assert errors["9988.HK"] == "跳过：腾讯接口连不上"
    assert {s.status for s in rep.symbols} == {"腾讯拉取失败"}
    assert rep.text().count("跳过：腾讯接口连不上") == 2
