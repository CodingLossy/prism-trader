"""Read-only post-discovery event study. Never pool live observations with SEC backfills."""

import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from prism_trader import sec
from prism_trader.data.daily import DailySource
from prism_trader.markets import open_timestamp, split_symbol
from prism_trader.minutes import market_zone
from prism_trader.research.probability import block_interval
from prism_trader.watch import events, insights

HORIZONS = (1, 5, 20)
FORMS = ("10-Q", "10-K", "8-K")
GUIDE = (
    "按来源、主题和期限列出样本数、排除原因和基准。CAR 是累计异常收益，不是交易收益或因果证据。"
    "历史申报接受时间不代表系统当时已发现。样本不足时不要推算概率，不得从标题推断正文或提供买卖建议。"
)


def observations(path, symbol, now):
    """Use the first timely observation; repeated stories never create extra same-session samples."""
    excluded = Counter()
    records = []
    seen = set()
    zone = market_zone(symbol)
    with closing(events.readonly(path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT title,category,url,published,first_seen FROM observations
            WHERE symbol=? AND first_seen<=? ORDER BY first_seen,event_id""", (symbol, now.timestamp()))
        for row in rows:
            timing = insights.timing(row)
            if timing != "timely":
                excluded[timing] += 1
                continue
            title = " ".join((row["title"] or "").split()).casefold()
            if not title:
                excluded["empty_title"] += 1
                continue
            key = (datetime.fromtimestamp(row["published"], zone).date(), title)
            if row["category"] == "官方公告" and row["url"]:
                key = ("filing", row["url"])
            if key in seen:
                excluded["duplicate"] += 1
                continue
            seen.add(key)
            topic = insights.topic(row)
            if topic == "其他":
                excluded["unclassified"] += 1
                continue
            records.append((row["first_seen"], topic))
    return records, dict(excluded)


def filings(path, cik, form, now):
    if form not in FORMS:
        raise ValueError("仅支持 10-Q、10-K 或 8-K")
    cutoff = now.isoformat(timespec="microseconds")
    with closing(events.readonly(path)) as db:
        rows = db.execute("""SELECT MIN(f.accepted) FROM sec_filings f
            JOIN sec_batches b ON b.batch=f.batch
            WHERE b.cik=? AND b.source='data.sec.gov' AND b.observed<=?
              AND f.form=? AND f.accepted<=?
            GROUP BY f.accession ORDER BY 1""", (sec.cik_number(cik), cutoff, form, cutoff))
        return [(datetime.fromisoformat(sec.utc(stamp)).timestamp(), form) for stamp, in rows]


def fit(pairs):
    """Daily simple returns, columns stock and benchmark. Missing pairs are omitted."""
    valid = pairs[np.isfinite(pairs).all(axis=1)]
    if len(valid) < 80 or valid[:, 1].var() <= 1e-14:
        return None
    x = np.column_stack([np.ones(len(valid)), valid[:, 1]])
    return np.linalg.lstsq(x, valid[:, 0], rcond=None)[0]


def statistics(values):
    n = len(values)
    if n < 5:
        return dict(status="insufficient", n=n)
    x = np.asarray(values)
    return dict(status="available", n=n, mean_car=float(x[:, 0].mean()),
                median_car=float(np.median(x[:, 0])), positive_fraction=float((x[:, 0] > 0).mean()),
                mean_market_adjusted=float(x[:, 1].mean()), mean_car95=block_interval(x[:, 0]))


def study(records, opens, closes, opening_times):
    """Inputs have identical session rows. Leave five pre-entry sessions out of each fit."""
    intraday = closes / opens - 1
    daily = np.full_like(intraday, np.nan)
    daily[1:] = closes[1:] / closes[:-1] - 1
    grouped = defaultdict(list)
    for timestamp, topic in sorted(records):
        entry = int(np.searchsorted(opening_times, timestamp, side="right"))
        grouped[topic].append(entry)
    result = {}
    for topic, entries in grouped.items():
        windows = {}
        for horizon in HORIZONS:
            excluded = Counter()
            samples = []
            next_allowed = 0
            for entry in entries:
                end = entry + horizon
                if entry < 126:
                    excluded["short_history"] += 1
                    continue
                if end > len(opens):
                    excluded["pending"] += 1
                    continue
                if entry < next_allowed:
                    excluded["overlap"] += 1
                    continue
                # Reserve the window before inspecting its outcome.
                next_allowed = end
                train = slice(entry-125, entry-5)
                first = fit(intraday[train])
                rest = fit(daily[train]) if horizon > 1 else None
                if first is None or (horizon > 1 and rest is None):
                    excluded["insufficient_fit"] += 1
                    continue
                path = np.vstack([intraday[entry], daily[entry+1:end]])
                if not np.isfinite(path).all():
                    excluded["price_gap"] += 1
                    continue
                expected = first[0] + first[1]*path[0, 1]
                if rest is not None:
                    expected += (horizon-1)*rest[0] + rest[1]*path[1:, 1].sum()
                stock, benchmark = path.sum(axis=0)
                samples.append((stock-expected, stock-benchmark))
            windows[str(horizon)] = dict(statistics(samples), excluded=dict(excluded))
        result[topic] = dict(events=len(entries), windows=windows)
    return result


def run(db, symbol, form=None, *, mapping=None, daily=DailySource()):
    symbol = symbol.strip().upper()
    market_zone(symbol)
    _, market = split_symbol(symbol)
    benchmark = {"US": "SPY.US", "HK": "2800.HK"}[market.code]
    if symbol == benchmark:
        raise ValueError("研究对象不能与基准相同")
    now = datetime.now(timezone.utc)
    try:
        if form is not None:
            if market.code != "US" or mapping is None:
                raise ValueError("SEC 申报仅支持配置了 CIK 的美股")
            cik = sec._parse(mapping.read_bytes()).get(symbol)
            if not cik:
                raise ValueError("未配置该股票的 CIK")
            records = filings(db.parent / "sec.sqlite", cik, form, now)
            excluded = {}
        else:
            records, excluded = observations(db.parent / "observations.sqlite", symbol, now)
    except (OSError, sqlite3.Error) as exc:
        raise ValueError("请检查本地事件归档、SEC 数据库或 CIK 配置") from exc
    report = dict(schema="prism.event-study.v1", symbol=symbol, benchmark=benchmark, form=form,
                  source="sec_accepted_retrospective" if form else "archive_first_seen",
                  unit="decimal", data_mode="latest_revisions", checked_at=now.isoformat(),
                  daily=daily.describe(), excluded=excluded, eligible_events=len(records), instructions=GUIDE, groups={})
    if not records:
        return dict(report, status="insufficient")
    if not daily.available(db):
        return dict(report, status="missing_prices")
    symbols = [symbol, benchmark]
    frames, flags, info = daily.load(db, symbols, as_of=pd.Timestamp(now))
    report["daily"] = info
    if any(frame.empty for frame in frames.values()):
        return dict(report, status="missing_prices")
    for name, frame in frames.items():
        frame.index = frame.index.tz_convert(market.tz).tz_localize(None).normalize()
        flagged = pd.to_datetime(flags.loc[flags.symbol == name, "trade_date"])
        frame.loc[frame.index.isin(flagged), :] = np.nan
    dates = frames[symbol].index.union(frames[benchmark].index)
    arrays = []
    for field in ("open", "close"):
        values = np.column_stack([frames[s].reindex(dates)[field].to_numpy() for s in symbols])
        arrays.append(np.where(np.isfinite(values) & (values > 0), values, np.nan))
    times = np.array([open_timestamp(day.date(), market).timestamp() for day in dates])
    groups = study(records, *arrays, times)
    available = any(w["status"] == "available" for g in groups.values() for w in g["windows"].values())
    return dict(report, status="available" if available else "insufficient",
                last_session=str(dates[-1].date()), groups=groups)


def summarize_earnings_impact(report: dict) -> dict:
    """Build a structured, injection-safe summary of post-event CAR statistics without inferring text."""
    if not isinstance(report, dict) or report.get("schema") != "prism.event-study.v1":
        raise ValueError("需要 prism.event-study.v1 格式的事件研究报告")
    highlights = []
    for topic_name, group in sorted(report.get("groups", {}).items()):
        windows_summary = {}
        for horizon in ("1", "5", "20"):
            w = group.get("windows", {}).get(horizon)
            if not isinstance(w, dict):
                continue
            if w.get("status") != "available":
                windows_summary[horizon] = dict(status="insufficient", n=w.get("n", 0))
            else:
                ci = w.get("mean_car95")
                direction = "positive" if w["mean_car"] > 0 else "negative" if w["mean_car"] < 0 else "flat"
                significant = bool(ci is not None and (ci[0] > 0 or ci[1] < 0))
                windows_summary[horizon] = dict(
                    status="available",
                    n=w["n"],
                    mean_car=w["mean_car"],
                    median_car=w["median_car"],
                    positive_fraction=w["positive_fraction"],
                    direction=direction,
                    ci95_excludes_zero=significant,
                )
        highlights.append(dict(topic=topic_name, windows=windows_summary))
    return dict(
        schema="prism.event-impact.v1",
        symbol=report.get("symbol"),
        benchmark=report.get("benchmark"),
        source=report.get("source"),
        form=report.get("form"),
        status=report.get("status"),
        eligible_events=report.get("eligible_events", 0),
        excluded=report.get("excluded", {}),
        highlights=highlights,
        boundary_note=GUIDE,
    )
