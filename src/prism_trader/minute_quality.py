"""按长桥交易日历检查常规时段分钟线，显式 --repair 才补采。"""
import argparse
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from prism_trader.minutes import init, market_zone, validate

DAY = timedelta(days=1)
OK = {"complete", "closed", "repaired"}


def calendar(start, end, query):
    """小于一月的分段查询。两边预留交易日，避免把空响应当作休市。"""
    first = start
    while first <= end:
        last = min(end, first + 15 * DAY)
        try:
            result = query(first - 5 * DAY, last + 5 * DAY)
            full, half = set(result.trading_days), set(result.half_trading_days)
            known = full | half
            if not known or full & half or any(not first - 5 * DAY <= d <= last + 5 * DAY for d in known):
                raise ValueError("invalid calendar")
        except Exception:
            full = half = None
        while first <= last:
            if full is None:
                kind = "unknown"
            elif first in half:
                kind = "half"
            elif first in full:
                kind = "full"
            else:
                kind = "closed"
            yield first, kind
            first += DAY


def expected(symbol, day, session):
    if session not in ("full", "half"):
        raise ValueError("unknown session")
    zone = market_zone(symbol)
    start = int(datetime.combine(day, datetime.min.time(), zone).timestamp())
    # 长桥港股常规盘含收盘时刻，美股止于收盘前一分钟。
    if symbol.endswith(".HK"):
        spans = [(570, 721)] if session == "half" else [(570, 720), (780, 961)]
    else:
        spans = [(570, 780 if session == "half" else 960)]
    return {start + m * 60 for a, b in spans for m in range(a, b)}


def stored_rows(record, symbol, day):
    if record is None:
        return []
    n, raw = record
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows or n != len(rows):
        raise ValueError("bad count")
    bars = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 6 or type(row[0]) is not int:
            raise ValueError("bad row")
        if not all(type(x) in (float, int) for x in row):
            raise ValueError("bad number")
        stamp, o, h, l, c, v = row
        bars.append(SimpleNamespace(timestamp=datetime.fromtimestamp(stamp, timezone.utc),
                                   open=o, high=h, low=l, close=c, volume=v))
    checked, _ = validate(symbol, day, bars)
    if rows != checked:
        raise ValueError("loss of precision")
    return rows


def ranges(missing, zone):
    """压缩缺失区间，起止都包含，按交易所当地时间显示。"""
    blocks = []
    for t in sorted(missing):
        if blocks and blocks[-1][1] + 60 == t:
            blocks[-1][1] = t
        else:
            blocks.append([t, t])
    return [[datetime.fromtimestamp(t, zone).strftime("%H:%M") for t in pair] for pair in blocks]


def lookup(db, key):
    return db.execute("SELECT n,bars FROM minute_samples WHERE symbol=? AND day=?", key).fetchone()


def save(db, key, record, rows, gaps):
    """事务内再次核对原值。写入前保留旧版本，避免覆盖并发更新。"""
    now = datetime.now(timezone.utc).isoformat()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if lookup(db, key) != record:
            return False
        db.execute("""CREATE TABLE IF NOT EXISTS minute_repairs(
            symbol TEXT, day TEXT, repaired_utc TEXT, previous_utc TEXT,
            previous_n INTEGER, previous_gaps TEXT, previous_bars TEXT, added INTEGER)""")
        if record:
            db.execute("""INSERT INTO minute_repairs
                SELECT symbol,day,?,observed_utc,n,gaps,bars,? FROM minute_samples
                WHERE symbol=? AND day=?""", (now, len(rows)-record[0], *key))
        else:
            db.execute("""INSERT INTO minute_repairs(symbol,day,repaired_utc,added)
                        VALUES(?,?,?,?)""", (*key, now, len(rows)))
        db.execute("""INSERT INTO minute_samples(symbol,day,observed_utc,n,gaps,bars)
            VALUES(?,?,?,?,?,?) ON CONFLICT(symbol,day) DO UPDATE SET
            observed_utc=excluded.observed_utc,n=excluded.n,gaps=excluded.gaps,bars=excluded.bars""",
                   (*key, now, len(rows), json.dumps(gaps), json.dumps(rows, separators=(",", ":"))))
    return True


def inspect_day(db, symbol, day, session, fetch=None):
    key = symbol, day.isoformat()
    record = lookup(db, key)
    if session == "unknown":
        return {"status": "calendar_error"}
    if session == "closed":
        return {"status": "unexpected_session" if record else "closed"}
    target = expected(symbol, day, session)
    try:
        rows = stored_rows(record, symbol, day)
    except (ValueError, TypeError, OSError, OverflowError):
        return {"status": "invalid_cache"}
    stamps = {row[0] for row in rows}
    missing = target - stamps
    result = dict(expected=len(target), before=len(rows), missing_before=len(missing),
                  missing_ranges=ranges(missing, market_zone(symbol)))
    if stamps - target:
        return dict(result, status="outside_session")
    if not missing:
        return dict(result, status="complete")
    if fetch is None:
        return dict(result, status="partial" if rows else "absent")
    try:
        bars = fetch(symbol, day)
    except Exception as exc:
        code = getattr(exc, "code", None)
        return dict(result, status="fetch_error", code=code if type(code) is int else type(exc).__name__)
    try:
        fresh, gaps = validate(symbol, day, bars)
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return dict(result, status="invalid_source")
    by_time = {row[0]: row for row in fresh}
    if set(by_time) != target:
        return dict(result, status="incomplete_source", received=len(fresh))
    if any(by_time[r[0]] != r for r in rows):
        return dict(result, status="conflict")
    if not save(db, key, record, fresh, gaps):
        return dict(result, status="concurrent_change")
    return dict(result, status="repaired", added=len(missing))


