"""Yahoo Finance（query1.finance.yahoo.com/v8/finance/chart）日线，作为长桥的第二个**交叉核对源**。

- 免费、无需账号；非官方接口，可能限流（HTTP 429）或改版。
- 单只股票一个请求即可拉取全区间日线（66 只股票只需 66 个请求），并附带分红、拆股事件与复权收盘价
  （``adjclose``），可以同时核对：
  1. 不复权价格（``adjust="none"``）：Yahoo 返回的 ``quote`` OHLC 默认已经按拆股调整，本模块结合
     ``events.splits`` 还原为真正的不复权价格，再与长桥不复权日线比对。
  2. 等比前复权收益率（``adjust="ratio"``）：用 ``adjclose`` 换算等比前复权日线，与长桥重建的
     ``ratio`` 序列比对，独立核对分红与拆股复权。
- **默认走系统代理**（适配 Clash 等代理工具），与腾讯默认直连相反。如需覆盖或强制直连，设置环境变量
  ``PRISM_YAHOO_PROXY``（例如 ``http://127.0.0.1:7897``，或设为 ``direct`` / 空字符串表示直连）。
"""

from __future__ import annotations

import json
import logging
import os
import time as _time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from prism_trader.data.tencent_source import BlockedError
from prism_trader.markets import split_symbol

log = logging.getLogger(__name__)

CHART_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{code}"
    "?period1={period1}&period2={period2}&interval=1d&events=div,splits"
)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}
_REQUEST_INTERVAL_S = 0.4
_RETRIES = 3

COLUMNS = ["trade_date", "open", "high", "low", "close", "volume", "turnover"]

Getter = Callable[[str], str]


@dataclass
class ParsedChart:
    raw: list[dict]
    ratio: list[dict]
    splits: list[tuple[date, float]]
    dividends: list[tuple[date, float]]


