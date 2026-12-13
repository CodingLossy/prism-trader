"""盘后多因子筛选，按市场独立排序，仅用于研究。"""
import argparse
import gzip
import json
import math
import sqlite3
import statistics
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from prism_trader import fundamentals, hk, sec
from prism_trader.minute_quality import calendar
from prism_trader.minutes import market_zone

DIRECTION = {"momentum_20": 1, "momentum_60": 1, "volatility_20": -1,
             "profit_assets": 1, "cashflow_assets": 1, "liabilities_assets": -1}
MIN_PEERS = 3


def universe(raw):
    items = sec._parse(raw)
    if not isinstance(items, dict) or not items:
        raise ValueError("invalid universe")
    result = {}
    for sym, cik in items.items():
        market_zone(sym)
        if sym.endswith(".HK"):
            if sym != hk.canonical(sym) or cik is not None:
                raise ValueError("expected canonical HK symbol and null CIK")
            result[sym] = None
        else:
            key = sec.cik_number(cik)
            if key in result.values():
                raise ValueError("duplicate issuer")
            result[sym] = key
    return result


def annual(path, sym, cik, cutoff, *, archive_cutoff=None):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if cik is None:
            if archive_cutoff:
                raise ValueError("SEC reconstruction requires US filings")
            packet = hk.report(db, sym, cutoff, 1)
            fields = ("TotalAssets", "TotalLiability", "NetProfit", "NetOperateCashFlow")
        else:
            packet = fundamentals.annual_factors(db, cik, cutoff, limit=1, archive_cutoff=archive_cutoff)
            raw = db.execute("SELECT submissions FROM sec_batches WHERE batch=?", (packet["batch"],)).fetchone()[0]
            tickers = json.loads(gzip.decompress(raw)).get("tickers") or []
            if sym[:-3] not in tickers:
                raise ValueError("ticker_cik_mismatch")
            fields = ("Assets", "Liabilities", "NetIncomeLoss", fundamentals.CFO)
            latest = db.execute("""SELECT MAX(period_end) FROM sec_filings WHERE batch=? AND form='10-K'
                                   AND accepted<=?""", (packet["batch"], sec.utc(cutoff))).fetchone()[0]
            if packet["years"] and latest != packet["years"][0]["end"]:
                raise ValueError("latest_10k_incomplete")
        if not packet["years"]:
            raise ValueError("missing_annual")
        row = packet["years"][0]
        if "amendment_exists" in row.get("warnings", []):
            raise ValueError("amended_10k")
        values = row["usd"] if cik else row["amounts"]
        missing = [key for key in fields if values.get(key) is None]
        if missing:
            raise ValueError("missing:" + ",".join(missing))
        return dict(batch=packet["batch"], observed=packet["observed"], source=packet["source"],
                    end=row["end"], currency=row.get("currency", "USD"), cik=cik,
                    accession=row.get("accession"), accepted=row.get("accepted"),
                    amounts={k: values[k] for k in fields},
                    warnings=row.get("warnings", []))


def yahoo_returns(sym, first, last):
    from prism_trader.data.yahoo_source import YahooSource

    df = YahooSource().daily_bars(sym, first, last, adjust="ratio")
    return dict(zip(df["trade_date"], df["close"]))


def check_moves(sym, days, returns, audit, lookup):
    flagged = [i for i, x in enumerate(returns) if abs(x) > .30]
    if not flagged:
        return
    for i in flagged:
        audit.append(dict(start=days[i].isoformat(), end=days[i+1].isoformat(),
                          longbridge=returns[i], confirmed=False))
    if lookup is not None:
        try:
            ref = lookup(sym, days[flagged[0]], days[flagged[-1]+1])
            for i, item in zip(flagged, audit):
                a, b = ref[days[i]], ref[days[i+1]]
                if all(math.isfinite(v) and v > 0 for v in (a, b)):
                    change = b/a - 1
                    item.update(yahoo=change, confirmed=abs(change-returns[i]) <= .005)
        except Exception as exc:
            raise ValueError("reference_unavailable") from exc
    if not all(r["confirmed"] for r in audit):
        raise ValueError("large_move_needs_review")


def factors(info, bars, days, today, sym, audit, lookup=None):
    if not 0 <= (today - date.fromisoformat(info["end"])).days <= 550:
        raise ValueError("annual_period_out_of_range")
    if len(days) != 61 or days != sorted(set(days)) or days[-1] >= today or set(days) != set(bars):
        raise ValueError("incomplete_sessions")
    if any(not math.isfinite(x) or x <= 0 for bar in bars.values() for x in bar):
        raise ValueError("invalid_close_or_volume")
    closes = [bars[d][0] for d in days]
    returns = [b / a - 1 for a, b in zip(closes, closes[1:])]
    check_moves(sym, days, returns, audit, lookup)
    return {**technical(closes), **financial(info)}


def technical(closes):
    returns = [b/a-1 for a, b in zip(closes[-21:], closes[-20:])]
    return dict(momentum_20=closes[-1]/closes[-21]-1, momentum_60=closes[-1]/closes[0]-1,
                volatility_20=statistics.stdev(returns))


