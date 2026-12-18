"""Local, once-per-close research decisions. No order or broker interface."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

import pandas as pd

from prism_trader.markets import split_symbol
from prism_trader.minutes import market_zone
from prism_trader.research import analog, radar


def session_window(now, market):
    """Conservative weekday proxy. Never carry a signal through a missing weekday."""
    local = now.tz_convert(market.tz)
    day = local.date()
    if day.weekday() < 5 and local.time() >= market.close_time:
        return day
    if day.weekday() < 5 and local.time() >= market.open_time:
        return None
    return (local - pd.offsets.BDay(1)).date()


def evaluate(symbol, prices, blockers):
    reasons = list(blockers)
    row = dict(symbol=symbol, action="wait", reasons=reasons)
    if len(prices) < 21 or prices.tail(21).isna().any().any():
        reasons.append("近期日线缺失、被标记或不足 21 日")
        return row
    report = analog.analyze(prices)
    if report["status"] != "ok":
        reasons.append("相似样本不足或近期形态无效")
        return row
    validation = report["validation"]
    fan = report["analogs"]["fan"]
    median = fan["p50"][-1]
    baseline = report["baseline"]["fan"]["p50"][-1]
    row.update(samples=report["analogs"]["n"], validation=validation,
               p10=fan["p10"][-1], p50=median, p90=fan["p90"][-1],
               baseline_p50=baseline, analog_dates=[c["signal"] for c in report["cases"]])
    if validation["periods"] < 20:
        reasons.append("滚动验证不足 20 期")
    elif validation["analogs"]["crps_day20"] >= validation["baseline"]["crps_day20"]:
        reasons.append("滚动验证的收益分布误差未低于基线")
    if median <= max(0, baseline):
        reasons.append("20 日收益中位数未同时超过零和历史基线")
    if row["p10"] < -0.10:
        reasons.append("历史样本的第 10 百分位收益低于 -10%")
    if not reasons:
        row["action"] = "candidate"
        reasons.append("市场上行，近邻分布误差低于基线，中位数占优且通过下行风险筛选")
    return row


def research(db, daily, symbols, now):
    symbols = sorted({s.strip().upper() for s in symbols})
    if not symbols:
        raise ValueError("请指定研究标的")
    for symbol in symbols:
        market_zone(symbol)
    market = split_symbol(symbols[0])[1]
    benchmark = radar.BENCHMARKS[market.code]
    if benchmark in symbols or any(split_symbol(s)[1] != market for s in symbols):
        raise ValueError("每次只研究一个市场，基准由系统自动加入")
    universe = [benchmark, *symbols]
    frames, flags, info = daily.load(db, universe, as_of=now)
    return analyze_snapshot(market, symbols, frames, flags, info, now)


def analyze_snapshot(market, symbols, frames, flags, info, now, *, shortlist_only=False):
    """Consume a private copy of the history through a single decision close."""
    benchmark = radar.BENCHMARKS[market.code]
    if frames[benchmark].empty:
        raise ValueError(f"缺少已收盘的基准 {benchmark}，不生成决策")
    universe = [benchmark, *symbols]
    for symbol in universe:
        frame = frames[symbol]
        frame.index = frame.index.tz_convert(market.tz).tz_localize(None).normalize()
        flagged = flags.loc[flags.symbol == symbol, "trade_date"]
        frame.loc[frame.index.isin(pd.to_datetime(flagged)), :] = float("nan")
    panel = pd.DataFrame({s: frames[s].close for s in universe}).sort_index()
    session = panel.index[-1].date()
    regime = radar.analyze(panel, market.code)
    blockers = []
    fresh = session == session_window(now, market)
    if not fresh:
        blockers.append("日线过期或市场尚未收盘")
    if regime.get("trend") != "up":
        blockers.append("基准上行趋势未确认")
    volatility = regime.get("volatility_percentile")
    if volatility is None or volatility >= .90:
        blockers.append("基准波动处于高位或历史不足")
    breadth = regime["breadth"]
    if len(symbols) >= 5 and breadth["status"] != "ok":
        blockers.append("股票池广度覆盖不足")
    elif breadth["status"] == "ok" and breadth["above_ma20"] < .5:
        blockers.append("股票池中站上 20 日均线的比例不足一半")
    if shortlist_only and blockers:
        return []
    rows = []
    for symbol in symbols:
        prices = frames[symbol].reindex(panel.index)
        prices.loc[panel[benchmark].isna(), :] = float("nan")
        rows.append(evaluate(symbol, prices, blockers))
    candidates = [r for r in rows if r["action"] == "candidate"]
    candidates.sort(key=lambda r: r["p50"] - r["baseline_p50"], reverse=True)
    if shortlist_only:
        return [r["symbol"] for r in candidates]
    return dict(schema="prism.agent.v1", policy="knn20-v1", market=market.code,
                session=str(session), as_of=now.isoformat(), daily=info, radar=regime,
                fresh=fresh, horizon=analog.H, unit="decimal", decisions=rows,
                shortlist=[r["symbol"] for r in candidates],
                verdict="review" if candidates else "wait",
                invalidation="下次开盘前若出现新公告、数据修订或风险变化，须重新核查。仅供研究，不执行交易。")


def publish(report, directory):
    """Atomically publish complete bytes without ever replacing an earlier decision."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{report['market']}-{report['session']}.json"
    body = json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()
    with tempfile.TemporaryDirectory(dir=directory) as staging:
        temp = Path(staging) / "decision"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(temp, flags, 0o600), "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            if os.name == "nt":
                os.rename(temp, target)  # Windows refuses to replace an existing target.
            else:
                os.link(temp, target)
        except FileExistsError:
            raise ValueError(f"{target} 已存在，拒绝覆盖原始决策") from None
    return target, hashlib.sha256(body).hexdigest()


def _utcnow():
    return pd.Timestamp.now(tz="UTC")


def run(db, daily, symbols, directory):
    report = research(db, daily, symbols, _utcnow())
    if directory is not None:
        market = split_symbol(report["radar"]["benchmark"])[1]
        finished = _utcnow()
        if not report["fresh"] or str(session_window(finished, market)) != report["session"]:
            raise ValueError("已超出收盘后至下次开盘前的记录窗口，可用 --preview 查看观望原因")
        report["decided_at"] = finished.isoformat()
        path, digest = publish(report, directory)
        return dict(report, record=str(path), sha256=digest)
    return dict(report, preview=True)
