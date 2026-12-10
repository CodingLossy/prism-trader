"""腾讯数据源解析、交叉核对、核对表隔离、备用数据顺延。不联网：用假的 HTTP 返回。"""

from __future__ import annotations

import json
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.data.adjust import append_new_days, derive_ratio, extend_adjusted
from prism_trader.data.store import BarStore
from prism_trader.data.tencent_source import TencentSource, candidate_codes, parse_kline
from prism_trader.data.xcheck import compare_symbol, fetch_reference, run_xcheck

NOW = pd.Timestamp("2030-01-01", tz="UTC")


def _series(start: date, end: date, p0: float = 100.0, seed: int = 0) -> pd.DataFrame:
    days = [d.date() for d in pd.bdate_range(start, end)]
    rng = np.random.default_rng(seed)
    close = np.round(p0 * np.cumprod(1 + rng.normal(0, 0.01, len(days))), 2)
    return pd.DataFrame({
        "trade_date": days,
        "open": close, "high": np.round(close * 1.01, 2), "low": np.round(close * 0.99, 2),
        "close": close, "volume": 1e6, "turnover": None,
    })


class FakeTencent:
    """模拟腾讯接口：按 param 里的代码、日期返回数据。

    ``cap`` 模拟单次条数上限：区间内超过上限时只返回最新的 cap 条。
    ``partial`` 里的代码模拟"后缀不对"：只返回最新 1 天。
    """

    def __init__(self, known: dict[str, pd.DataFrame], cap: int = 640, partial: dict[str, pd.DataFrame] | None = None):
        self.known, self.cap, self.partial, self.urls = known, cap, partial or {}, []

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        code, _, s, e, _count, _fq = re.search(r"param=([^&]+)", url).group(1).split(",")
        df = self.known.get(code)
        cap = self.cap
        if df is None and code in self.partial:
            df, cap = self.partial[code], 1
        if df is None:
            return json.dumps({"code": 0, "msg": "", "data": {code: "无此股票"}})
        df = df[(df["trade_date"] >= date.fromisoformat(s)) & (df["trade_date"] <= date.fromisoformat(e))].tail(cap)
        rows = [[d.isoformat(), f"{o:.3f}", f"{c:.3f}", f"{h:.3f}", f"{lo:.3f}", f"{v:.0f}", {}]
                for d, o, h, lo, c, v in zip(df.trade_date, df.open, df.high, df.low, df.close, df.volume)]
        return "kline_day=" + json.dumps({"code": 0, "msg": "", "data": {code: {"day": rows, "qt": {}}}})


# ---------------------------------------------------------------- 解析


def test_candidate_codes():
    assert candidate_codes("700.HK") == ["hk00700"]
    assert candidate_codes("3968.HK") == ["hk03968"]
    assert candidate_codes("aapl.US")[0] == "usAAPL.OQ"
    assert "usSPY.AM" in candidate_codes("SPY.US")


def test_parse_kline_column_order_and_errors():
    text = json.dumps({"code": 0, "data": {"hk00700": {"day": [
        ["2024-01-02", "290.0", "285.4", "291.8", "283.0", "12345.0", {"nd": "x"}],
        ["2024-01-03", "285.0", "bad", "290", "280", "1"],
    ]}}})
    rows = parse_kline(text, "hk00700")
    assert len(rows) == 1  # 无法解析的行跳过
    r = rows[0]
    # 腾讯是 日期、开、收、高、低、量
    assert (r["open"], r["close"], r["high"], r["low"], r["volume"]) == (290.0, 285.4, 291.8, 283.0, 12345.0)
    assert parse_kline(json.dumps({"code": 0, "data": {"hk09999": "no"}}), "hk09999") == []
    # 只认不复权的 day 键，不会把别的键当成日线
    assert parse_kline(json.dumps({"code": 0, "data": {"hk00700": {"qfqday": [["2024-01-02", "1", "1", "1", "1"]]}}}),
                       "hk00700") == []
    with pytest.raises(ValueError, match="不是 JSON"):
        parse_kline("<html>blocked</html>{", "hk00700")
    with pytest.raises(ValueError, match="code=-1"):
        parse_kline(json.dumps({"code": -1, "msg": "param error"}), "hk00700")


# ---------------------------------------------------------------- 数据源


def test_forward_adjust_is_refused():
    # 实测腾讯的"前复权"没有做任何调整，不能用
    with pytest.raises(ValueError, match="不复权"):
        TencentSource(get=FakeTencent({}), interval_s=0).daily_bars("700.HK", date(2024, 1, 1), date(2024, 2, 1), "forward")


