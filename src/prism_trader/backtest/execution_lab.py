"""Research-only execution sensitivity. Signals use adjusted bars, fills use historical prices."""
from math import floor, fsum, isfinite

import numpy as np
import pandas as pd

from prism_trader.backtest.sector_lab import CAPITAL, _metrics
from prism_trader.backtest.reentry_lab import _schedule
from prism_trader.backtest.regime_attribution import attribute, states


def _finance(requests, prices, cash, rate, whole):
    """Scale all buys equally before rounding. No preferential fill by ticker."""
    required = fsum(q * prices[s] * (1 + rate) for s, q in requests.items())
    ratio = min(1., cash / required) if required else 1.
    fills = {s: floor(q * ratio) if whole else q * ratio for s, q in requests.items()}
    return fills, {s: q - fills[s] for s, q in requests.items() if q > fills[s]}


def simulate(market, start, schedule, cost_bps, mode):
    """Open-target experiment. Delay locks sale proceeds until the next trading open."""
    if mode not in ("fractional", "whole", "delayed", "retry"):
        raise ValueError("未知执行模式")
    if not isfinite(cost_bps) or not 0 <= cost_bps <= 100:
        raise ValueError("费用超出实验范围")
    whole = mode != "fractional"
    delayed = mode in ("delayed", "retry")
    rate = cost_bps / 10000
    cash, locked = float(CAPITAL), 0.
    shares = dict.fromkeys(market, 0)
    retry = {}
    curve = [cash]
    log = []
    fees = turnover = 0.
    # Convert each aligned column once instead of indexing individual pandas cells per fill.
    data = {s: {c: f[c].to_numpy(dtype=float) for c in ("open", "close", "split", "dividend")}
            for s, f in market.items()}
    days = next(iter(market.values())).index
    for i in range(start+1, len(days)):
        cash += locked
        locked = 0.
        prices = {s: float(a["open"][i]) for s, a in data.items()}
        for s, a in data.items():
            factor = float(a["split"][i])
            if not factor.is_integer() or factor < 1:
                raise ValueError("不支持非整数拆股，须先核对分派事件")
            shares[s] *= int(factor)
            if s in retry:
                retry[s] *= int(factor)
            # Ex-date entitlement is an asset, but cannot fund same-open buys.
            locked += shares[s] * float(a["dividend"][i])
        if i-1 in schedule or retry:
            value = cash + locked + fsum(shares[s]*prices[s] for s in shares)
            fresh = i-1 in schedule
            sold = 0.
            if fresh:
                weights = schedule[i-1]
                if (not weights.keys() <= shares.keys() or fsum(weights.values()) > 1+1e-12
                        or any(not isfinite(w) or w < 0 for w in weights.values())):
                    raise ValueError("目标不合法")
                requests = {}
                for s, q in shares.items():
                    goal = value * weights.get(s, 0.) / prices[s]
                    if whole:
                        goal = floor(goal)
                    if goal < q:
                        sold += (q-goal)*prices[s]
                        shares[s] = goal
                    elif goal > q:
                        requests[s] = goal-q
                if delayed:
                    locked += sold*(1-rate)
                else:
                    cash += sold*(1-rate)
            else:
                requests = retry
            fills, missing = _finance(requests, prices, cash, rate, whole)
            bought = fsum(fills[s]*prices[s] for s in fills)
            cash -= bought*(1+rate)
            if cash < -1e-8:
                raise ArithmeticError("可用资金不足")
            cash = max(cash, 0.)
            for s, quantity in fills.items():
                shares[s] += quantity
            retry = missing if fresh and mode == "retry" else {}
            turnover += (sold+bought)/value
            fees += (sold+bought)*rate
            log.append(dict(day=days[i].isoformat(), fresh=fresh, sold=sold, bought=bought,
                            missing=missing, available=cash, locked=locked, shares=shares.copy()))
        curve.append(cash + locked + fsum(shares[s]*float(a["close"][i]) for s,a in data.items()))
    return np.asarray(curve), dict(orders=log, turnover=turnover, fees_usd=fees,
                                   shortfalls=sum(bool(x["missing"]) and x["fresh"] for x in log))


def compare(frames, universe, benchmark, replay, *, variants=None):
    adjusted = pd.DataFrame({s: frames[s]["adj_close"] for s in [*universe, benchmark]})
    schedules = _schedule(adjusted, universe, benchmark, replay["decisions"])
    start = min(schedules["dynamic"])
    cost = replay["cost_bps"]
    market = {s: frames[s] for s in universe}
    extra = {}
    if variants is not None:
        extra = variants(schedules, benchmark)
        if schedules.keys() & extra.keys():
            raise ValueError("实验不得替换原有对照组")
        schedules = {**schedules, **extra}
    extended = {**market, benchmark:frames[benchmark]}
    reference, _ = simulate({benchmark:frames[benchmark]}, start, {start:{benchmark:.98}},
                            cost, "fractional")
    labels = states(adjusted[benchmark], start)
    runs = {k: {} for k in schedules}
    for mode in ("fractional", "whole", "delayed", "retry"):
        books = {k: simulate(extended if k in extra else market, start, orders, cost, mode)
                 for k, orders in schedules.items()}
        baseline = books["dynamic"][0]
        for key, (path, details) in books.items():
            runs[key][mode] = dict(**_metrics(path, reference), **details,
                                   regimes=attribute(labels, path, baseline))
    return runs
