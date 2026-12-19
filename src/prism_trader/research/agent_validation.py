"""Read-only validation of daily-agent decisions and settled paper accounts."""

from collections import defaultdict
from math import isclose
from pathlib import Path

import numpy as np
import pandas as pd

from prism_trader.markets import MARKETS
from prism_trader.minutes import market_zone
from prism_trader.paper.agent import CAPITAL, HOLD, read_ledger, simulate
from prism_trader.research.agent import analyze_snapshot
from prism_trader.research.probability import block_interval
from prism_trader.research.radar import BENCHMARKS


def metrics(values):
    curve = np.asarray(values, dtype=float)
    if not np.isfinite(curve).all() or (curve <= 0).any():
        raise ValueError("净值或基准数据异常")
    returns = curve[1:] / curve[:-1] - 1
    std = float(returns.std(ddof=1)) if len(returns) >= HOLD else None
    return dict(total_return=float(curve[-1]/curve[0]-1),
                max_drawdown=float((curve / np.maximum.accumulate(curve) - 1).min()),
                volatility=std * 252**.5 if std is not None else None,
                sharpe=float(returns.mean()/std * 252**.5) if std and std > 1e-12 else None)


def attribute(rows, opening=None):
    """Reconcile gross changes to net return, including positions carried into a window."""
    previous = opening["positions"] if opening else {}
    capital = opening["equity"] if opening else CAPITAL
    last_index = opening["benchmark_close"] if opening else rows[0]["benchmark_entry"]
    exposure = selection = entries = fees = slippage = 0.
    by_symbol = defaultdict(float)
    for row in rows:
        positions = row["positions"]
        move = row["benchmark_close"]/last_index - 1
        last_index = row["benchmark_close"]
        pnl = {s: p["value"] for s, p in positions.items()}
        for symbol, position in previous.items():
            pnl[symbol] = pnl.get(symbol, 0.) - position["value"]
        for order in row["orders"]:
            if order["status"] != "filled":
                continue
            fees += order["fee"]
            slippage += order["slippage"]
            symbol = order["symbol"]
            signed = order["amount"] * (1 if order["side"] == "SELL" else -1)
            pnl[symbol] = pnl.get(symbol, 0.) + signed + order["slippage"]
        for symbol, gross in pnl.items():
            by_symbol[symbol] += gross
            if symbol in previous:
                market = previous[symbol]["value"] * move
                exposure += market
                selection += gross - market
            else:
                entries += gross
        previous = positions
    net = exposure + selection + entries - fees - slippage
    if not isclose(net, rows[-1]["equity"]-capital, abs_tol=.005, rel_tol=0):
        raise ValueError("归因与账户净值无法对账")
    return dict(market_exposure=exposure/capital, held_selection=selection/capital,
                entry_day=entries/capital, fees=-fees/capital, slippage=-slippage/capital,
                gross_by_symbol={s: value/capital for s, value in sorted(by_symbol.items())})


def trailing(rows, length):
    """Use settled sessions only. Never shorten a requested window silently."""
    if len(rows) < length:
        return dict(status="insufficient", available=len(rows), required=length)
    opening = rows[-length-1] if len(rows) > length else None
    period = rows[-length:]
    equity = opening["equity"] if opening else CAPITAL
    index = opening["benchmark_close"] if opening else period[0]["benchmark_entry"]
    strategy = metrics([equity] + [r["equity"] for r in period])
    benchmark = metrics([index] + [r["benchmark_close"] for r in period])
    excess = strategy["total_return"] - benchmark["total_return"]
    return dict(status="ok", sessions=length, first_return=period[0]["session"],
                last_return=period[-1]["session"], opening_equity=equity,
                opening_positions=len(opening["positions"]) if opening else 0,
                missing_decisions=sum(r["decision"] is None for r in period),
                strategy=strategy, benchmark=benchmark, excess_return=excess,
                attribution=attribute(period, opening))


def window_summary(windows):
    """Keep instrument-level attribution out of the scheduled report."""
    out = {}
    for length, row in windows.items():
        if row["status"] != "ok":
            out[length] = dict(row)
            continue
        out[length] = dict(status="ok", first_return=row["first_return"], last_return=row["last_return"],
                           total_return=row["strategy"]["total_return"],
                           benchmark_return=row["benchmark"]["total_return"],
                           excess_return=row["excess_return"], max_drawdown=row["strategy"]["max_drawdown"],
                           missing_decisions=row["missing_decisions"],
                           attribution={k: row["attribution"][k] for k in
                                        ("market_exposure", "held_selection", "entry_day", "fees", "slippage")})
    return out