def audit(db, symbols, start, end, query, fetch=None):
    stopped = set()
    for market in sorted({s[-2:] for s in symbols}):
        group = sorted({s for s in symbols if s[-2:] == market})
        for day, kind in calendar(start, end, lambda a, b: query(market, a, b)):
            for symbol in group:
                result = inspect_day(db, symbol, day, kind, None if symbol in stopped else fetch)
                if result["status"] == "fetch_error":
                    stopped.add(symbol)
                elif symbol in stopped and result["status"] in ("absent", "partial"):
                    result["repair_skipped"] = True
                yield dict(symbol=symbol, day=str(day), session=kind, **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols", nargs="+", type=str.upper)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--db", type=Path, default=Path("data/minute_samples.sqlite"))
    parser.add_argument("--repair", action="store_true", help="仅补采日历已确认的缺口")
    parser.add_argument("--report", type=Path, help="另存质量报告 HTML，已存在时拒绝覆盖")
    args = parser.parse_args()
    if args.start < date.min + 5 * DAY:
        parser.error("calendar lookup would precede date.min")
    if args.start > args.end:
        parser.error("start > end")
    for symbol in args.symbols:
        try:
            zone = market_zone(symbol)
        except ValueError:
            parser.error("invalid symbol")
        if args.end >= datetime.now(zone).date():
            parser.error("只允许已结束的市场日期")
    if args.report and (args.report.suffix.lower() != ".html" or args.report.exists()
                        or args.report.resolve() == args.db.resolve()):
        parser.error("请选择新的 .html 报告路径")
    if not args.repair and not args.db.is_file():
        parser.error("样本库不存在，请核对路径或用 --repair 建库")

    from longbridge.openapi import AdjustType, Market, Period
    from prism_trader.watch.monitor import _open_quote_context
    from prism_trader.watch.notify import load_env_file

    load_env_file(Path(".env"))
    try:
        ctx = _open_quote_context()
    except Exception:
        parser.exit(1, "行情初始化失败，请检查环境和网络。\n")

    def query(market, first, last):
        time.sleep(0.4)
        return ctx.trading_days(getattr(Market, market), first, last)

    def fetch(symbol, day):
        time.sleep(0.4)
        return ctx.history_candlesticks_by_date(symbol, Period.Min_1, AdjustType.NoAdjust, day, day)

    if args.repair:
        args.db.parent.mkdir(parents=True, exist_ok=True)
    uri = args.db.resolve().as_uri() + ("?mode=rwc" if args.repair else "?mode=ro")
    results = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if args.repair:
            init(db)
        for item in audit(db, args.symbols, args.start, args.end, query, fetch if args.repair else None):
            results.append(item)
            print(json.dumps(item), flush=True)
    counts = Counter(item["status"] for item in results)
    print(json.dumps({"summary": counts, "added": sum(r.get("added", 0) for r in results)}))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf8") as f:
            f.write(report(results))
    return int(bool(set(counts) - OK))


def report(results):
    from html import escape
    groups = {}
    details = []
    for r in results:
        state = r["status"]
        bucket = groups.setdefault(r["symbol"], Counter())
        bucket[state if state in OK else "review"] += 1
        bucket["added"] += r.get("added", 0)
        if state in {"closed", "complete"}:
            continue
        intervals = "、".join("–".join(pair) for pair in r.get("missing_ranges", []))
        fields = [r["symbol"], r["day"], state, str(r.get("before", "—")),
                  str(r.get("expected", "—")), intervals or str(r.get("code", "—"))]
        details.append("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in fields) + "</tr>")
    cards = "".join(
        f"<article><b>{escape(symbol)}</b><p>完整 {c['complete']} · 休市 {c['closed']} · 已补 {c['repaired']}</p>"
        f"<strong>待核对 {c['review']} 天</strong> · 新增 {c['added']} 根</article>"
        for symbol, c in sorted(groups.items()))
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Prism 分钟线质量</title>
<style>body{{max-width:960px;margin:5vh auto;padding:16px;background:#10202a;color:#dce8ed;font:16px/1.6 system-ui}}
b,strong{{color:#84e3c2}}article{{background:#1b3341;padding:18px;border-radius:12px}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:12px}}
table{{width:100%;text-align:left}}td,th{{padding:9px;border-bottom:1px solid #355464}}
section{{overflow:auto}}small{{color:#bdd1db}}</style>
<b>PRISM / DATA QUALITY</b><h1>分钟线质量检查</h1>
<p>{min(r['day'] for r in results)} 至 {max(r['day'] for r in results)} · 各市场当地时间</p>
<main>{cards}</main><h2>修复与异常记录</h2>
<small>缺口列显示补采前的分钟区间，含两端。停牌或无成交也可能造成缺口。完整仅表示时间和价量通过基础检查。</small>
<section><table><tr><th>标的</th><th>日期</th><th>状态</th><th>原有</th><th>应有</th><th>缺口或错误码</th></tr>
{''.join(details)}</table></section></html>"""


if __name__ == "__main__":
    raise SystemExit(main())
