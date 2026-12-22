"""Fail-closed, offline comparisons of price-risk and allocation research results."""
from itertools import product
from math import isfinite, isclose
import re

WINDOWS = {"early":"2008–2018", "seen":"2019.08–2025", "late":"2026.01–11"}
MODES = {"whole":"整股即时", "fractional":"碎股即时", "delayed":"延迟到账", "retry":"次日补一次"}
COSTS = (10, 20)
PAIRS = {
    "common": ("逐只取低", "original", "原趋势风控"),
    "bounded": ("交叉取价压力", "common", "逐只取低"),
    "vol20": ("20 日波动限制", "bounded", "交叉取价压力"),
    "multi": ("多窗口波动限制", "vol20", "20 日波动限制"),
    "inverse": ("逆波动率配置", "dynamic", "原动态配置"),
    "parity": ("风险平价配置", "dynamic", "原动态配置"),
}


def metrics(row):
    values = [row[k] for k in ("net_return", "max_drawdown", "turnover")]
    if (any(type(v) not in (float, int) or not isfinite(v) for v in values)
            or values[0] < -1 or not -1 <= values[1] <= 0 or values[2] < 0):
        raise ValueError("指标缺失或越界")
    return values


def changed_positions(first, second):
    left, right = ([o for o in orders if o["fresh"]] for orders in (first, second))
    dates = [o["day"] for o in left]
    if (not dates or dates != sorted(set(dates)) or dates != [o["day"] for o in right]):
        raise ValueError("组合调仓日期未对齐")
    return sum(any(not isclose(a.get(s, 0.), b.get(s, 0.), rel_tol=1e-12, abs_tol=1e-10)
                   for s in a.keys() | b.keys())
               for a,b in ((x["shares"],y["shares"]) for x,y in zip(left,right,strict=True)))


def changed_target(row, key, base):
    a, b = row[key], row[base]
    if (not a or a.keys() != b.keys()
            or any(not isfinite(v) or not 0 <= v <= 1 for v in (*a.values(), *b.values()))):
        raise ValueError("目标权重不完整")
    return any(abs(a[s]-b[s]) > 1e-10 for s in a)


def compare(risk, balance):
    symbols = {"XLF.US","XLK.US","XLV.US","XLE.US","XLI.US","SPY.US"}
    if (set(risk["sha256"]) != symbols or set(balance["sha256"]) != symbols
            or any(not re.fullmatch("[0-9a-f]{64}", sources.get(feed) or "")
                   for sources in risk["sha256"].values() for feed in ("yahoo","tencent"))
            or any(risk["sha256"][s]["yahoo"] != balance["sha256"][s] for s in symbols)):
        raise ValueError("两份实验的原始数据版本不一致或缺少核对源")
    rows = {name: [] for name in PAIRS}
    for window in WINDOWS:
        trials = risk[window]["trials"]
        by_key = {(r["cost"], r["mode"]): r["results"] for r in trials}
        if len(by_key) != len(trials) or set(by_key) != set(product(COSTS, MODES)):
            raise ValueError("成本与执行方式重复或缺失")
        dates = [d["day"] for d in risk[window]["decisions"]]
        if not dates or dates != sorted(set(dates)):
            raise ValueError("决策时间线不完整")
        for cost in COSTS:
            section = balance[window][str(cost)]
            if dates != [d["day"] for d in section["history"]]:
                raise ValueError("两份实验的决策日期不一致")
            for mode in MODES:
                prices = by_key[cost, mode]
                runs = section["results"]
                if metrics(prices["original"]) != metrics(runs["trend_risk"][mode]):
                    raise ValueError("共同对照组未通过复算")
                for key, (_, base, _) in PAIRS.items():
                    if base == "dynamic":
                        a, b = runs[key][mode], runs[base][mode]
                        active = changed_positions(a["orders"], b["orders"])
                    else:
                        a, b = prices[key], prices[base]
                        active = sum(changed_target(d, key, base) for d in risk[window]["decisions"])
                    candidate, control = metrics(a), metrics(b)
                    net, draw, turn = (x-y for x,y in zip(candidate, control, strict=True))
                    rows[key].append(dict(window=window, cost=cost, mode=mode, active=active,
                                          net=net, draw=draw, turnover=turn, candidate=candidate,
                                          control=control))
    return rows


def verdict(rows):
    main = [r for r in rows if r["mode"] == "whole"]
    if not any(r["active"] for r in main):
        return "未触发对照差异"
    if any(r["net"] < -1e-10 or r["draw"] < -1e-10 for r in main):
        return "存在收益或回撤退步"
    if any(not r["active"] for r in main):
        return "部分区间缺少差异"
    if any(r["net"] < -1e-10 or r["draw"] < -1e-10 for r in rows):
        return "执行条件敏感"
    return "需前瞻复核"
