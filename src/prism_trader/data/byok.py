"""Collector-only credentials. Materialize a single validated daily snapshot."""

import json
import os
import re
import tempfile
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pandas as pd

from prism_trader.data.adjust import ratio_adjust
from prism_trader.data.daily import DailySource, PRICES
from prism_trader.markets import close_timestamp, split_symbol
from prism_trader.minutes import market_zone

MAX_BYTES = 8 * 1024 * 1024


class SourceError(ValueError):
    """Only fixed messages, never raw provider errors or URLs."""


class DailyAPI:
    def __init__(self):
        url = urlsplit(os.environ.get("PRISM_DAILY_URL", ""))
        if (url.scheme != "https" or not url.hostname or url.username is not None or
                url.query or url.fragment or url.path.startswith("//")):
            raise SourceError("请设置不含凭据、查询参数或片段的 PRISM_DAILY_URL（HTTPS）")
        self.url = url
        self.key = os.environ.get("PRISM_DAILY_KEY", "")
        if not re.fullmatch(r"[!-~]{1,2048}", self.key):
            raise SourceError("请设置 PRISM_DAILY_KEY")
        label = os.environ.get("PRISM_DAILY_SOURCE", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", label):
            raise SourceError("请设置公开来源标识 PRISM_DAILY_SOURCE")
        self.source = "api." + label

    def fetch(self, symbol, start, end):
        query = urlencode(dict(symbol=symbol, start=start, end=end, frequency="1d", adjust="ratio"))
        # A single HTTPS request. Never forward credentials to a redirect target.
        client = HTTPSConnection(self.url.hostname, self.url.port, timeout=20)
        try:
            client.request("GET", (self.url.path or "/") + "?" + query,
                           headers={"Authorization": "Bearer " + self.key, "Accept": "application/json"})
            response = client.getresponse()
            if response.status in (401, 403):
                raise SourceError("请检查 PRISM_DAILY_KEY 和行情授权")
            if response.status == 429:
                raise SourceError("日线服务限流，请稍后重试")
            if response.status != 200:
                raise SourceError("日线接口未返回成功状态，不跟随跳转")
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise SourceError("单只标的的日线响应超过 8 MiB")
            payload = json.loads(body)
        finally:
            client.close()
        if (payload.get("symbol") != symbol or payload.get("adjust") != "ratio" or
                payload.get("frequency") != "1d" or not isinstance(payload.get("bars"), list)):
            raise SourceError("日线响应的标的、频率或复权口径不符")
        fields = {"trade_date", *PRICES}
        if any(not isinstance(row, dict) or set(row) != fields or
               not isinstance(row["trade_date"], str) or
               not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["trade_date"]) or
               any(type(row[key]) not in (float, int) for key in PRICES) for row in payload["bars"]):
            raise SourceError("日线字段不符")
        return pd.DataFrame(payload["bars"])


class LongbridgeDaily:
    source = "longbridge.ratio"

    def __init__(self):
        from prism_trader.data.longbridge_source import LongbridgeSource

        self.client = LongbridgeSource()

    def fetch(self, symbol, start, end):
        market = split_symbol(symbol)[1]
        forward = self.client.daily_bars(symbol, start, end, "forward").set_index("trade_date")
        raw = pd.DataFrame()
        if market.code == "HK":
            raw = self.client.daily_bars(symbol, start, end, "none").set_index("trade_date")
            if not raw.index.equals(forward.index):
                raise SourceError("港股两种口径的日期不一致")
        return ratio_adjust(raw, forward, market.code).reset_index()


def sync(provider, symbols, start: date, end: date, output: Path, replace=False):
    if start > end or output.suffix.lower() != ".parquet":
        raise ValueError("请检查日期范围及 .parquet 输出路径")
    if output.is_symlink() or (output.exists() and not replace):
        raise ValueError("输出已存在或为符号链接。刷新已有快照请显式指定 --replace")
    names = list(dict.fromkeys(s.strip().upper() for s in symbols))
    if not names or provider not in ("api", "longbridge"):
        raise ValueError("请选择数据源及研究标的")
    for name in list(names):
        market_zone(name)
        benchmark = "SPY.US" if name.endswith(".US") else "2800.HK"
        if benchmark not in names:
            names.append(benchmark)
    try:
        client = DailyAPI() if provider == "api" else LongbridgeDaily()
    except SourceError:
        raise
    except Exception:
        raise ValueError("行情源初始化失败，请检查采集机环境变量和行情权限") from None
    now = pd.Timestamp(datetime.now(UTC))
    frames = []
    for symbol in names:
        try:
            market = split_symbol(symbol)[1]
            today = now.tz_convert(market.tz).date()
            last = today if close_timestamp(today, market) <= now else today - timedelta(days=1)
            cutoff = min(last, end)
            if cutoff < start:
                raise SourceError("没有已收盘日线")
            frame = client.fetch(symbol, start, cutoff)[["trade_date", *PRICES]].copy()
            frame["trade_date"] = pd.to_datetime(frame.trade_date, format="%Y-%m-%d").dt.date
            if frame.empty or not frame.trade_date.between(start, cutoff).all():
                raise SourceError("无数据或交易日超出请求范围")
            frames.append(frame.assign(symbol=symbol, source=client.source, adjust="ratio", frequency="1d"))
        except SourceError as exc:
            raise ValueError(f"{symbol}：{exc}") from None
        except Exception:
            # Provider exceptions may contain request headers, identifiers or payloads.
            raise ValueError(f"{symbol} 拉取失败，请检查授权、日期和日线接口格式") from None
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".parquet", delete=False) as temp:
        path = Path(temp.name)
    try:
        try:
            pd.concat(frames, ignore_index=True).to_parquet(path, index=False)
            daily = DailySource.from_file(path)
            _, _, info = daily.load(None, names, as_of=now, end=end)
        except Exception:
            raise ValueError("日线校验失败，未更新文件") from None
        if replace and output.exists():
            old = DailySource.from_file(output)
            if (old.source != daily.source or old.adjust != daily.adjust or
                    set(old.bars) != set(daily.bars) or any(
                        not f.index.isin(daily.bars[s].index).all() for s, f in old.bars.items())):
                raise ValueError("来源、标的或历史覆盖范围变化，请使用新文件名")
            os.replace(path, output)
        elif os.name == "nt":
            # Windows rename fails if the destination was created concurrently.
            os.rename(path, output)
        else:
            os.link(path, output)
        return info
    finally:
        path.unlink(missing_ok=True)