def _opener() -> urllib.request.OpenerDirector:
    """默认走系统代理；设置了 PRISM_YAHOO_PROXY 时按该设置覆盖（空值或 direct 表示直连）。"""
    if "PRISM_YAHOO_PROXY" in os.environ:
        proxy = os.environ["PRISM_YAHOO_PROXY"].strip()
        if not proxy or proxy.lower() in ("direct", "none"):
            return urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with _opener().open(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise BlockedError(
                f"被 Yahoo Finance 限流或拦截（HTTP {exc.code}）。稍后再试；期间核对会跳过，不影响长桥数据"
            ) from exc
        if exc.code == 404:
            return json.dumps({"chart": {"result": None, "error": {"code": "Not Found", "description": "404"}}})
        hint = "（可检查系统代理或 PRISM_YAHOO_PROXY 设置）"
        raise OSError(f"HTTP {exc.code} {exc.reason}{hint}") from exc


def yahoo_code(symbol: str) -> str:
    """长桥代码 → Yahoo 代码。``700.HK`` → ``0700.HK``；``AAPL.US`` → ``AAPL``；``BRK.B.US`` → ``BRK-B``。"""
    ticker, market = split_symbol(symbol)
    if market.code == "HK":
        return f"{ticker.zfill(4)}.HK"
    return ticker.upper().replace(".", "-")


def _to_float(val) -> float | None:
    if val is None:
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else out


def _ts_to_date(ts: int | float, tz_name: str) -> date:
    return pd.Timestamp(int(ts), unit="s", tz="UTC").tz_convert(tz_name).date()


def parse_chart(text: str, symbol: str) -> ParsedChart:
    """解析 Yahoo chart JSON，返回不复权日线（按拆股还原）、等比前复权日线及拆股/分红事件。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Yahoo 返回的不是 JSON：{text[:200]!r}") from exc
    if not isinstance(payload, dict) or "chart" not in payload:
        raise ValueError(f"Yahoo 返回格式无法识别：{text[:200]!r}")

    chart = payload.get("chart") or {}
    err = chart.get("error")
    results = chart.get("result")
    if not results:
        if isinstance(err, dict) and err.get("code") == "Not Found":
            return ParsedChart([], [], [], [])
        if err:
            raise ValueError(f"Yahoo 返回错误：{err}")
        return ParsedChart([], [], [], [])

    res = results[0]
    meta = res.get("meta") or {}
    _, market = split_symbol(symbol)
    tz_name = meta.get("exchangeTimezoneName") or market.tz

    timestamps = res.get("timestamp") or []
    indicators = res.get("indicators") or {}
    quotes = indicators.get("quote") or []
    if not timestamps or not quotes:
        return ParsedChart([], [], [], [])

    q = quotes[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    volumes = q.get("volume") or []

    adj_nodes = indicators.get("adjclose") or []
    adj_closes = adj_nodes[0].get("adjclose") if adj_nodes and isinstance(adj_nodes[0], dict) else None

    events = res.get("events") or {}
    splits: list[tuple[date, float]] = []
    for item in (events.get("splits") or {}).values():
        if not isinstance(item, dict):
            continue
        num = _to_float(item.get("numerator"))
        den = _to_float(item.get("denominator"))
        ts = item.get("date")
        if ts is not None and num and den and num > 0 and den > 0:
            splits.append((_ts_to_date(ts, tz_name), num / den))
    splits.sort(key=lambda x: x[0])

    dividends: list[tuple[date, float]] = []
    for item in (events.get("dividends") or {}).values():
        if not isinstance(item, dict):
            continue
        amt = _to_float(item.get("amount"))
        ts = item.get("date")
        if ts is not None and amt is not None and amt > 0:
            dividends.append((_ts_to_date(ts, tz_name), amt))
    dividends.sort(key=lambda x: x[0])

    raw_rows: list[dict] = []
    ratio_rows: list[dict] = []
    for idx, ts in enumerate(timestamps):
        o = _to_float(opens[idx]) if idx < len(opens) else None
        h = _to_float(highs[idx]) if idx < len(highs) else None
        lo = _to_float(lows[idx]) if idx < len(lows) else None
        c = _to_float(closes[idx]) if idx < len(closes) else None
        if o is None or h is None or lo is None or c is None or o <= 0 or h <= 0 or lo <= 0 or c <= 0:
            continue
        d = _ts_to_date(ts, tz_name)
        v = _to_float(volumes[idx]) if idx < len(volumes) else None

        # Yahoo 的 quote OHLC 已经做了拆股调整；还原为真正的不复权价格（乘以该日之后的累计拆股倍数）
        unsplit = 1.0
        for split_date, ratio in splits:
            if d < split_date:
                unsplit *= ratio
        raw_vol = (v / unsplit) if v is not None else None
        raw_rows.append({
            "trade_date": d,
            "open": o * unsplit,
            "high": h * unsplit,
            "low": lo * unsplit,
            "close": c * unsplit,
            "volume": raw_vol,
            "turnover": None,
        })

        adj_c = _to_float(adj_closes[idx]) if adj_closes is not None and idx < len(adj_closes) else None
        if adj_c is not None and adj_c > 0:
            factor = adj_c / c
            ratio_rows.append({
                "trade_date": d,
                "open": o * factor,
                "high": h * factor,
                "low": lo * factor,
                "close": adj_c,
                "volume": raw_vol,
                "turnover": None,
            })

    return ParsedChart(raw=raw_rows, ratio=ratio_rows, splits=splits, dividends=dividends)


class YahooSource:
    """Yahoo Finance 日线核对源。单次请求获取全区间不复权（拆股还原后）与等比前复权（adjclose）。"""

    name = "yahoo"
    single_request_history = True
    supports_ratio = True

    def __init__(self, get: Getter | None = None, interval_s: float = _REQUEST_INTERVAL_S) -> None:
        self._get = get or _http_get
        self._interval = interval_s
        self._cache: dict[tuple[str, date], ParsedChart] = {}

    def lot_sizes(self, symbols: list[str]) -> dict[str, int]:
        return {}

    def _fetch_chart(self, symbol: str, start: date, end: date) -> ParsedChart:
        key = (symbol, start)
        if key in self._cache:
            return self._cache[key]

        code = yahoo_code(symbol)
        # 拉到 max(end, today) 以确保拿到 start 到今天之间所有拆股事件，否则历史拆股还原会遗漏
        fetch_end = max(end, date.today()) + timedelta(days=2)
        p1 = max(0, int(datetime.combine(start - timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc).timestamp()))
        p2 = int(datetime.combine(fetch_end, datetime.max.time(), tzinfo=timezone.utc).timestamp())
        url = CHART_URL.format(code=code, period1=p1, period2=p2)

        last_exc: Exception | None = None
        for attempt in range(_RETRIES):
            try:
                text = self._get(url)
                if self._interval:
                    _time.sleep(self._interval)
                parsed = parse_chart(text, symbol)
                self._cache[key] = parsed
                return parsed
            except (ValueError, BlockedError):
                raise
            except Exception as exc:  # noqa: BLE001 - 网络错误重试
                last_exc = exc
                if self._interval:
                    _time.sleep(self._interval * 4 * (attempt + 1))
        raise ConnectionError(f"Yahoo 接口请求失败（{code}）：{last_exc}") from last_exc

    def daily_bars(self, symbol: str, start: date, end: date, adjust: str = "none") -> pd.DataFrame:
        if adjust not in ("none", "ratio"):
            raise ValueError(f"Yahoo 只提供 'none'（不复权）和 'ratio'（等比前复权），收到 {adjust!r}")
        parsed = self._fetch_chart(symbol, start, end)
        rows = parsed.raw if adjust == "none" else parsed.ratio
        if not rows:
            return pd.DataFrame(columns=COLUMNS)
        df = pd.DataFrame(rows, columns=COLUMNS)
        df = df[(df["trade_date"] >= start) & (df["trade_date"] <= end)]
        return df.drop_duplicates("trade_date", keep="last").sort_values("trade_date").reset_index(drop=True)
