"""只读回放摘要，隔离每日模拟与历史研究。"""
import hashlib
import math
from datetime import date

from prism_trader import sec
from prism_trader.paper.decision import REENTRY, market_budget
from prism_trader.paper.strategy_monitor import monitor


def _day(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("日期格式异常")
    return day


def _state(plan):
    if plan["status"] != "evaluated" or plan["mode"] != "normal":
        raise ValueError("非基础回放")
    budget = plan["budget"]
    prior, current = plan["observations"]
    if (_day(prior["session"]) >= _day(plan["session"]) or current["session"] != plan["session"]
            or any(not math.isfinite(o["benchmark_return"]) or not 0 <= o["breadth"] <= 1
                   for o in (prior, current)) or market_budget((prior, current))[0] != budget):
        raise ValueError("市场观察异常")
    targets = {s: p["target"] for s, p in plan["positions"].items() if p["target"] != 0}
    if (budget not in (0, .5, 1) or any(not 0 < w <= .33 for w in targets.values())
            or not math.isclose(math.fsum(targets.values()) + plan["cash"], 1)
            or math.fsum(targets.values()) > budget + 1e-9):
        raise ValueError("目标异常")
    return budget, targets


def summarize(replay, today):
    plans = replay["decisions"]
    plan = plans[-1]
    days = [_day(p["session"]) for p in plans]
    market = plan["market"]
    if (days != sorted(set(days)) or not days[-1] <= _day(replay["end"]) <= today
            or any(p["market"] != market for p in plans)):
        raise ValueError("回放范围异常")
    budget, targets = _state(plan)
    if len(plans) == 1:
        change = "首次记录"
    else:
        old, previous = _state(plans[-2])
        changes = []
        if old != budget:
            changes.append(f"预算从 {old:.0%} 调至 {budget:.0%}")
        for s in sorted(previous.keys() | targets.keys()):
            a, b = previous.get(s, 0), targets.get(s, 0)
            if not math.isclose(a, b, abs_tol=1e-10):
                changes.append(f"{s} {a:.1%} → {b:.1%}")
        change = f"对比 {days[-2]}，" + ("、".join(changes) or "预算与目标仓位无新变化")
    obs = plan["observations"][-1]
    summary = (f"{change}。基准 20 日涨跌 {obs['benchmark_return']:+.2%}，上涨占比 {obs['breadth']:.0%}。"
               f"预算 {budget:.0%}，目标现金 {plan['cash']:.1%}。"
               "基准不涨或上涨占比低于 40% 时退至全现金。" + REENTRY)
    # Only the decision close matters, even when the replay extends beyond it.
    history = monitor(dict(decisions=[plan], end=plan["session"], reviews=replay["reviews"]))[-1]
    items = [summary]
    strategies = history["strategies"]
    if not strategies:
        items.append(f"已满 20 个交易日且互不重叠的区间共 {history['count']} 段。{history['note']}")
    for key in sorted(strategies)[:2]:
        row = strategies[key]
        if not all(math.isfinite(v) for v in (row["recent"]["net"], row["recent"]["vs_equal"],
                                              row["recent"]["double_vs_equal"], row["change"])):
            raise ValueError("收益异常")
        items.append(f"策略 {key.removeprefix('strategy:')} · {row['message']}")
    source = replay.get("source") or "来源未标注"
    snapshot = dict(budget=budget, cash=plan["cash"], breadth=obs["breadth"],
                    benchmark=obs["benchmark_return"], synthetic=source == "合成行情示例，不代表真实表现")
    if len(plans) > 1:
        snapshot.update(previous=plans[-2]["session"], prior_budget=old)
    return dict(snapshot=snapshot, session=plan["session"], market=market, count=history["count"], items=items,
                title=f"{market} 历史回测 · 决策日 {days[-1]} · {source}",
                note="仅观察，缺少独立样本外验证，未准入日常模拟。历史目标不改变模拟仓位或熔断状态。")


def read(path, today):
    try:
        with path.open("rb") as stream:
            raw = stream.read(sec.MAX_BYTES + 1)
        result = summarize(sec._parse(raw), today)
        result["sha256"] = hashlib.sha256(raw).hexdigest()
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError, RecursionError):
        return dict(title="历史回测不可用", items=[], note="请核对回放文件、日期与数据完整性。")
