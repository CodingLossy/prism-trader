"""腾讯行情（web.ifzq.gtimg.cn）日线，作为长桥的**备用数据源**和**交叉核对源**。

- 免费、无需账号；接口没有官方文档和服务保证，随时可能变化或限流。
- **只用不复权数据**。实测腾讯这个接口返回的"前复权"和不复权完全相同（分红、拆股都没调整，
  例如 AAPL 2020-08-31 拆股当天显示下跌 74%），不能用于计算收益率。
  复权需要的分红拆股信息只来自长桥。
- 两个用途：
  1. 交叉核对：和长桥的不复权价格逐日比对，发现长桥的错漏（``prism-trader xcheck``）。
     核对数据存在单独的 ``ref_bars`` 表，不会混进回测数据。
  2. 备用：长桥拉取失败时补上最新几天的不复权价格，复权价格按长桥最后一次的复权因子顺延
     （见 ``adjust.extend_adjusted``）。
- 不提供每手股数，沿用库里已有的值。
- **默认直连，不走系统代理**：腾讯是国内站点，Clash 之类的系统代理（如 127.0.0.1:7897）
  转发这类请求时可能返回 HTTP 501。确实需要代理时设置环境变量 ``PRISM_TENCENT_PROXY``，
  例如 ``http://127.0.0.1:7897``（可以写进 .env）。

接口格式（日线）::

    GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00700,day,2024-01-01,2024-12-31,640,
    {"code":0,"data":{"hk00700":{"day":[["2024-01-02","290.000","285.400","291.800","283.000","1234567.000"], ...]}}}

每行是 **日期、开、收、高、低、成交量**（注意收盘在最高价前面），后面可能还有其它字段，忽略。
"""

from __future__ import annotations

import json
import logging
import os
import time as _time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from prism_trader.markets import split_symbol

log = logging.getLogger(__name__)

KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,{start},{end},{count},"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
# 每次请求一年；接口单次条数有上限，一年约 250 根，留足余量
_CHUNK_DAYS = 365
_COUNT = 640
# 请求要慢：一口气几百个请求会被腾讯的防火墙拦截（返回"您的访问被拦截"页面）
_REQUEST_INTERVAL_S = 1.0
_RETRIES = 3
# 单次运行默认最多发这么多请求，超限后温和停手（已拉到的数据正常入库，下次从断点续拉）
DEFAULT_MAX_REQUESTS = 200
# 美股交易所后缀识别结果缓存，避免每次运行都重新发探针请求
DEFAULT_CODE_CACHE = Path("data/tencent_codes.json")
_UNSET = object()
# 美股在腾讯的代码带交易所后缀：纳斯达克 .OQ、纽交所 .N、美交所/Arca .AM。
# 后缀不对时接口仍可能返回最新一两天的数据，所以要逐个试、选数据最多的
_US_SUFFIXES = (".OQ", ".N", ".AM", "")
# 识别代码时看最近 30 天，至少要有这么多根才算找对
_RESOLVE_MIN_ROWS = 5

COLUMNS = ["trade_date", "open", "high", "low", "close", "volume", "turnover"]

Getter = Callable[[str], str]


class BlockedError(ConnectionError):
    """被数据源拦截或限流。不重试，也不再请求其它股票，等一段时间后自动解除。"""


class RequestLimitError(BlockedError):
    """达到单次运行的请求数上限，主动暂停请求以免触发拦截；下次运行会增量续拉。"""