def financial(info):
    a = info["amounts"]
    keys = (("Assets", "Liabilities", "NetIncomeLoss", fundamentals.CFO) if info["cik"] else
            ("TotalAssets", "TotalLiability", "NetProfit", "NetOperateCashFlow"))
    assets, debt, profit, flow = (float(a[k]) for k in keys)
    if assets <= 0 or debt < 0 or not all(map(math.isfinite, (assets, debt, profit, flow))):
        raise ValueError("invalid_financials")
    return dict(profit_assets=profit/assets,
                cashflow_assets=flow/assets, liabilities_assets=debt/assets)


def rank(rows, directions=DIRECTION):
    """对完整样本计算平均秩百分位。并列取中间值，等权合成。"""
    n = len(rows)
    if n < MIN_PEERS:
        return []
    scores = {sym: {} for sym in rows}
    for key, sign in directions.items():
        values = [sign * row[key] for row in rows.values()]
        if not all(map(math.isfinite, values)):
            raise ValueError("invalid factor")
        for sym, row in rows.items():
            x = sign * row[key]
            below = sum(v < x for v in values)
            ties = values.count(x)
            scores[sym][key] = (below + (ties-1)/2) * 100 / (n-1)
    result = [dict(symbol=sym, score=round(statistics.mean(parts.values()), 4),
                   points=parts, factors=rows[sym]) for sym, parts in scores.items()]
    return sorted(result, key=lambda r: (-r["score"], r["symbol"]))


def sessions(ctx, market, today):
    from longbridge.openapi import Market

    def query(first, last):
        time.sleep(.25)
        return ctx.trading_days(getattr(Market, market), first, last)

    days = list(calendar(today-timedelta(days=110), today-timedelta(days=1), query))
    if any(status == "unknown" for _, status in days):
        raise ValueError("calendar_unavailable")
    return [day for day, status in days if status in ("full", "half")][-61:]


def prices(ctx, sym, days):
    from longbridge.openapi import Period, AdjustType

    if len(days) != 61:
        raise ValueError("short_calendar")
    time.sleep(.25)
    try:
        candles = ctx.history_candlesticks_by_date(sym, Period.Day, AdjustType.ForwardAdjust, days[0], days[-1])
    except Exception as exc:
        raise ValueError("history_unavailable") from exc
    bars = {}
    for bar in candles:
        day = bar.timestamp.astimezone(market_zone(sym)).date()
        if day in bars:
            raise ValueError("duplicate_bar")
        bars[day] = float(bar.close), float(bar.volume)
    return bars


def screen(items, ctx, databases, now, lookup=None):
    if now.tzinfo is None:
        raise ValueError("timezone required")
    result = dict(model="peer-v1", cutoff=now.isoformat(), directions=DIRECTION, markets={})
    for market in ("HK", "US"):
        group = {s: c for s, c in items.items() if s.endswith("." + market)}
        if not group:
            continue
        today = now.astimezone(market_zone(next(iter(group)))).date()
        report = dict(universe=group, excluded={}, evidence={}, ranking=[])
        result["markets"][market] = report
        try:
            days = sessions(ctx, market, today)
        except ValueError:
            report["status"] = "calendar_unavailable"
            continue
        report["sessions"] = [d.isoformat() for d in days]
        rows = {}
        for sym, cik in group.items():
            try:
                info = annual(databases[market], sym, cik, now.isoformat())
                bars = prices(ctx, sym, days)
                evidence = dict(annual=info, moves=[])
                report["evidence"][sym] = evidence
                rows[sym] = factors(info, bars, days, today, sym, evidence["moves"], lookup)
                evidence["close_volume"] = [bars[d] for d in days]
            except ValueError as exc:
                report["excluded"][sym] = str(exc)
            except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError) as exc:
                report["excluded"][sym] = type(exc).__name__
        report["ranking"] = rank(rows)
        report["status"] = "ok" if report["ranking"] else "insufficient_peers"
    return result


def refresh(pool, databases, folder, verify_moves=False, out=None):
    from prism_trader.watch.monitor import _open_quote_context
    from prism_trader.watch.notify import load_env_file

    items = universe(pool.read_bytes())
    load_env_file(Path(".env"))
    result = screen(items, _open_quote_context(), databases, datetime.now(timezone.utc),
                    yahoo_returns if verify_moves else None)
    stamp = datetime.now(timezone.utc)
    result["generated"] = stamp.isoformat()
    out = out or folder / (stamp.strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, allow_nan=False, indent=2)
    with out.open("x", encoding="utf8") as f:
        f.write(payload)
    return out, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, default=Path("config/screen.json"))
    parser.add_argument("--sec", type=Path, default=Path("data/sec.sqlite"))
    parser.add_argument("--hk", type=Path, default=Path("data/hk.sqlite"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--verify-moves", action="store_true", help="向 Yahoo 查询异常波动股票的复权收益")
    args = parser.parse_args()
    try:
        out, result = refresh(args.pool, {"HK": args.hk, "US": args.sec}, Path("results/screens"),
                              args.verify_moves, args.out)
    except Exception as exc:
        parser.exit(1, f"筛选失败（{type(exc).__name__}），请检查股票池、数据权限和输出路径。\n")
    print(out)
    for market, group in result["markets"].items():
        print(market, group["status"])
        for item in group["ranking"]:
            print(item["symbol"], item["score"])
        for sym, reason in group["excluded"].items():
            print(sym, reason)
    return int(any(g["status"] != "ok" or g["excluded"] for g in result["markets"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
