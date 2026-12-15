"""Local-only review of a mobile journal backup. Never infer trades from free text."""

import json
import math
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from statistics import median

import numpy as np
import pandas as pd

from prism_trader.data.store import BarStore
from prism_trader.markets import open_timestamp, split_symbol

BENCHMARK = {"US": "SPY.US", "HK": "2800.HK"}
HORIZONS = (1, 5, 20)
OUTCOMES = ("支持", "反驳", "证据不足")


def read_backup(path, now_ms):
    """Validate the mobile schema, retaining only metadata needed for the report."""
    try:
        with path.open("rb") as file:
            raw = file.read(2_097_153)
        if len(raw) > 2_097_152:
            raise ValueError("日记备份超过 2 MiB")
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("无法读取日记备份，请检查文件与 JSON 格式") from exc
    if not isinstance(data, dict) or data.get("schema") != "prism.journal.backup.v1":
        raise ValueError("需要 prism.journal.backup.v1 格式的备份")
    entries = data.get("entries")
    if not isinstance(entries, list) or len(entries) > 200:
        raise ValueError("备份应包含最多 200 条日记")

    def text(value):
        return isinstance(value, str) and value.strip() and len(value) <= 500

    seen = set()
    rows = []
    for number, item in enumerate(entries, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {number} 条日记格式无效")
        sym, at = item.get("symbol"), item.get("at")
        if (not isinstance(sym, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,21}\.(US|HK)", sym)
                or type(at) is not int or not 0 <= at <= now_ms
                or not text(item.get("thesis")) or not text(item.get("counter")) or "review" not in item):
            raise ValueError(f"第 {number} 条日记字段或时间无效")
        if (sym, at) in seen:
            raise ValueError(f"第 {number} 条与先前日记重复，请先在客户端合并备份")
        seen.add((sym, at))
        review = item["review"]
        if review is not None and (
                not isinstance(review, dict) or review.get("outcome") not in OUTCOMES
                or not text(review.get("evidence")) or type(review.get("at")) is not int
                or not at <= review["at"] <= now_ms):
            raise ValueError(f"第 {number} 条复盘字段或时间无效")
        rows.append((at, number, sym, review["outcome"] if review else None))
    return sorted(rows)


def window(stock, base):
    """Column order is open, high, low, close. All bars must be usable."""
    for prices in (stock, base):
        if not np.isfinite(prices).all() or (prices <= 0).any():
            return {"status": "gap"}
        o, h, l, c = prices.T
        if (h < np.maximum(o, c)).any() or (l > np.minimum(o, c)).any():
            return {"status": "gap"}
    entry = stock[0, 0]
    move = stock[-1, 3] / entry - 1
    benchmark = base[-1, 3] / base[0, 0] - 1
    return dict(status="settled", change=float(move), benchmark_change=float(benchmark),
                excess=float(move-benchmark), high_from_open=float(stock[:, 1].max()/entry-1),
                low_from_open=float(stock[:, 2].min()/entry-1))


def review(rows, frames, now_ms, details=False):
    outcomes = Counter(row[3] for row in rows)
    result = dict(schema="prism.journal.review.v1", total=len(rows), unit="decimal",
                  reviewed=len(rows)-outcomes[None], unreviewed=outcomes[None],
                  outcomes={name: outcomes[name] for name in OUTCOMES}, markets={},
                  due20=[], data_mode="latest_revisions")
    if details:
        result["entries"] = []
    for market, ref in BENCHMARK.items():
        group = [row for row in rows if row[2].endswith("." + market)]
        if not group:
            continue
        symbols = {row[2] for row in group} | {ref}
        dates = sorted({day for sym in symbols for day in frames[sym].index})
        zone = split_symbol(ref)[1]
        opens = [open_timestamp(day, zone).value // 1_000_000 for day in dates]
        prices = {sym: frames[sym].reindex(dates)[["open", "high", "low", "close"]].to_numpy(float)
                  for sym in symbols}
        counts = {n: Counter() for n in HORIZONS}
        excess = defaultdict(list)
        reserved = {}
        for at, number, symbol, outcome in group:
            start = bisect_right(opens, at)
            item = dict(number=number, symbol=symbol, age_days=(now_ms-at)//86_400_000, windows={})
            for n in HORIZONS:
                end = start+n
                if frames[ref].empty or frames[symbol].empty:
                    info = dict(status="missing_prices")
                elif not start:
                    info = dict(status="outside_history")
                elif end > len(dates):
                    info = dict(status="pending")
                else:
                    info = window(prices[symbol][start:end], prices[ref][start:end])
                    info.update(first=dates[start].isoformat(), last=dates[end-1].isoformat())
                counts[n][info["status"]] += 1
                if info["status"] == "settled":
                    include = start >= reserved.get((symbol, n), 0)
                    info["included"] = include
                    if include:
                        reserved[symbol, n] = end
                        excess[n].append(info["excess"])
                    if n == 20 and outcome is None:
                        result["due20"].append(number)
                item["windows"][str(n)] = info
            if details:
                result["entries"].append(item)
        periods = {}
        for n in HORIZONS:
            values = excess[n]
            periods[str(n)] = dict(counts=dict(counts[n]), nonoverlapping=len(values),
                                   median_excess=median(values) if len(values) >= 5 else None)
        result["markets"][market] = dict(benchmark=ref, windows=periods,
                                         last_session=dates[-1].isoformat() if dates else None)
    result["due20"].sort()
    return result


def run(db, backup, details=False):
    now = pd.Timestamp.now(tz="UTC")
    now_ms = now.value // 1_000_000
    rows = read_backup(backup, now_ms)
    if not rows:
        return review([], {}, now_ms, details)
    if not db.is_file():
        raise ValueError("本地行情库不存在")
    symbols = {row[2] for row in rows}
    symbols.update(BENCHMARK[s.rsplit(".", 1)[1]] for s in list(symbols))
    with BarStore(db, read_only=True) as store:
        frames = store.load(sorted(symbols), adjust="ratio", source="derived", as_of=now)
        flags = store.flags(sorted(symbols))
    for symbol, frame in frames.items():
        frame.index = pd.Index(frame.index.tz_convert(split_symbol(symbol)[1].tz).date)
        marked = pd.to_datetime(flags.loc[flags.symbol == symbol, "trade_date"]).dt.date
        frame.loc[frame.index.isin(marked), :] = math.nan
    return review(rows, frames, now_ms, details)
