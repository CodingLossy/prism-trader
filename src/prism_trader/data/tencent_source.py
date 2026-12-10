"""腾讯行情（web.ifzq.gtimg.cn）日线，作为长桥的**备用数据源**和**交叉核对源**。

- 免费、无需账号；接口没有官方文档和服务保证，随时可能变化或限流，
  所以只做两件事：
  1. 交叉核对：和长桥数据逐日比对，发现长桥的错漏（``prism-trader xcheck``）。
     核对数据存在单独的 ``ref_bars`` 表，不会混进回测数据。
  2. 备用：长桥拉取失败时，``daily`` 自动改用腾讯数据（日报里会标明），
     也可以手动 ``fetch --source tencent``。
- 不提供每手股数，沿用库里已有的值。

接口格式（日线）::

    GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00700,day,2024-01-01,2024-12-31,640,qfq
    {"code":0,"data":{"hk00700":{"qfqday":[["2024-01-02","290.000","285.400","291.800","283.000","1234567.000"], ...]}}}

每行是 **日期、开、收、高、低、成交量**（注意收盘在最高价前面），
后面可能还有其它字段，忽略。不复权时最后一个参数留空，数据在 ``day`` 键下。
"""

from __future__ import annotations

import json
import logging
import time as _time
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta

import pandas as pd

from prism_trader.markets import split_symbol

log = logging.getLogger(__name__)

KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,{start},{end},{count},{fq}"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
# 每次请求一年；接口单次条数有上限，一年约 250 根，留足余量
_CHUNK_DAYS = 365
_COUNT = 640
_REQUEST_INTERVAL_S = 0.25
_RETRIES = 3
# 美股在腾讯的代码带交易所后缀：纳斯达克 .OQ、纽交所 .N、美交所/Arca .AM
_US_SUFFIXES = (".OQ", ".N", ".AM", "")

COLUMNS = ["trade_date", "open", "high", "low", "close", "volume", "turnover"]

Getter = Callable[[str], str]


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - 固定的 https 地址
        return resp.read().decode("utf-8", errors="replace")


def candidate_codes(symbol: str) -> list[str]:
    """长桥代码 → 腾讯代码候选。``700.HK`` → ``hk00700``；``AAPL.US`` → ``usAAPL.OQ`` 等。"""
    ticker, market = split_symbol(symbol)
    if market.code == "HK":
        return [f"hk{ticker.zfill(5)}"]
    return [f"us{ticker.upper()}{s}" for s in _US_SUFFIXES]


def parse_kline(text: str, code: str, adjust: str) -> list[dict]:
    """解析接口返回，得到 [{trade_date, open, high, low, close, volume, turnover}]。

    返回格式不对时抛 ``ValueError``，错误信息里带一段原文，方便排查接口变化。
    """
    start = text.find("{")
    try:
        payload = json.loads(text[start:]) if start >= 0 else None
    except json.JSONDecodeError as exc:
        raise ValueError(f"腾讯返回的不是 JSON：{text[:200]!r}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"腾讯返回格式无法识别：{text[:200]!r}")
    if payload.get("code") not in (0, "0", None):
        raise ValueError(f"腾讯返回错误 code={payload.get('code')} msg={payload.get('msg')!r}")
    node = (payload.get("data") or {}).get(code)
    if not isinstance(node, dict):
        return []  # 代码不存在时 data 里没有这个键，或者是一个字符串
    keys = ("qfqday", "day") if adjust == "forward" else ("day",)
    rows = next((node[k] for k in keys if isinstance(node.get(k), list)), [])

    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        try:
            out.append({
                "trade_date": date.fromisoformat(str(row[0])[:10]),
                "open": float(row[1]),
                "close": float(row[2]),
                "high": float(row[3]),
                "low": float(row[4]),
                "volume": _num(row[5]) if len(row) > 5 else None,
                "turnover": None,
            })
        except (TypeError, ValueError):
            log.warning("%s: 跳过无法解析的一行 %r", code, row[:6])
    return out


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class TencentSource:
    """和 ``LongbridgeSource`` 相同的接口：``daily_bars`` / ``lot_sizes``。"""

    name = "tencent"

    def __init__(self, get: Getter | None = None, interval_s: float = _REQUEST_INTERVAL_S) -> None:
        self._get = get or _http_get
        self._interval = interval_s
        self._codes: dict[str, str | None] = {}

    def lot_sizes(self, symbols: list[str]) -> dict[str, int]:
        return {}

    def _request(self, code: str, start: date, end: date, adjust: str) -> list[dict]:
        url = KLINE_URL.format(code=code, start=start.isoformat(), end=end.isoformat(),
                               count=_COUNT, fq="qfq" if adjust == "forward" else "")
        last_exc: Exception | None = None
        for attempt in range(_RETRIES):
            try:
                text = self._get(url)
                if self._interval:
                    _time.sleep(self._interval)
                return parse_kline(text, code, adjust)
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001 - 网络错误重试
                last_exc = exc
                if self._interval:
                    _time.sleep(self._interval * 4 * (attempt + 1))
        raise ConnectionError(f"腾讯接口请求失败（{code}）：{last_exc}") from last_exc

    def resolve(self, symbol: str, end: date | None = None) -> str | None:
        """找到这只股票在腾讯的代码（美股要试交易所后缀）。找不到返回 None。"""
        if symbol not in self._codes:
            end = end or date.today()
            found = None
            for code in candidate_codes(symbol):
                if self._request(code, end - timedelta(days=30), end, "none"):
                    found = code
                    break
            self._codes[symbol] = found
            if found is None:
                log.warning("%s: 腾讯找不到这只股票（试过 %s）", symbol, candidate_codes(symbol))
        return self._codes[symbol]

    def daily_bars(self, symbol: str, start: date, end: date, adjust: str = "forward") -> pd.DataFrame:
        if adjust not in ("none", "forward"):
            raise ValueError(f"腾讯只提供 none / forward，收到 {adjust!r}")
        code = self.resolve(symbol, end)
        if code is None:
            return pd.DataFrame(columns=COLUMNS)

        rows: list[dict] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(chunk_start + timedelta(days=_CHUNK_DAYS - 1), end)
            rows += self._fetch_range(code, chunk_start, chunk_end, adjust)
            chunk_start = chunk_end + timedelta(days=1)

        df = pd.DataFrame(rows, columns=COLUMNS)
        df = df[(df["trade_date"] >= start) & (df["trade_date"] <= end)]
        return df.drop_duplicates("trade_date").sort_values("trade_date").reset_index(drop=True)

    def _fetch_range(self, code: str, start: date, end: date, adjust: str, depth: int = 0) -> list[dict]:
        """拉一段。接口有单次条数上限，超出时只返回一部分；
        所以返回的数据如果晚于段首或早于段尾半个月以上，就把缺的那部分再请求一次。
        真的没有数据（还没上市、停牌）时补请求返回空，多花一次请求而已。"""
        got = self._request(code, start, end, adjust)
        if not got or depth >= 6:
            return got
        first = min(r["trade_date"] for r in got)
        last = max(r["trade_date"] for r in got)
        gap = timedelta(days=15)
        if first > start + gap:
            got = self._fetch_range(code, start, first - timedelta(days=1), adjust, depth + 1) + got
        if last < end - gap:
            got = got + self._fetch_range(code, last + timedelta(days=1), end, adjust, depth + 1)
        return got
