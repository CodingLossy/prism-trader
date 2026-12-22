"""Close-dated, descriptive market participation and co-movement diagnostics."""
from math import fsum
from statistics import fmean

import numpy as np


def participation(opens, closes, universe, cost_bps):
    """Four adjacent five-session trials ending at the supplied decision close."""
    if len(closes) < 41:
        return dict(status="unknown", message="未满 41 个交易日，无法比较近期表现。")
    names = sorted(universe)
    days = closes.index[-41:]
    prices = closes.iloc[-41:][names].to_numpy(dtype=float)
    entries = opens.iloc[-41:][names].to_numpy(dtype=float)
    fee = cost_bps / 10000
    blocks = []
    for i in (20, 25, 30, 35):
        # Tie break by symbol. Rank before the next opening gap.
        ranking = prices[i] / prices[i-20] - 1
        leader = int(ranking.argmax())
        payoff = prices[i+5] * (1-fee) / (entries[i+1] * (1+fee)) - 1
        blocks.append(dict(signal=days[i].isoformat(),
                           entry=days[i+1].isoformat(),
                           end=days[i+5].isoformat(),
                           leader=names[leader], leader_net=float(payoff[leader]),
                           positive=int((payoff > 0).sum()), total=len(names),
                           equal_net=float(payoff.mean())))
    wins = sum(b["leader_net"] > 0 for b in blocks)
    edge = fmean(b["leader_net"]-b["equal_net"] for b in blocks)
    last = blocks[-1]
    return dict(status="evaluated", blocks=blocks, leader_wins=wins, leader_edge=edge,
                message=(f"最近 5 日，扣除双边费用后有 {last['positive']}/{len(names)} 只盈利。"
                         f"过去 4 段中，前期领涨标的有 {wins} 段盈利，"
                         f"相对等权的平均收益差为 {edge*100:+.2f} 个百分点。"))


def concentration(closes, plan):
    """Group connected targets with at least 0.80 positive daily correlation."""
    if plan["status"] != "evaluated":
        return dict(status=plan["status"])
    weights = {s: r["target"] for s, r in plan["positions"].items()}
    names = sorted(s for s, w in weights.items() if w)
    if len(names) > 1 and len(closes) < 61:
        return dict(status="unknown", message="历史不足，无法估算 60 日相关性。")
    groups = []
    edges = []
    target = weights.copy()
    if len(names) > 1:
        prices = closes.iloc[-61:][names].to_numpy(dtype=float)
        returns = prices[1:] / prices[:-1] - 1
        if not np.isfinite(returns).all() or (returns.std(axis=0) < 1e-12).any():
            return dict(status="unknown", message="价格无有效波动，相关性无法判断。")
        corr = np.corrcoef(returns.T)
        neighbors = {s: set() for s in names}
        for j, right in enumerate(names):
            for i, left in enumerate(names[:j]):
                if corr[i, j] >= .8:
                    neighbors[left].add(right)
                    neighbors[right].add(left)
                    edges.append(dict(pair=[left, right], correlation=float(corr[i, j])))
        seen = set()
        for name in names:
            if name in seen or not neighbors[name]:
                continue
            todo, component = [name], set()
            while todo:
                symbol = todo.pop()
                if symbol not in component:
                    component.add(symbol)
                    todo.extend(neighbors[symbol] - component)
            seen.update(component)
            members = sorted(component)
            weight = fsum(weights[s] for s in members)
            scale = min(1., .5/weight)
            for s in members:
                target[s] *= scale
            groups.append(dict(members=members, weight=weight, capped=weight*scale))
    message = "；".join(f"{'、'.join(g['members'])} 合计 {g['weight']:.1%}，"
                       f"实验目标 {g['capped']:.1%}" for g in groups)
    if not message:
        message = "目标不足两只，无需分组。" if len(names) < 2 else "未发现达到阈值的组合，仍可能存在共同风险。"
    return dict(status="evaluated", groups=groups, edges=edges, target=target,
                cash=max(0., 1-fsum(target.values())), message=message)
