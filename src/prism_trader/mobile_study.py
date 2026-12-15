"""Optional, bounded research panels for authenticated summaries and private exports."""

import json
import threading
from datetime import datetime, timedelta

import duckdb

from prism_trader import mobile
from prism_trader.data.daily import DailySource
from prism_trader.minutes import market_zone
from prism_trader.pools import load_pool
from prism_trader.research import analog, event_study, journal_review, portfolio, radar

TTL = timedelta(hours=36)
REFRESH = timedelta(minutes=15)


def _section(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError, duckdb.Error):
        return {"status": "unavailable"}


def _analog(db, symbol, daily):
    result = analog.run(db, symbol, daily=daily)
    if result["status"] != "ok":
        return dict(status="unavailable", reason=result["reason"], session=result["session"], daily=result["daily"])
    return dict(status="ok", daily=result["daily"], session=result["session"], take=result["take"], stop=result["stop"],
                baseline=result["baseline"], analogs=result["analogs"], validation=result["validation"],
                cases=[dict(signal=c["signal"], event=c["event"], change=c["returns"][-1])
                       for c in result["cases"]])


def _risk(db, pools, weights, daily):
    if weights:
        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError("duplicate symbol")
            return dict(pairs)
        mapping = json.loads(weights.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
        portfolio.portfolio_weights(mapping)
        if len(mapping) > 100:
            raise ValueError("too many symbols")
    else:
        names = load_pool("global_multi_asset", pools).symbols
        mapping = {s: 1 / len(names) for s in names}
    report = portfolio.run(db, mapping, daily=daily)
    if report["status"] != "ok":
        return dict(status="unavailable", daily=report["daily"], session=report["session"], usable=report["usable"])
    return dict(status="ok", daily=report["daily"], source="custom" if weights else "equal_pool", session=report["session"],
                usable=report["usable"], market=report["market"], daily_loss=report["daily_loss"],
                worst_session=report["worst_session"], volatility=report["sample"]["annual_volatility"],
                contribution=report["sample"]["contribution"] or {}, pairs=report["correlation_pairs"][:3])


def _radar(db, pools, daily):
    report = radar.run(db, load_pool("broad", pools).symbols, ["US", "HK"], daily=daily)
    return dict(report["markets"], daily=report["daily"])


def build(root, symbols, *, daily=DailySource(), weights=None, journal=None, form=None):
    db = root / "data/market.duckdb"
    pools = root / "config/pools.toml"
    stocks = {}
    for symbol in symbols:
        source = form if symbol.endswith(".US") else None
        stocks[symbol] = dict(analog=_section(_analog, db, symbol, daily),
                              events=_section(event_study.run, db, symbol, source,
                                              daily=daily, mapping=root / "config/research_us.json"))
    stamp = datetime.now(mobile.BJ)
    result = dict(schema="prism.study.v1", stocks=stocks, daily=daily.describe(),
                  radar=_section(_radar, db, pools, daily),
                  risk=_section(_risk, db, pools, weights, daily))
    if journal:
        # A requested but invalid backup must not be mistaken for a successful export.
        report = journal_review.run(db, journal, daily=daily)
        result["journal"] = {k: report[k] for k in ("total", "reviewed", "outcomes", "due20", "markets", "daily")}
    result.update(at=stamp.isoformat(), expires_at=(stamp+TTL).isoformat())
    return result


def provider(root, symbols, *, daily=DailySource(), daily_file=None, weights=None, form=None, journal=None):
    names = list(dict.fromkeys(s.strip().upper() for s in symbols))
    if not 1 <= len(names) <= 6:
        raise ValueError("研究快照需要 1 至 6 只股票")
    for name in names:
        market_zone(name)
    if form and not any(s.endswith(".US") for s in names):
        raise ValueError("SEC 申报仅适用于美股")
    lock = threading.Lock()
    cached = None
    revision = None

    def current():
        nonlocal cached, daily, revision
        with lock:
            now = datetime.now(mobile.BJ)
            if daily_file is not None:
                stat = daily_file.stat()
                version = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if version != revision:
                    try:
                        updated = DailySource.from_file(daily_file)
                    except Exception:
                        raise ValueError("无法读取最新日线") from None
                    if updated.describe() != daily.describe():
                        raise ValueError("日线来源或复权口径已变更，请重新启动服务")
                    daily, revision, cached = updated, version, None
            if cached is None or not timedelta() <= now - datetime.fromisoformat(cached["at"]) < REFRESH:
                cached = build(root, names, daily=daily, weights=weights, form=form, journal=journal)
            return cached
    return current