def test_resolve_picks_suffix_with_most_data_and_recovers_from_row_cap():
    start, end = date(2016, 1, 1), date(2020, 12, 31)
    jpm = _series(start, end, 60, seed=1)
    hk = _series(start, end, 200, seed=2)
    # 纽交所股票：.OQ 后缀只返回最新 1 天（实际遇到的情况），.N 才是完整数据
    fake = FakeTencent({"usJPM.N": jpm, "hk00700": hk}, cap=100, partial={"usJPM.OQ": jpm})
    src = TencentSource(get=fake, interval_s=0)

    df = src.daily_bars("JPM.US", start, end)
    assert src.resolve("JPM.US") == "usJPM.N"
    # 每年约 260 根，上限 100 条：必须拆段才能拿全
    assert list(df["trade_date"]) == list(jpm["trade_date"])
    assert np.allclose(df["close"], jpm["close"])

    assert len(src.daily_bars("700.HK", start, end)) == len(hk)

    # 只能拿到 1 天的代码不算找到
    only_one = TencentSource(get=FakeTencent({}, partial={"usXOM.OQ": jpm}), interval_s=0)
    assert only_one.daily_bars("XOM.US", start, end).empty
    assert only_one.resolve("XOM.US") is None


def test_source_late_listing_is_not_treated_as_truncation():
    listed = _series(date(2019, 6, 3), date(2020, 12, 31), seed=3)
    fake = FakeTencent({"hk09988": listed})
    df = TencentSource(get=fake, interval_s=0).daily_bars("9988.HK", date(2016, 1, 1), date(2020, 12, 31))
    assert len(df) == len(listed)
    # 识别代码 1 次 + 6 段（365 天一段）+ 上市前补请求 1 次，没有无谓的拆段
    assert len(fake.urls) <= 1 + 6 + 1


def test_network_errors_are_retried_then_raised():
    calls = []

    def flaky(url):
        calls.append(url)
        raise OSError("timed out")

    with pytest.raises(ConnectionError, match="腾讯接口请求失败"):
        TencentSource(get=flaky, interval_s=0).daily_bars("700.HK", date(2024, 1, 1), date(2024, 2, 1))
    assert len(calls) == 3


# ---------------------------------------------------------------- 核对


