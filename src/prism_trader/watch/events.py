"""按来源归档首次发现的事件。复盘只读，不依赖券商 SDK 或外部服务。"""
import argparse
import hashlib
import json
import math
import sqlite3
import statistics
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

BJ = timezone(timedelta(hours=8))
WINDOWS = (5, 30, 60)


def _quote(row, seen):
    try:
        when = datetime.strptime(row["quote_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp()
        price = float(row["last_price"])
        if 0 <= seen - when <= 900 and math.isfinite(price) and price > 0:
            return when, price
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    return None, None


def _identity(channel, item, published):
    # 标题相同的不同日期报道不能共用旧版短标题 ID。
    key = item.id if item.category == "官方公告" else [item.title, item.url, published]
    return hashlib.sha256(json.dumps([channel, item.symbol, key]).encode()).hexdigest()


def archive_batches(path, batches, quotes):
    path.parent.mkdir(parents=True, exist_ok=True)
    inserted = 0
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS observations(
            event_id TEXT PRIMARY KEY, channel TEXT NOT NULL, symbol TEXT NOT NULL,
            publisher TEXT, title TEXT, category TEXT, url TEXT, published REAL,
            first_seen REAL NOT NULL, quote_time REAL, price REAL)""")
        db.execute("CREATE INDEX IF NOT EXISTS obs_seen ON observations(first_seen)")
        db.execute("""CREATE TABLE IF NOT EXISTS channel_counts(
            channel TEXT, symbol TEXT, utc_day TEXT, scans INTEGER, nonempty INTEGER,
            PRIMARY KEY(channel,symbol,utc_day))""")
        for channel, items, symbols, seen in batches:
            day = datetime.fromtimestamp(seen, timezone.utc).date().isoformat()
            matched = {item.symbol for item in items}
            for symbol in set(symbols):
                db.execute("""INSERT INTO channel_counts VALUES(?,?,?,1,?)
                    ON CONFLICT(channel,symbol,utc_day) DO UPDATE SET
                    scans=scans+1, nonempty=nonempty+excluded.nonempty""",
                           (channel, symbol, day, int(symbol in matched)))
            for item in items:
                pub = None if item.estimated_time else item.published_ts
                if pub is not None and (not math.isfinite(pub) or pub <= 0):
                    pub = None
                stamp, price = _quote(quotes.get(item.symbol) or {}, seen)
                cursor = db.execute("""INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(event_id) DO NOTHING""",
                    (_identity(channel, item, pub), channel, item.symbol, item.source, item.title,
                     item.category, item.url, pub, seen, stamp, price))
                inserted += cursor.rowcount
    return {"inserted": inserted, "batches": len(batches)}


def source_stats(db):
    # 同一全市场请求可覆盖多个标的，分母按“通道 × 标的 × 扫描”计。
    stats = {}
    for channel, scans, hits, symbols in db.execute("""SELECT channel,sum(scans),sum(nonempty),
            count(distinct symbol) FROM channel_counts GROUP BY channel"""):
        stats[channel] = dict(symbol_scans=scans, symbols=symbols, nonempty=hits,
                              nonempty_ratio=round(hits/scans, 4))
    for channel, entry in stats.items():
        delays = []
        subsequent = []
        baseline = 0
        invalid = total = 0
        for lag, initial in db.execute("""SELECT first_seen-published,
                first_seen=min(first_seen) OVER (PARTITION BY symbol)
                FROM observations WHERE channel=?""", (channel,)):
            baseline += initial
            total += 1
            if lag is not None and lag >= 0:
                delays.append(lag)
                if not initial:
                    subsequent.append(lag)
            else:
                invalid += 1
        entry.update(events=total, unknown_or_future=invalid, measured=len(delays),
                     median_age_seconds=round(statistics.median(delays), 2) if delays else None,
                     baseline_events=baseline, subsequent_measured=len(subsequent),
                     subsequent_median_age_seconds=round(statistics.median(subsequent), 2) if subsequent else None)
    return stats


def _window(series, start, minutes, now):
    if start + minutes * 60 > now:
        return {"status": "pending"}
    if any(ts not in series for ts in range(start, start + minutes*60, 60)):
        return {"status": "missing_or_closed"}
    opening = series[start][1]
    closing = series[start + (minutes-1)*60][4]
    return {"status": "ok", "open": opening, "close": closing,
            "return_pct": round((closing/opening - 1)*100, 6)}


def review(events, minutes, now, limit=100, symbol=None):
    """最近样本按首次发现复盘。缺整分钟、跨午休/隔夜不拼接。"""
    from prism_trader.minute_quality import expected, stored_rows
    from prism_trader.minutes import market_zone

    @lru_cache(maxsize=32)
    def series(symbol, day):
        if minutes is None:
            return {}
        record = minutes.execute("SELECT n,bars FROM minute_samples WHERE symbol=? AND day=?",
                                 (symbol, day.isoformat())).fetchone()
        rows = stored_rows(record, symbol, day)
        regular = expected(symbol, day, "full")
        return {row[0]: row for row in rows if row[0] in regular}

    def prior_close(symbol, ts):
        # 截断到事件所在分钟，只取上一根已收盘的分钟线。绝不跨缺口回填。
        boundary = int(ts // 60) * 60
        day = datetime.fromtimestamp(ts, market_zone(symbol)).date()
        bar = series(symbol, day).get(boundary - 60)
        return {"end": boundary, "close": bar[4]} if bar else None

    cursor = events.execute("""SELECT event_id,symbol,channel,publisher,title,category,url,published,
        first_seen,quote_time,price FROM observations WHERE first_seen<=?
        AND (? IS NULL OR symbol=?) ORDER BY first_seen DESC,event_id LIMIT ?""", (now, symbol, symbol, limit))
    for record in cursor:
        item = dict(zip([col[0] for col in cursor.description], record))
        seen, pub = item["first_seen"], item["published"]
        if pub is None or pub > seen:
            item["status"] = "unknown_or_future_publish_time"
        elif minutes is None:
            item["status"] = "no_minute_db"
        else:
            try:
                day = datetime.fromtimestamp(seen, market_zone(item["symbol"])).date()
                bars = series(item["symbol"], day)
                item["observed_prior_close"] = prior_close(item["symbol"], seen)
                item["published_prior_close"] = prior_close(item["symbol"], pub)
            except (ValueError, TypeError, OverflowError, OSError, KeyError):
                item["status"] = "invalid_sample"
            else:
                current = int(seen // 60) * 60
                item["status"] = "checked"
                item["after_start"] = current + 60
                item["windows"] = {
                    str(n): {"before": _window(bars, current - n*60, n, now),
                             "after": _window(bars, current + 60, n, now)}
                    for n in WINDOWS
                }
        yield item


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-db", type=Path, required=True)
    parser.add_argument("--minutes", type=Path, help="PR #2 的分钟样本库，可省略")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit 必须为正")
    now = time.time()
    try:
        with closing(readonly(args.event_db)) as db:
            db.execute("BEGIN")
            sources = source_stats(db)
            if args.minutes:
                with closing(readonly(args.minutes)) as minute_db:
                    minute_db.execute("BEGIN")
                    items = list(review(db, minute_db, now, args.limit))
            else:
                items = list(review(db, None, now, args.limit))
    except sqlite3.Error as exc:
        parser.exit(1, f"无法读取事件或分钟库，请核对文件与表结构 ({type(exc).__name__})\n")
    counts = Counter(w["after"]["status"] for it in items for w in it.get("windows", {}).values())
    print(json.dumps({"as_of": now, "sources": sources, "after_window_counts": counts,
                      "events": items}, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
