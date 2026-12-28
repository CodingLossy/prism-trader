"""Isolated next-open replay of precomputed, close-dated strategy snapshots."""
from __future__ import annotations

import json
from datetime import date
from math import fsum, isfinite
from statistics import fmean

import numpy as np
import pandas as pd

from prism_trader.paper.position_review import review_positions
from prism_trader.paper.attribution import attribution, evidence
from prism_trader.paper.decision import decide
from prism_trader.paper.stress import stress_decision
from prism_trader.paper.lifecycle import Lifecycle
from prism_trader.paper.market_diagnostics import concentration, participation


def _rebalance(nav, current, weights, prices, cost_bps):
    target = {s: nav * w for s, w in weights.items() if w}
    traded = fsum(abs(target.get(s, 0) - current.get(s, 0) * prices[s])
                  for s in target.keys() | current.keys())
    fee = traded * cost_bps / 10000
    remaining = nav - fee - fsum(target.values())
    if remaining < -nav * 1e-12:
        raise ValueError("目标仓位没有给交易费用留足现金")
    return max(0., remaining), {s: v / prices[s] for s, v in target.items()}, fee, traded


def replay(opens, closes, snapshots, benchmark, universe, *, cost_bps=10, loss_limit=None,
           lifecycle=False, diagnostics=False):
    """Fractional research portfolios, rebalance only on supplied decision dates."""
    if not isfinite(cost_bps) or not 0 <= cost_bps <= 100:
        raise ValueError("单边费用须在 0 至 100 个基点之间")
    if (not opens.index.equals(closes.index) or not opens.columns.equals(closes.columns)
            or not closes.index.is_unique or not closes.index.is_monotonic_increasing
            or not closes.columns.is_unique or not snapshots
            or not set(snapshots).issubset(closes.index)
            or not set([benchmark, *universe]).issubset(closes.columns)):
        raise ValueError("开收盘与信号交易日或标的未对齐")
    for frame in (opens, closes):
        prices = frame.to_numpy(dtype=float, na_value=np.nan)
        if not np.isfinite(prices).all() or (prices <= 0).any():
            raise ValueError("回放需要完整的正价格")
    first = snapshots[min(snapshots)]
    if not first:
        raise ValueError("缺少策略")
    for group in snapshots.values():
        if (group.keys() != first.keys() or any(not weights or weights.keys() != first[k].keys()
                or not set(weights).issubset(closes.columns) for k, weights in group.items())):
            raise ValueError("策略或标的覆盖不一致，零权重也须保留")
    names = ["dynamic", "static", "benchmark", "cash", *("strategy:"+k for k in first)]
    if loss_limit is not None:
        names.append("stress")
    tracker = Lifecycle(first) if lifecycle else None
    if tracker:
        names.extend(("lifecycle", "matched"))
    if diagnostics:
        names.extend(("cluster", "cluster_matched"))
    cash = dict.fromkeys(names, 1.)
    units = {k: {} for k in names}
    curves = {k: [1.] for k in names}
    costs = dict.fromkeys(names, 0.)
    turnover = dict.fromkeys(names, 0.)
    log = []
    reviews = []
    checkpoints = {}
    pending = {}

    def value(name, prices):
        return cash[name] + fsum(q * prices[s] for s, q in units[name].items())

    for i in range(closes.index.get_loc(min(snapshots)), len(closes)):
        day = closes.index[i]
        if pending:
            prices = opens.iloc[i]
            # Independent frozen portfolios for attribution, never input to decide().
            nav_before = value("dynamic", prices)
            alternatives = {"chosen": pending["dynamic"], "ungated": pending["static"],
                            "benchmark": {benchmark: .98},
                            "equal": {s: .98 / len(universe) for s in universe},
                            **{k: w for k, w in pending.items() if k.startswith("strategy:")}}
            frozen = {k: _rebalance(nav_before, units["dynamic"], w, prices, cost_bps)
                      for k, w in alternatives.items()}
            frozen["unchanged"] = (cash["dynamic"], units["dynamic"], 0., 0.)
            for name, weights in pending.items():
                nav = value(name, prices)
                cash[name], units[name], fee, traded = _rebalance(nav, units[name], weights, prices, cost_bps)
                costs[name] += fee
                turnover[name] += traded / nav
            log[-1]["execution"] = day.isoformat()
            for horizon in (5, 20, 60):
                checkpoints.setdefault(i + horizon - 1, []).append(
                    (log[-1]["session"], horizon, nav_before, frozen, i))
            pending = {}
        prices = closes.iloc[i]
        for signal, horizon, base, frozen, entry in checkpoints.pop(i, []):
            trials = attribution(frozen, prices, base)
            positions = review_positions(frozen, opens.iloc[entry], prices, base, cost_bps)
            outcomes = {k: trials[k]["net"] for k in ("chosen", "unchanged", "ungated")}
            reviews.append(dict(signal=signal, horizon=horizon, as_of=day.isoformat(),
                                execution=opens.index[entry].isoformat(), positions=positions,
                                trials=trials, **outcomes))
            if tracker:
                tracker.observe(reviews[-1])
        for name in names:
            curves[name].append(float(value(name, prices)))
        if day not in snapshots:
            continue
        group = snapshots[day]
        held = {s: float(q * prices[s] / curves["dynamic"][-1]) for s, q in units["dynamic"].items()}
        plan = decide(session=day, closes=closes.iloc[:i+1], benchmark=benchmark,
                      universe=universe, strategies=group, held=held)
        if plan["status"] != "evaluated":
            raise ValueError("历史不足，无法公平对照")
        if loss_limit is not None:
            own = {s: float(q * prices[s] / curves["stress"][-1])
                   for s, q in units["stress"].items()}
            stress = stress_decision(session=day, closes=closes.iloc[:i+1], benchmark=benchmark,
                                     universe=universe, strategies=group, held=own,
                                     loss_limit=loss_limit)
            if stress["status"] != "evaluated":
                raise ValueError(stress["message"])
            plan["stress"] = stress
            pending["stress"] = stress["target"]
        if tracker:
            plan["lifecycle"] = tracker.allocation(plan)
            pending["lifecycle"] = plan["lifecycle"]["target"]
        if diagnostics:
            plan["participation"] = participation(opens.iloc[:i+1], closes.iloc[:i+1], universe, cost_bps)
            cluster = concentration(closes.iloc[:i+1], plan)
            plan["concentration"] = cluster
            if cluster["status"] != "evaluated":
                # Preserve the base targets when correlation cannot be estimated.
                pending["cluster"] = {s: r["target"] for s, r in plan["positions"].items()}
            else:
                pending["cluster"] = cluster["target"]
        if tracker or diagnostics:
            original = {s: row["target"] for s, row in plan["positions"].items()}
            exposure = fsum(original.values())
            for book, control in (("lifecycle", "matched"), ("cluster", "cluster_matched")):
                if book in pending:
                    ratio = fsum(pending[book].values()) / exposure if exposure else 0.
                    pending[control] = {s: w * ratio for s, w in original.items()}
                    if book == "lifecycle":
                        plan["lifecycle"]["matched"] = pending[control]
        plan["execution"] = None
        plan["evidence"] = evidence(reviews)
        log.append(plan)
        pending["dynamic"] = {s: d["target"] for s, d in plan["positions"].items()}
        pending["static"] = {s: min(.33, fmean(d["votes"].values())) for s, d in plan["positions"].items()}
        for key, weights in group.items():
            pending["strategy:"+key] = weights
        if len(log) == 1:
            pending["benchmark"] = {benchmark: .98}
    results = {}
    for name, path in curves.items():
        drawdown = np.array(path) / np.maximum.accumulate(path) - 1
        results[name] = dict(net_return=path[-1]-1, drawdown=float(drawdown.min()),
                             costs=float(costs[name]), turnover=float(turnover[name]))
    return dict(start=log[0]["session"], end=closes.index[-1].isoformat(),
                cost_bps=cost_bps, results=results, decisions=log, reviews=reviews,
                evidence=evidence(reviews))


