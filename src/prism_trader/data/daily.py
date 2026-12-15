"""One explicit daily price basis per research run. Local files never enter BarStore."""

import csv
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from prism_trader.data.store import BarStore, validate_bars
from prism_trader.markets import close_timestamp, split_symbol
from prism_trader.minutes import market_zone

PRICES = ["open", "high", "low", "close"]
REQUIRED = ["symbol", "trade_date", "source", "adjust", *PRICES]


@dataclass(frozen=True)
class DailySource:
    source: str = "derived"
    adjust: str = "ratio"
    kind: str = "duckdb"
    bars: dict | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", self.source):
            raise ValueError("日线来源应为简短标识")
        if self.adjust not in ("ratio", "forward"):
            raise ValueError("日频研究只接受 ratio 或 forward 复权日线")

    @classmethod
    def from_file(cls, path: Path):
        kind = path.suffix.lower().lstrip(".")
        if kind == "csv" and path.is_file():
            with path.open(encoding="utf-8-sig", newline="") as stream:
                header = next(csv.reader(stream), [])
                if len(header) != len(set(header)):
                    raise ValueError("CSV 含重复列名")
                stream.seek(0)
                rows = pd.read_csv(stream, dtype=str, keep_default_na=False)
                if not isinstance(rows.index, pd.RangeIndex):
                    raise ValueError("CSV 列数与表头不符")
        elif kind == "parquet" and path.is_file():
            rows = pd.read_parquet(path, engine="pyarrow")
        else:
            raise ValueError("请选择本地 CSV 或 Parquet 文件")
        if rows.empty or not set(REQUIRED) <= set(rows) or not rows.columns.is_unique:
            raise ValueError("日线文件不能为空，必需列：" + ",".join(REQUIRED))
        rows = rows.reset_index(drop=True)
        for name in ("source", "adjust"):
            if rows[name].nunique(dropna=False) != 1 or not isinstance(rows[name].iloc[0], str):
                raise ValueError(f"整份文件必须只有一个 {name}")
        bars = {}
        result = cls(rows.source.iloc[0], rows.adjust.iloc[0], kind, bars)
        if "frequency" in rows and not rows.frequency.eq("1d").fillna(False).all():
            raise ValueError("只支持 1d 日线")
        if rows.symbol.isna().any():
            raise ValueError("缺少股票代码")
        dates = rows.trade_date
        if not pd.api.types.is_datetime64_any_dtype(dates):
            if not dates.astype(str).str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
                raise ValueError("trade_date 必须使用交易所当地日期 YYYY-MM-DD")
        dates = pd.to_datetime(dates, format="%Y-%m-%d")
        if dates.dt.tz is not None or not dates.eq(dates.dt.normalize()).all():
            raise ValueError("日线日期不能含时间或时区")
        rows["trade_date"] = dates.dt.date
        for col in [*PRICES, "volume", "turnover"]:
            if col in rows:
                if pd.api.types.is_bool_dtype(rows[col]):
                    raise ValueError(f"{col} 不能是布尔值")
                rows[col] = pd.to_numeric(rows[col], errors="raise").astype(float)
                if not np.isfinite(rows[col]).all() or (rows[col] < 0).any():
                    raise ValueError(f"{col} 存在无效数值")
        for symbol, group in rows.groupby("symbol", observed=True):
            if not isinstance(symbol, str):
                raise ValueError("股票代码必须为字符串")
            market_zone(symbol)
            _, market = split_symbol(symbol)
            clean, issues = validate_bars(symbol, group)
            if issues:
                raise ValueError(f"{symbol} {issues[0][1]} 日线重复或不符合 OHLC / 交易日规则")
            frame = clean[PRICES].copy()
            frame.index = pd.DatetimeIndex([close_timestamp(d, market) for d in clean.trade_date])
            bars[symbol] = frame.sort_index()
        return result

    def describe(self):
        return dict(frequency="1d", kind=self.kind, source=self.source, adjust=self.adjust)

    def available(self, db):
        return self.bars is not None or Path(db).is_file()

    def load(self, db, symbols, *, as_of, end=None):
        if self.bars is None:
            with BarStore(db, read_only=True) as store:
                frames = store.load(symbols, source=self.source, adjust=self.adjust, end=end, as_of=as_of)
                flags = store.flags(symbols, end=end)
        else:
            flags = pd.DataFrame(columns=["symbol", "trade_date"])
            frames = {}
            for symbol in symbols:
                frame = self.bars.get(symbol)
                if frame is None:
                    frame = pd.DataFrame(columns=PRICES, index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
                cutoff = as_of
                if end is not None:
                    cutoff = min(as_of, close_timestamp(end, split_symbol(symbol)[1]))
                frames[symbol] = frame.loc[frame.index <= cutoff].copy()
        sessions = {}
        for symbol, frame in frames.items():
            values = frame[PRICES].to_numpy()
            if not np.isfinite(values).all() or (values <= 0).any():
                raise ValueError("复权行情含非正价格或非有限值，暂停研究")
            market = split_symbol(symbol)[1].code
            sessions.setdefault(market, set()).update(frame.index)
        # Aggregate counts only: journal reports must not disclose the symbols.
        latest = [f.index[-1] for f in frames.values() if not f.empty]
        missing = sum(len(sessions[split_symbol(s)[1].code]) - len(f) for s, f in frames.items())
        info = dict(self.describe(), as_of=as_of.isoformat(), requested=len(frames),
                    end=str(end) if end is not None else None, missing_vs_market_union=missing,
                    available=len(latest), rows=sum(map(len, frames.values())),
                    oldest_last_close=min(latest).isoformat() if latest else None,
                    latest_close=max(latest).isoformat() if latest else None,
                    flagged=len(flags) if self.bars is None else None)
        return frames, flags, info


def daily_source(path=None, source=None, adjust=None):
    if path is not None:
        if source is not None or adjust is not None:
            raise ValueError("文件已声明来源和复权口径，不允许覆盖")
        return DailySource.from_file(path)
    return DailySource(source if source is not None else "derived", adjust if adjust is not None else "ratio")