def summarize(rows):
    if not rows:
        raise ValueError("至少需要一个已结算交易日")
    equity = np.array([CAPITAL] + [r["equity"] for r in rows], dtype=float)
    index = np.array([rows[0]["benchmark_entry"]] + [r["benchmark_close"] for r in rows])
    strategy, benchmark = metrics(equity), metrics(index)
    daily_excess = np.diff(equity)/equity[:-1] - np.diff(index)/index[:-1]
    trades = [o for r in rows for o in r["orders"] if o["status"] == "filled"]
    closed = [o["realized"] for o in trades if o["side"] == "SELL"]
    missing = sum(r["decision"] is None for r in rows)
    interval = block_interval(daily_excess, block=HOLD)
    warnings = []
    if missing:
        warnings.append("部分交易日没有正式决策，不能视为主动观望")
    if not trades:
        warnings.append("全期没有成交，无法评估选股效果")
    elif not closed:
        warnings.append("尚无完整平仓交易")
    if interval is None:
        warnings.append("不足 100 个交易日，不估计日均超额收益区间")
    return dict(first_signal=rows[0]["signal_session"], first_return=rows[0]["session"],
                last_return=rows[-1]["session"], sessions=len(rows),
                missing_decisions=missing, warnings=warnings,
                candidate_days=sum(bool(r["decision"] and r["decision"]["picks"]) for r in rows),
                cancellations=sum(o["status"] == "cancelled" for r in rows for o in r["orders"]),
                buys=len(trades)-len(closed), closed_trades=len(closed),
                win_rate=sum(x > 0 for x in closed)/len(closed) if closed else None,
                open_positions=len(rows[-1]["positions"]), strategy=strategy, benchmark=benchmark,
                excess_return=strategy["total_return"] - benchmark["total_return"],
                mean_daily_excess=float(daily_excess.mean()),
                mean_daily_excess_ci95=interval,
                attribution=attribute(rows))


def performance(code, root=Path(".")):
    rows, last_registered = read_ledger(code, root)
    if not rows:
        raise ValueError("请先运行 agent-paper --settle 并等待至少一个交易日结算")
    return dict(schema="prism.agent-performance.v1", mode="recorded_paper", market=code,
                benchmark=BENCHMARKS[code], unit="decimal", basis=rows[0]["decision"]["basis"],
                last_registered=last_registered, results=summarize(rows),
                windows={str(n): trailing(rows, n) for n in (5, 20, 60)})


def backtest(db, daily, code, symbols, lots, start, split, end, now):
    """Replay fixed rules on latest revisions. Neither segment inherits any position."""
    if not start < split < end:
        raise ValueError("要求 start < split < end")
    market = MARKETS[code]
    bench = BENCHMARKS[code]
    symbols = sorted({s.strip().upper() for s in symbols})
    if not symbols or bench in symbols or any(not s.endswith("." + code) for s in symbols):
        raise ValueError("请选择同一市场的非基准标的")
    for s in symbols:
        market_zone(s)
    frames, flags, info = daily.load(db, [bench, *symbols], as_of=now, end=end)
    calendar = frames[bench].index
    closes = [ts for ts in calendar if start <= ts.tz_convert(market.tz).date() <= end]
    days = [ts.tz_convert(market.tz).date() for ts in closes]
    if not days or days[0] != start or split not in days or days[-1] != end:
        raise ValueError("起点、分割日和终点都必须有已收盘的基准日线")
    boundary = days.index(split)
    flag_days = pd.to_datetime(flags.trade_date).dt.date

    def segment(left, right):
        records = {}
        for i in range(left, right):
            cutoff = closes[i]
            past = {s: frame.loc[:cutoff].copy() for s, frame in frames.items()}
            picks = analyze_snapshot(market, symbols, past, flags.loc[flag_days <= days[i]],
                                     {}, cutoff, shortlist_only=True)
            records[days[i]] = dict(picks=picks, decided_at=cutoff.isoformat(), sha256=None)
        window = {s: frame.loc[closes[left]:closes[right]].copy() for s, frame in frames.items()}
        marked = flags.loc[(flag_days >= days[left]) & (flag_days <= days[right])]
        rows = list(simulate(market, records, window, marked, lots))
        return dict(summarize(rows), signals={str(d): r["picks"] for d, r in records.items()})

    return dict(schema="prism.agent-backtest.v1", mode="historical_latest_revisions",
                limitation="使用当前可见的修订行情、质量标记和指定股票池，无法还原历史时点的数据版本及成分。",
                market=code, benchmark=bench, policy="knn20-v1", unit="decimal",
                daily=info, symbols=symbols, split=str(split), capital_per_segment=CAPITAL,
                development=segment(0, boundary), holdout=segment(boundary, len(days)-1))
