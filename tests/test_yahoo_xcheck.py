"""Yahoo Finance 核对源、多源 ref_bars 隔离、复权收益率核对、腾讯代码缓存与请求上限。不联网。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from prism_trader.data.store import BarStore
from prism_trader.data.tencent_source import TencentSource
from prism_trader.data.xcheck import compare_symbol, fetch_reference, run_xcheck, save_flags
from prism_trader.data.yahoo_source import YahooSource, parse_chart, yahoo_code
from prism_trader.markets import split_symbol

NOW = pd.Timestamp("2030-01-01", tz="UTC")


def _ts(d: date, tz: str) -> int:
    """生成当地 09:30 的 UTC 时间戳（与 Yahoo 日线 timestamp 口径一致）。"""
    return int(pd.Timestamp(datetime(d.year, d.month, d.day, 9, 30), tz=tz).tz_convert("UTC").timestamp())


def _yahoo_json(
    symbol: str,
    rows: list[tuple[date, float, float, float, float, float, float]],
    *,
    splits: list[tuple[date, float, float]] | None = None,
    dividends: list[tuple[date, float]] | None = None,
) -> str:
    """构造 Yahoo v8/finance/chart JSON。每行为 (date, o, h, l, c, vol, adjclose)。"""
    tz = split_symbol(symbol)[1].tz
    events: dict = {}
    if splits:
        events["splits"] = {
            str(_ts(d, tz)): {"date": _ts(d, tz), "numerator": num, "denominator": den, "splitRatio": f"{num}:{den}"}
            for d, num, den in splits
        }
    if dividends:
        events["dividends"] = {
            str(_ts(d, tz)): {"date": _ts(d, tz), "amount": amt}
            for d, amt in dividends
        }
    return json.dumps({
        "chart": {
            "result": [{
                "meta": {"symbol": yahoo_code(symbol), "exchangeTimezoneName": str(tz)},
                "timestamp": [_ts(r[0], tz) for r in rows],
                "events": events,
                "indicators": {
                    "quote": [{
                        "open": [r[1] for r in rows],
                        "high": [r[2] for r in rows],
                        "low": [r[3] for r in rows],
                        "close": [r[4] for r in rows],
                        "volume": [r[5] for r in rows],
                    }],
                    "adjclose": [{"adjclose": [r[6] for r in rows]}],
                },
            }],
            "error": None,
        }
    })


# ---------------------------------------------------------------- 代码映射与解析


def test_yahoo_code_mapping():
    assert yahoo_code("700.HK") == "0700.HK"
    assert yahoo_code("5.HK") == "0005.HK"
    assert yahoo_code("2800.HK") == "2800.HK"
    assert yahoo_code("AAPL.US") == "AAPL"
    assert yahoo_code("brk.b.US") == "BRK-B"


def test_parse_chart_unsplits_raw_prices_and_builds_ratio():
    # 模拟 2020-08-31 发生了 4:1 拆股：
    # Yahoo 的 quote.close 在拆股前已经除以 4（125 对应真实不复权价 500），拆股日为 129。
    rows = [
        (date(2020, 8, 28), 124.0, 126.0, 123.0, 125.0, 4_000_000.0, 120.0),
        (date(2020, 8, 31), 128.0, 130.0, 127.0, 129.0, 2_000_000.0, 123.84),
    ]
    text = _yahoo_json("AAPL.US", rows, splits=[(date(2020, 8, 31), 4, 1)])
    parsed = parse_chart(text, "AAPL.US")

    # 不复权：拆股前还原回 4 倍价格，成交量还原回 1/4；拆股日不变
    assert parsed.raw[0]["trade_date"] == date(2020, 8, 28)
    assert np.isclose(parsed.raw[0]["close"], 500.0)
    assert np.isclose(parsed.raw[0]["volume"], 1_000_000.0)
    assert np.isclose(parsed.raw[1]["close"], 129.0)
    assert np.isclose(parsed.raw[1]["volume"], 2_000_000.0)

    # 等比前复权：按 adjclose / quote_close 缩放
    assert np.isclose(parsed.ratio[0]["close"], 120.0)
    assert np.isclose(parsed.ratio[1]["close"], 123.84)
    assert np.isclose(parsed.ratio[0]["open"], 124.0 * (120.0 / 125.0))


def test_yahoo_single_request_serves_both_none_and_ratio():
    calls = []
    rows = [
        (date(2024, 1, 2), 100.0, 102.0, 99.0, 101.0, 1_000_000.0, 98.0),
        (date(2024, 1, 3), 101.0, 103.0, 100.0, 102.0, 1_100_000.0, 99.0),
    ]
    payload = _yahoo_json("SPY.US", rows)

    def fake_get(url: str) -> str:
        calls.append(url)
        return payload

    src = YahooSource(get=fake_get, interval_s=0)
    df_none = src.daily_bars("SPY.US", date(2024, 1, 1), date(2024, 1, 31), "none")
    df_ratio = src.daily_bars("SPY.US", date(2024, 1, 1), date(2024, 1, 31), "ratio")
    assert len(calls) == 1
    assert len(df_none) == 2 and len(df_ratio) == 2
    assert np.isclose(df_none["close"].iloc[0], 101.0)
    assert np.isclose(df_ratio["close"].iloc[0], 98.0)

    with pytest.raises(ValueError, match="none"):
        src.daily_bars("SPY.US", date(2024, 1, 1), date(2024, 1, 31), "forward")


def test_yahoo_proxy_configuration(monkeypatch):
    from prism_trader.data import yahoo_source

    monkeypatch.delenv("PRISM_YAHOO_PROXY", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
    handlers = [h for h in yahoo_source._opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert handlers and handlers[0].proxies.get("https") == "http://127.0.0.1:7897"

    monkeypatch.setenv("PRISM_YAHOO_PROXY", "direct")
    handlers = [h for h in yahoo_source._opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert not any(h.proxies for h in handlers)

    monkeypatch.setenv("PRISM_YAHOO_PROXY", "http://127.0.0.1:8888")
    handlers = [h for h in yahoo_source._opener().handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert handlers[0].proxies == {"http": "http://127.0.0.1:8888", "https": "http://127.0.0.1:8888"}


def test_yahoo_429_stops_immediately(monkeypatch):
    from prism_trader.data import yahoo_source

    calls = []

    class Opener:
        def open(self, req, timeout):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limited"))

    monkeypatch.setattr(yahoo_source, "_opener", lambda: Opener())
    with BarStore(":memory:") as store:
        errors = fetch_reference(store, YahooSource(interval_s=0), ["SPY.US", "AAPL.US"], date(2024, 1, 1), date(2024, 2, 1))
    assert len(calls) == 1
    assert "429" in errors["SPY.US"]
    assert errors["AAPL.US"].startswith("跳过：Yahoo限流或拦截")


# ---------------------------------------------------------------- 多核对源隔离与复权核对


def test_multi_source_ref_bars_isolation_and_ratio_xcheck():
    days = [d.date() for d in pd.bdate_range("2024-01-02", "2024-01-19")]
    close = np.linspace(100.0, 110.0, len(days))
    lb_raw = pd.DataFrame({
        "trade_date": days,
        "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
        "volume": 1e6, "turnover": None,
    })
    # 长桥 ratio：假设第 5 天有一次分红复权跳变（+2% 额外总收益），而 Yahoo 没有同步反映
    lb_ratio = lb_raw.copy()
    lb_ratio.loc[:4, ["open", "high", "low", "close"]] *= 0.98

    # 腾讯数据故意改坏第 2 天收盘价
    tc_raw = lb_raw.copy()
    tc_raw.loc[2, ["close", "high"]] *= 1.05

    # Yahoo 数据：不复权与长桥一致，但 adjclose 没有那次 2% 分红调整
    yahoo_rows = [(d, float(c), float(c * 1.01), float(c * 0.99), float(c), 1e6, float(c)) for d, c in zip(days, close)]
    yahoo_src = YahooSource(get=lambda url: _yahoo_json("700.HK", yahoo_rows), interval_s=0)

    with BarStore(":memory:") as store:
        store.ingest({"700.HK": lb_raw}, source="longbridge", adjust="none")
        store.ingest({"700.HK": lb_ratio}, source="longbridge", adjust="ratio")
        store.ingest({"700.HK": tc_raw}, source="tencent", adjust="none", reference=True)

        errors = fetch_reference(store, yahoo_src, ["700.HK"], days[0], days[-1])
        assert errors == {}

        # ref_bars 覆盖表按 source 分开统计
        cov = store.coverage(reference=True)
        assert set(cov["source"]) == {"tencent", "yahoo"}

        # 腾讯核对：只看到腾讯那 1 天不复权价格差异，不受 Yahoo 数据影响
        rep_tc = run_xcheck(store, ["700.HK"], start=days[0], end=days[-1], run_at="t", now_utc=NOW, source="tencent")
        assert rep_tc.symbols[0].price_mismatch_days == 1
        assert rep_tc.symbols[0].adj_days_compared == 0
        assert save_flags(store, rep_tc) == 1

        # Yahoo 核对：不复权完全一致，但抓出第 5 天的复权收益不一致
        rep_yh = run_xcheck(store, ["700.HK"], start=days[0], end=days[-1], run_at="t", now_utc=NOW, source="yahoo")
        assert rep_yh.symbols[0].price_mismatch_days == 0
        assert rep_yh.symbols[0].adj_days_compared == len(days) - 1
        assert rep_yh.symbols[0].adj_mismatch_days == 1
        assert rep_yh.symbols[0].adj_samples[0]["date"] == days[5].isoformat()
        assert "长桥 vs Yahoo" in rep_yh.text()
        assert "复权日收益" in rep_yh.text()
        assert save_flags(store, rep_yh) == 1

        # 两家的标记各自保留，互不覆盖
        flags = store.flags(["700.HK"])
        assert set(flags["source"]) == {"xcheck", "xcheck:yahoo"}
        assert set(flags["kind"]) == {"价格不一致", "复权收益不一致"}


# ---------------------------------------------------------------- 腾讯代码缓存与请求上限


def test_tencent_code_cache_persists_and_skips_probing(tmp_path):
    from tests.test_tencent_xcheck import FakeTencent, _series

    start, end = date(2024, 1, 1), date(2024, 3, 29)
    jpm = _series(start, end, 100.0, seed=1)
    cache_file = tmp_path / "tencent_codes.json"

    fake1 = FakeTencent({"usJPM.N": jpm})
    src1 = TencentSource(get=fake1, interval_s=0, code_cache_path=cache_file, max_requests=None)
    assert src1.resolve("JPM.US", end) == "usJPM.N"
    assert len(fake1.urls) == 2  # .OQ（空）+ .N（命中）
    assert json.loads(cache_file.read_text(encoding="utf-8")) == {"JPM.US": "usJPM.N"}

    # 新实例读取缓存：resolve 不再发任何请求
    fake2 = FakeTencent({"usJPM.N": jpm})
    src2 = TencentSource(get=fake2, interval_s=0, code_cache_path=cache_file, max_requests=None)
    assert src2.resolve("JPM.US", end) == "usJPM.N"
    assert len(fake2.urls) == 0


def test_tencent_max_requests_stops_gracefully():
    from tests.test_tencent_xcheck import FakeTencent, _series

    start, end = date(2024, 1, 1), date(2024, 3, 29)
    hk1 = _series(start, end, 50.0, seed=2)
    hk2 = _series(start, end, 60.0, seed=3)
    fake = FakeTencent({"hk00700": hk1, "hk02800": hk2})

    # 每只港股需要 2 次请求（1 次 resolve + 1 次拉取），上限设为 2：第 1 只成功入库，第 2 只温和跳过
    src = TencentSource(get=fake, interval_s=0, code_cache_path=None, max_requests=2)
    with BarStore(":memory:") as store:
        errors = fetch_reference(store, src, ["700.HK", "2800.HK"], start, end)
        loaded = store.load(["700.HK", "2800.HK"], adjust="none", reference=True, source="tencent")
    assert len(fake.urls) == 2
    assert "700.HK" not in errors and len(loaded["700.HK"]) == len(hk1)
    assert "2800.HK" in errors and "请求上限" in errors["2800.HK"]
    assert loaded["2800.HK"].empty
