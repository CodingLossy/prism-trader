"""Fixed historical comparisons of cash timing, isolated from the trading engine."""
from math import fsum
from statistics import fmean

import numpy as np
import pandas as pd

from prism_trader.backtest.sector_lab import CAPITAL, _metrics
from prism_trader.paper.decision import decide
from prism_trader.paper.shadow import _rebalance


def _scaled(weights, fraction):
    return {s: w * fraction for s, w in weights.items()}


def _schedule(closes, universe, benchmark, decisions):
    """Generate close signals only. Never re-rank individual securities between months."""
    plans = {d["session"]: d for d in decisions}
    schedules = {k: {} for k in ("static", "dynamic", "gradual", "fast", "trend_risk", "combined")}
    previous_full = None
    watching = False
    for i, day in enumerate(closes.index):
        plan = plans.get(day.isoformat())
        if plan is not None:
            if plan["status"] != "evaluated" or plan["mode"] != "normal":
                raise ValueError("实验仅接受正常模式下的完整月度研究快照")
            rows = plan["positions"]
            static = {s: min(.33, fmean(r["votes"].values())) for s, r in rows.items()}
            dynamic = {s: r["target"] for s, r in rows.items()}
            budget = plan["budget"]
            schedules["static"][i] = static
            schedules["dynamic"][i] = dynamic
            schedules["fast"][i] = dynamic
            watching = budget == 0
            # Step down at most half a budget per month. Never initiate on a veto.
            schedules["gradual"][i] = (_scaled(previous_full, .5)
                                        if budget == 0 and previous_full else dynamic)
            # Keep the previous sleeve on the first step down. Only a flat book
            # may resume in the middle of a month, never replace a retained half.
            schedules["combined"][i] = schedules["gradual"][i]
            resume_flat = watching and not any(schedules["combined"][i].values())
            previous_full = dynamic if budget == 1 else None
            history = closes[benchmark].iloc[i-99:i+1]
            if len(history) != 100:
                raise ValueError("趋势判断缺少 100 日历史")
            trend = 1. if history.iloc[-1] > history.mean() else 0.
            schedules["trend_risk"][i] = _scaled(plan["stress"]["target"], trend)
        elif watching:
            check = decide(session=day, closes=closes.iloc[:i+1], benchmark=benchmark,
                           universe=universe, strategies={"frozen": static}, held={})
            if check["status"] == "evaluated" and check["budget"] > 0:
                schedules["fast"][i] = _scaled(static, .5)
                if resume_flat:
                    schedules["combined"][i] = schedules["fast"][i]
                watching = False
    return schedules


def _simulate(opens, closes, start, orders, cost_bps):
    cash, shares = 1., {}
    curve = [cash]
    turnover = fees = 0.
    flat = 0
    log = []

    def nav(prices):
        return cash + fsum(q * prices[s] for s, q in shares.items())

    for i in range(start + 1, len(closes)):
        if i-1 in orders:
            prices = opens.iloc[i]
            value = nav(prices)
            weights = orders[i-1]
            cash, shares, fee, traded = _rebalance(value, shares, weights, prices, cost_bps)
            turnover += traded / value
            fees += fee
            log.append(dict(signal=closes.index[i-1].isoformat(), execution=closes.index[i].isoformat(),
                            exposure=fsum(weights.values()), fee=float(fee)))
        flat += not shares
        curve.append(nav(closes.iloc[i]))
    # Carry the account over year boundaries; the initial NAV is the first base.
    years = {}
    base = curve[0]
    for offset, day in enumerate(closes.index[start+1:], 1):
        if offset == len(curve)-1 or closes.index[start+offset+1].year != day.year:
            years[str(day.year)] = float(curve[offset]/base - 1)
            base = curve[offset]
    return np.array(curve)*CAPITAL, dict(turnover=float(turnover), fees=float(fees),
                                         cash_days=flat, orders=log, annual=years)


def compare(frames, universe, benchmark, replay):
    """Use the matching five-sector monthly replay and already validated adjusted bars."""
    opens, closes = [pd.DataFrame({s: frames[s][col] for s in [*universe, benchmark]})
                     for col in ("open", "close")]
    schedules = _schedule(closes, universe, benchmark, replay["decisions"])
    start = min(schedules["dynamic"])
    cost = replay["cost_bps"]
    market, _ = _simulate(opens, closes, start, {start: {benchmark: .98}}, cost)
    runs = {}
    for key, orders in schedules.items():
        path, info = _simulate(opens, closes, start, orders, cost)
        runs[key] = dict(**info, **_metrics(path, market))
        if key in ("static", "dynamic"):
            old = replay["results"][key]
            for field, original in (("net_return", "net_return"), ("max_drawdown", "drawdown"),
                                    ("turnover", "turnover"), ("fees", "costs")):
                if not np.isclose(runs[key][field], old[original], rtol=1e-10, atol=1e-12):
                    raise ValueError("原组合复算未通过，请检查行情及费用口径")
    return runs