def evaluate_oos(
    opens,
    closes,
    snapshots,
    benchmark,
    universe,
    split_date,
    *,
    cost_bps=10,
    double_cost_bps=20,
    loss_limit=None,
):
    """Frozen-parameter out-of-sample comparison of dynamic vs static allocation."""
    if not snapshots:
        raise ValueError("缺少策略快照")
    in_sample_keys = [d for d in sorted(snapshots) if d <= split_date]
    oos_keys = [d for d in sorted(snapshots) if d > split_date]
    if not in_sample_keys or not oos_keys:
        raise ValueError("split_date 必须将快照划分为非空的样本内和样本外两部分")

    oos_snaps = {d: snapshots[d] for d in oos_keys}
    base_run = replay(
        opens, closes, oos_snaps, benchmark, universe,
        cost_bps=cost_bps, loss_limit=loss_limit,
    )
    double_run = replay(
        opens, closes, oos_snaps, benchmark, universe,
        cost_bps=double_cost_bps, loss_limit=loss_limit,
    )

    dyn = base_run["results"]["dynamic"]
    sta = base_run["results"]["static"]
    bmk = base_run["results"]["benchmark"]
    dyn2 = double_run["results"]["dynamic"]
    sta2 = double_run["results"]["static"]

    # Missed rebound cost over settled 20-session reviews where static gained more than dynamic
    missed = [
        max(0.0, float(r["ungated"] - r["chosen"]))
        for r in base_run["reviews"]
        if r["horizon"] == 20 and r["ungated"] > 0
    ]
    missed_avg = float(fmean(missed)) if missed else 0.0
    missed_max = float(max(missed)) if missed else 0.0

    dd_improvement = float(dyn["drawdown"] - sta["drawdown"])
    net_diff = float(dyn["net_return"] - sta["net_return"])
    net_diff_2x = float(dyn2["net_return"] - sta2["net_return"])
    dd_imp_2x = float(dyn2["drawdown"] - sta2["drawdown"])

    if len(oos_keys) < 6:
        verdict = "inconclusive"
    elif dd_imp_2x >= 0.0 and net_diff_2x >= -0.05:
        verdict = "pass"
    else:
        verdict = "fail"

    return dict(
        schema="prism.shadow.oos.v1",
        split_date=split_date.isoformat(),
        in_sample_decisions=len(in_sample_keys),
        oos_decisions=len(oos_keys),
        oos_start=base_run["start"],
        oos_end=base_run["end"],
        cost_bps=cost_bps,
        double_cost_bps=double_cost_bps,
        oos_results=dict(dynamic=dyn, static=sta, benchmark=bmk),
        dynamic_vs_static=dict(
            net_return_diff=net_diff,
            drawdown_improvement=dd_improvement,
            turnover_diff=float(dyn["turnover"] - sta["turnover"]),
            cost_diff=float(dyn["costs"] - sta["costs"]),
            missed_rebound_20d_mean=missed_avg,
            missed_rebound_20d_max=missed_max,
            missed_rebound_samples=len(missed),
        ),
        double_cost_sensitivity=dict(
            net_return_diff=net_diff_2x,
            drawdown_improvement=dd_imp_2x,
            dynamic_net_return=float(dyn2["net_return"]),
            static_net_return=float(sta2["net_return"]),
        ),
        verdict=verdict,
    )


