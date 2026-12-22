"""Read-only attribution for a single frozen rebalance from a common portfolio."""
from math import fsum
from statistics import fmean


def attribution(trials, prices, base):
    rows = {}
    for name, (cash, units, fee, turnover) in trials.items():
        net = float((cash + fsum(q * prices[s] for s, q in units.items())) / base - 1)
        drag = float(fee / base)
        rows[name] = dict(net=net, gross=net + drag, cost=drag,
                          turnover=float(turnover / base), double_cost=net - drag)
    return rows


def evidence(reviews):
    """Caller appends reviews only after their closing price becomes available."""
    result = {}
    for horizon in (5, 20, 60):
        samples = [r["trials"] for r in reviews if r["horizon"] == horizon]
        summary = {}
        for name in samples[0] if samples else ():
            def mean(metric):
                return fmean(row[name][metric] for row in samples)

            gross = mean("gross") - fmean(row["ungated"]["gross"] for row in samples)
            extra = mean("cost") - fmean(row["ungated"]["cost"] for row in samples)
            net = gross - extra
            summary[name] = dict(
                gross_edge=gross, extra_cost=extra, net_edge=net, double_cost_edge=net-extra,
                turnover=mean("turnover"),
                vs_benchmark=mean("net") - fmean(row["benchmark"]["net"] for row in samples),
                message=(f"与静态组合相比，平均费前差 {gross:+.3%}，交易成本差 {extra:+.3%}，"
                         f"扣费后差 {net:+.3%}。同样交易按双倍费用计算，差 {net-extra:+.3%}。"))
        result[str(horizon)] = dict(
            count=len(samples), comparisons=summary,
            note=(f"已有 {len(samples)} 次满 {horizon} 个交易日的观察，区间可能重叠，不能据此认定策略有效。"
                  if samples else f"还没有满 {horizon} 个交易日的观察，证据不足。"))
    return result
