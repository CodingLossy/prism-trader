"""Allocation-only research: selected names and total exposure remain fixed."""
from math import fsum, sqrt

import numpy as np
import pandas as pd

from prism_trader.backtest.execution_lab import compare


def equal_risk(covariance):
    """Cyclic coordinate updates for x_i (C x)_i = 1, then normalize."""
    x = 1 / np.sqrt(np.diag(covariance))
    for _ in range(500):
        for i, row in enumerate(covariance):
            a = row[i]
            b = row @ x - a*x[i]
            root = sqrt(b*b + 4*a)
            x[i] = 2/(b+root) if b >= 0 else (root-b)/(2*a)
        if np.max(np.abs(x*(covariance@x) - 1)) < 1e-9:
            return x/x.sum()
    raise ValueError("风险贡献未收敛")


def capped(weights, total, limit):
    """Fix names at their cap, then split the remaining budget proportionally."""
    if total > len(weights)*limit + 1e-12:
        raise ValueError("单标的上限不足以容纳原目标")
    out = np.zeros(len(weights))
    active = np.ones(len(weights), dtype=bool)
    while active.any():
        proposed = weights * (total - out.sum()) / weights[active].sum()
        over = active & (proposed > limit)
        if not over.any():
            out[active] = proposed[active]
            break
        out[over] = limit
        active[over] = False
    return out


def allocation(plan, closes):
    if plan["status"] != "evaluated" or plan["mode"] != "normal":
        raise ValueError("仅接受正常模式的完整研究决策")
    original = {s:r["target"] for s,r in plan["positions"].items()}
    names = sorted(s for s,w in original.items() if w > 0)
    result = dict(inverse=original.copy(), parity=original.copy())
    if not names:
        return dict(result, status="cash")
    if closes.index[-1].isoformat() != plan["session"]:
        raise ValueError("决策日与收盘日不一致")
    prices = closes.iloc[-61:][names].to_numpy(dtype=float, na_value=np.nan)
    if len(prices) < 61 or not np.isfinite(prices).all() or (prices <= 0).any():
        return dict(result, status="insufficient")
    moves = prices[1:]/prices[:-1] - 1
    cov = np.atleast_2d(np.cov(moves, rowvar=False, ddof=1))
    if not np.isfinite(cov).all() or min(np.diag(cov)) < 1e-12:
        return dict(result, status="insufficient")
    # Fixed 10% shrinkage towards a diagonal matrix stabilizes collinear names.
    cov = .9*cov + .1*np.diag(np.diag(cov))
    total = fsum(original.values())
    limit = .33*plan["budget"]
    diagnostics = {}
    for name, raw in (("inverse",1/np.sqrt(np.diag(cov))), ("parity",equal_risk(cov))):
        w = capped(raw, total, limit)
        result[name].update({s:float(x) for s,x in zip(names,w,strict=True)})
        contributions = w * (cov@w)
        diagnostics[name] = dict(capped=int(np.count_nonzero(w >= limit-1e-10)),
                                 risk_share=dict(zip(names,(contributions/contributions.sum()).tolist(),strict=True)))
    return dict(result, status="evaluated", diagnostics=diagnostics)


def evaluate(frames, universe, benchmark, replay):
    closes = pd.DataFrame({s:frames[s]["adj_close"] for s in universe})
    history = []

    def variants(schedules, _benchmark):
        books = dict(inverse={}, parity={})
        for plan in replay["decisions"]:
            i = closes.index.get_loc(pd.Timestamp(plan["session"]).date())
            row = allocation(plan, closes.iloc[:i+1])
            history.append(dict(day=plan["session"], **row))
            for key in books:
                books[key][i] = row[key]
        return books

    runs = compare(frames, universe, benchmark, replay, variants=variants)
    return dict(history=history, results=runs)