def demo(*, cost_bps=10):
    from prism_trader.data.demo_source import demo_daily_bars

    universe = ["XLF.US", "XLK.US", "XLV.US", "XLE.US", "XLI.US"]
    benchmark = "SPY.US"
    bars = {s: demo_daily_bars(s, date(2020, 1, 1), date(2025, 12, 31)).set_index("trade_date")
            for s in [*universe, benchmark]}
    return dict(source="合成行情示例，不代表真实表现",
                **momentum_replay(bars, universe, benchmark, cost_bps=cost_bps))


def momentum_replay(bars, universe, benchmark, *, cost_bps=10, first_signal=None):
    """Replay both fixed momentum sleeves on aligned date-indexed frames."""
    opens, closes = [pd.DataFrame({s: f[col] for s, f in bars.items()}) for col in ("open", "close")]
    snapshots = {}
    for i in range(126, len(closes)):
        day = closes.index[i]
        if first_signal is not None and day < first_signal:
            continue
        if day.month == closes.index[i-1].month:
            continue
        group = {}
        for days in (63, 126):
            scores = closes.iloc[i][universe] / closes.iloc[i-days][universe]
            top = scores.nlargest(3).index
            group[str(days)] = {s: .32 if s in top else 0. for s in universe}
        snapshots[day] = group
    if first_signal is not None and (not snapshots or min(snapshots) != first_signal):
        raise ValueError("首个评估日必须是有完整预热历史的月初交易日")
    return replay(opens, closes, snapshots, benchmark, universe, cost_bps=cost_bps,
                  loss_limit=.03, lifecycle=True, diagnostics=True)


if __name__ == "__main__":
    print(json.dumps(demo(), ensure_ascii=False, allow_nan=False))