def _opener() -> urllib.request.OpenerDirector:
    """默认直连（ProxyHandler({}) 会忽略系统代理）；设置了 PRISM_TENCENT_PROXY 才走代理。"""
    proxy = os.environ.get("PRISM_TENCENT_PROXY", "").strip()
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with _opener().open(req, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        if "拦截" in body or exc.code in (403, 429, 501):
            raise BlockedError(
                f"被腾讯防火墙拦截（HTTP {exc.code}）。通常是短时间请求太多，过几个小时会自动解除；"
                "期间核对会跳过，不影响长桥数据"
            ) from exc
        hint = "（正在通过 PRISM_TENCENT_PROXY 代理访问，试试去掉这个设置直连）" if os.environ.get("PRISM_TENCENT_PROXY") else ""
        raise OSError(f"HTTP {exc.code} {exc.reason}{hint}") from exc


def candidate_codes(symbol: str) -> list[str]:
    """长桥代码 → 腾讯代码候选。``700.HK`` → ``hk00700``；``AAPL.US`` → ``usAAPL.OQ`` 等。"""
    ticker, market = split_symbol(symbol)
    if market.code == "HK":
        return [f"hk{ticker.zfill(5)}"]
    return [f"us{ticker.upper()}{s}" for s in _US_SUFFIXES]


def parse_kline(text: str, code: str) -> list[dict]:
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
    rows = node.get("day")
    if not isinstance(rows, list):
        return []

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
    """接口和 ``LongbridgeSource`` 相同（``daily_bars`` / ``lot_sizes``），但只有不复权数据。"""

    name = "tencent"

    def __init__(
        self,
        get: Getter | None = None,
        interval_s: float = _REQUEST_INTERVAL_S,
        *,
        code_cache_path: Path | None | object = _UNSET,
        max_requests: int | None | object = _UNSET,
    ) -> None:
        self._get = get or _http_get
        self._interval = interval_s
        self._cache_path: Path | None = (
            (DEFAULT_CODE_CACHE if get is None else None) if code_cache_path is _UNSET else code_cache_path  # type: ignore[assignment]
        )
        self._max_requests: int | None = (
            (DEFAULT_MAX_REQUESTS if get is None else None) if max_requests is _UNSET else max_requests  # type: ignore[assignment]
        )
        self.request_count = 0
        self._codes: dict[str, str | None] = self._load_code_cache()

    def _load_code_cache(self) -> dict[str, str | None]:
        if self._cache_path is None or not self._cache_path.exists():
            return {}
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}
        except Exception as exc:  # noqa: BLE001
            log.warning("读取腾讯代码缓存失败（%s）：%s", self._cache_path, exc)
        return {}

    def _save_code_cache(self) -> None:
        if self._cache_path is None:
            return
        valid = {k: v for k, v in self._codes.items() if isinstance(v, str) and v}
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(
                json.dumps(valid, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("写入腾讯代码缓存失败（%s）：%s", self._cache_path, exc)

    def lot_sizes(self, symbols: list[str]) -> dict[str, int]:
        return {}

    def _request(self, code: str, start: date, end: date) -> list[dict]:
        url = KLINE_URL.format(code=code, start=start.isoformat(), end=end.isoformat(), count=_COUNT)
        last_exc: Exception | None = None
        for attempt in range(_RETRIES):
            if self._max_requests is not None and self.request_count >= self._max_requests:
                raise RequestLimitError(
                    f"已达到腾讯单次请求上限（{self._max_requests} 次），暂停剩余股票；下次运行会增量续拉"
                )
            self.request_count += 1
            try:
                text = self._get(url)
                if self._interval:
                    _time.sleep(self._interval)
                return parse_kline(text, code)
            except (ValueError, BlockedError):
                raise
            except Exception as exc:  # noqa: BLE001 - 网络错误重试
                last_exc = exc
                if self._interval:
                    _time.sleep(self._interval * 4 * (attempt + 1))
        raise ConnectionError(f"腾讯接口请求失败（{code}）：{last_exc}") from last_exc

    def resolve(self, symbol: str, end: date | None = None) -> str | None:
        """找到这只股票在腾讯的代码。美股逐个试交易所后缀，选最近 30 天数据最多的。找不到返回 None。"""
        if symbol not in self._codes:
            end = end or date.today()
            best, best_rows = None, 0
            for code in candidate_codes(symbol):
                n = len(self._request(code, end - timedelta(days=30), end))
                if n > best_rows:
                    best, best_rows = code, n
                if n >= 15:  # 一个月十几个交易日都有，就是它了，不必再试
                    break
            if best_rows < _RESOLVE_MIN_ROWS:
                log.warning("%s: 腾讯找不到这只股票的完整数据（试过 %s，最多 %d 根）",
                            symbol, candidate_codes(symbol), best_rows)
                best = None
            self._codes[symbol] = best
            if best is not None:
                self._save_code_cache()
        return self._codes[symbol]

    def daily_bars(self, symbol: str, start: date, end: date, adjust: str = "none") -> pd.DataFrame:
        if adjust != "none":
            raise ValueError(f"腾讯只提供可靠的不复权数据（adjust='none'），收到 {adjust!r}")
        code = self.resolve(symbol, end)
        if code is None:
            return pd.DataFrame(columns=COLUMNS)

        rows: list[dict] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(chunk_start + timedelta(days=_CHUNK_DAYS - 1), end)
            rows += self._fetch_range(code, chunk_start, chunk_end)
            chunk_start = chunk_end + timedelta(days=1)

        df = pd.DataFrame(rows, columns=COLUMNS)
        df = df[(df["trade_date"] >= start) & (df["trade_date"] <= end)]
        return df.drop_duplicates("trade_date").sort_values("trade_date").reset_index(drop=True)

    def _fetch_range(self, code: str, start: date, end: date, depth: int = 0) -> list[dict]:
        """拉一段。接口有单次条数上限，超出时只返回一部分；
        所以返回的数据如果晚于段首或早于段尾半个月以上，就把缺的那部分再请求一次。
        真的没有数据（还没上市、停牌）时补请求返回空，多花一次请求而已。"""
        got = self._request(code, start, end)
        if not got or depth >= 6:
            return got
        first = min(r["trade_date"] for r in got)
        last = max(r["trade_date"] for r in got)
        gap = timedelta(days=15)
        if first > start + gap:
            got = self._fetch_range(code, start, first - timedelta(days=1), depth + 1) + got
        if last < end - gap:
            got = got + self._fetch_range(code, last + timedelta(days=1), end, depth + 1)
        return got