def _load(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    with BarStore(":memory:") as s:
        s.ingest({symbol: df}, source="t", adjust="none")
        return s.load([symbol], adjust="none")[symbol]


def test_compare_identical_mismatch_missing_and_closed_days():
    base = _series(date(2024, 1, 1), date(2024, 6, 30), 50, seed=4)
    sym = "700.HK"
    assert compare_symbol(sym, _load(base, sym), _load(base, sym)).status == "一致"

    ref = base.copy()
    ref.loc[10, ["close", "high"]] = [ref.loc[10, "close"] * 1.02, ref.loc[10, "high"] * 1.02]  # 一天收盘不同
    ref.loc[11, "close"] = ref.loc[11, "close"] + 0.05  # 一个价位以内：50 元附近价位是 0.05，不算差异
    primary = base.drop(index=[20, 40])                  # 长桥缺两天
    ref.loc[40, "volume"] = 0                            # 其中一天腾讯成交量为 0：休市（台风等）
    ref = ref.drop(index=[30])                           # 腾讯缺一天
    res = compare_symbol(sym, _load(primary, sym), _load(ref, sym),
                         primary_issues={base.loc[20, "trade_date"]: "长桥该日入库时被拒：高低价矛盾"})
    assert res.status == "有差异"
    assert res.price_mismatch_days == 1
    assert res.price_samples[0]["date"] == base.loc[10, "trade_date"].isoformat()
    assert res.only_primary == [base.loc[30, "trade_date"].isoformat()]
    assert len(res.only_reference) == 1 and res.only_reference[0]["note"].startswith("长桥该日入库时被拒")
    assert res.closed_days == [base.loc[40, "trade_date"].isoformat()]

    # 只有休市日不同，不算差异
    only_closed = base.copy()
    only_closed.loc[40, "volume"] = 0
    assert compare_symbol(sym, _load(base.drop(index=[40]), sym), _load(only_closed, sym)).status == "一致"


def test_reference_table_is_isolated():
    start, end = date(2020, 1, 1), date(2021, 12, 31)
    raw = _series(start, end, 40, seed=6)
    with BarStore(":memory:") as store:
        store.ingest({"2800.HK": raw}, source="longbridge", adjust="none")

        bad = raw.copy()
        bad.loc[100, "close"] = round(bad.loc[100, "close"] * 1.05, 2)
        bad.loc[100, "high"] = max(bad.loc[100, "high"], bad.loc[100, "close"])
        errors = fetch_reference(store, TencentSource(get=FakeTencent({"hk02800": bad}), interval_s=0),
                                 ["2800.HK"], start, end)
        assert errors == {}

        # 回测读的主数据没有被核对数据改动
        main = store.load(["2800.HK"], adjust="none")["2800.HK"]
        assert np.allclose(main["close"].to_numpy(), raw["close"].to_numpy())
        assert set(store.coverage(reference=True)["adjust"]) == {"none"}
        assert store.latest_sources(["2800.HK"]) == {"2800.HK": "longbridge"}

        rep = run_xcheck(store, ["2800.HK"], start=start, end=end, run_at="t", now_utc=NOW)
    assert rep.symbols[0].price_mismatch_days == 1
    assert "长桥 vs 腾讯" in rep.text()


def test_unreachable_reference_fails_fast():
    calls = []

    def down(url):
        calls.append(url)
        raise OSError("403 Forbidden")

    syms = ["700.HK", "5.HK", "2800.HK", "9988.HK"]
    with BarStore(":memory:") as store:
        errors = fetch_reference(store, TencentSource(get=down, interval_s=0), syms, date(2024, 1, 1), date(2024, 2, 1))
        rep = run_xcheck(store, syms, start=date(2024, 1, 1), end=date(2024, 2, 1), run_at="t",
                         now_utc=NOW, fetch_errors=errors)
    assert len(calls) == 2 * 3  # 前两只各重试 3 次，后面直接跳过
    assert errors["9988.HK"] == "跳过：腾讯接口连不上"
    assert {s.status for s in rep.symbols} == {"腾讯拉取失败"}
    assert rep.text().count("跳过：腾讯接口连不上") == 2


# ---------------------------------------------------------------- 备用数据


def test_backup_appends_only_new_days_and_extends_adjusted_series():
    sym = "5.HK"
    full = _series(date(2024, 1, 1), date(2024, 3, 29), 60, seed=7)
    lb_raw = full.iloc[:-3]                       # 长桥到 3 月 26 日为止
    lb_fwd = lb_raw.copy()
    lb_fwd.loc[:29, ["open", "high", "low", "close"]] -= 0.5  # 2 月中有一次 0.5 元派息（减法前复权）
    tc = full.copy()
    tc.loc[5, "close"] = tc.loc[5, "close"] + 1.0  # 腾讯自己的历史错误：不能覆盖长桥已有的历史
    tc.loc[5, "high"] = max(tc.loc[5, "high"], tc.loc[5, "close"])

    with BarStore(":memory:") as store:
        store.ingest({sym: lb_raw}, source="longbridge", adjust="none")
        store.ingest({sym: lb_fwd}, source="longbridge", adjust="forward")
        derive_ratio(store, [sym])
        before_ratio = store.load([sym], adjust="ratio")[sym]

        r = append_new_days(store, {sym: tc}, source="tencent")
        assert r.rows_written == 3
        for adjust in ("forward", "ratio"):
            assert extend_adjusted(store, [sym], adjust, source="tencent").rows_written == 3
        # 再跑一次没有新日期，不重复写
        assert append_new_days(store, {sym: tc}, source="tencent").rows_written == 0
        assert extend_adjusted(store, [sym], "ratio", source="tencent").rows_written == 0

        raw = store.load([sym], adjust="none")[sym]
        fwd = store.load([sym], adjust="forward")[sym]
        ratio = store.load([sym], adjust="ratio")[sym]
        assert store.latest_sources([sym], adjust="ratio") == {sym: "tencent"}

    assert len(raw) == len(fwd) == len(ratio) == len(full)
    assert np.isclose(raw["close"].iloc[5], lb_raw["close"].iloc[5])     # 历史没被腾讯改动
    assert np.allclose(raw["close"].iloc[-3:], full["close"].iloc[-3:])  # 新的 3 天来自腾讯
    # 最后一天因子是 1（前复权以最新价为基准），顺延后等于不复权价
    assert np.allclose(fwd["close"].iloc[-3:], full["close"].iloc[-3:])
    assert np.allclose(ratio["close"].iloc[-3:], full["close"].iloc[-3:])
    # 原有的等比复权历史不变
    assert np.allclose(ratio["close"].iloc[:-3], before_ratio["close"])


def test_incomplete_reference_is_not_reported_as_consistent():
    base = _series(date(2024, 1, 1), date(2024, 6, 30), 50, seed=8)
    res = compare_symbol("JPM.US", _load(base, "JPM.US"), _load(base.tail(1), "JPM.US"))
    assert res.status == "腾讯数据不全" and "腾讯只有 1 天" in res.error


def test_tencent_ignores_system_proxy_unless_configured(monkeypatch):
    import urllib.request

    from prism_trader.data import tencent_source

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")  # 例如 Clash 的系统代理
    monkeypatch.delenv("PRISM_TENCENT_PROXY", raising=False)
    handlers = [h for h in tencent_source._opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert not any(h.proxies for h in handlers)  # 直连：系统代理没有生效

    monkeypatch.setenv("PRISM_TENCENT_PROXY", "http://127.0.0.1:9999")
    handlers = [h for h in tencent_source._opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert handlers[0].proxies == {"http": "http://127.0.0.1:9999", "https": "http://127.0.0.1:9999"}


def test_firewall_block_stops_immediately(monkeypatch):
    import io
    import urllib.error

    from prism_trader.data import tencent_source

    calls = []

    class Opener:
        def open(self, req, timeout):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 501, "Not Implemented", {},
                                         io.BytesIO("出于安全考虑，您的访问被拦截。".encode()))

    monkeypatch.setattr(tencent_source, "_opener", lambda: Opener())
    syms = ["700.HK", "5.HK", "2800.HK"]
    with BarStore(":memory:") as store:
        errors = fetch_reference(store, TencentSource(interval_s=0), syms, date(2024, 1, 1), date(2024, 2, 1))
    assert len(calls) == 1  # 不重试，也不再请求后面的股票
    assert "防火墙" in errors["700.HK"] and errors["2800.HK"].startswith("跳过：腾讯防火墙")


def test_reference_fetch_is_incremental():
    start, end = date(2020, 1, 1), date(2021, 12, 31)
    full = _series(start, end, 40, seed=9)
    fake = FakeTencent({"hk02800": full})
    with BarStore(":memory:") as store:
        fetch_reference(store, TencentSource(get=fake, interval_s=0), ["2800.HK"], start, date(2021, 6, 30))
        n_first = len(fake.urls)
        fake.urls.clear()
        fetch_reference(store, TencentSource(get=fake, interval_s=0), ["2800.HK"], start, end)
        ref = store.load(["2800.HK"], adjust="none", reference=True)["2800.HK"]
    # 第二次只拉 2021-06-20 以后：识别代码 1 次 + 1 段
    assert n_first >= 3 and len(fake.urls) == 2
    assert "2021-06-20" in fake.urls[-1]
    assert len(ref) == len(full)


# ---------------------------------------------------------------- 可疑数据标记


def test_flags_replace_checked_window_and_keep_unchecked():
    from prism_trader.data.xcheck import flags_summary, save_flags

    start, end = date(2024, 1, 1), date(2024, 6, 30)
    raw = _series(start, end, 40, seed=10)
    bad = raw.copy()
    bad.loc[10, ["close", "high"]] *= 1.05
    with BarStore(":memory:") as store:
        store.ingest({"2800.HK": raw.drop(index=[20]), "700.HK": raw}, source="longbridge", adjust="none")
        store.ingest({"2800.HK": bad}, source="tencent", adjust="none", reference=True)
        rep = run_xcheck(store, ["2800.HK", "700.HK"], start=start, end=end, run_at="t", now_utc=NOW,
                         fetch_errors={"700.HK": "ConnectionError: x"})
        store.replace_flags(["700.HK"], start, end, [("700.HK", date(2024, 2, 1), "价格不一致", "旧标记")])
        assert save_flags(store, rep) == 2
        flags = store.flags()
        assert sorted(flags["kind"]) == ["价格不一致", "价格不一致", "长桥缺失"]
        assert "旧标记" in set(flags["detail"])  # 700 这次没核对成，旧标记保留
        assert any("2800.HK：价格不一致 1 天，长桥缺失 1 天" in x for x in flags_summary(flags))

        # 修好以后再核对一次，2800 的标记消失
        store.ingest({"2800.HK": raw}, source="longbridge", adjust="none")
        store.ingest({"2800.HK": raw}, source="tencent", adjust="none", reference=True)
        rep = run_xcheck(store, ["2800.HK"], start=start, end=end, run_at="t", now_utc=NOW)
        assert save_flags(store, rep) == 0
        assert store.flags(["2800.HK"]).empty
        assert len(store.flags(["700.HK"], date(2024, 1, 15), date(2024, 2, 15))) == 1
