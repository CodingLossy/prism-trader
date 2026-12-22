"""Read-only, single-market portfolio decisions. No broker or ledger access."""
from __future__ import annotations

import math
from datetime import date
from statistics import fmean

from prism_trader.markets import split_symbol


def _valid_symbol(symbol, market):
    ticker, venue = split_symbol(symbol)
    if venue.code != market or symbol != f"{ticker}.{market}":
        raise ValueError("请按单一市场使用标准代码")


def _weights(weights, market):
    for symbol, weight in weights.items():
        _valid_symbol(symbol, market)
        if type(weight) not in (int, float) or not math.isfinite(weight) or not 0 <= weight <= 1:
            raise ValueError("权重必须为有限的非负数且不超过 1")
    if math.fsum(weights.values()) > 1 + 1e-9:
        raise ValueError("不支持杠杆")


def strategy_weights(signals, market, session, expected_symbols):
    """Adapt one complete global_tsmom or low_vol_defense snapshot, not a trade list."""
    weights = {}
    if not signals:
        raise ValueError("策略快照缺失")
    for row in signals:
        symbol = row["symbol"]
        if (symbol in weights or row["market"] != market
                or row["last_date"] != session.isoformat()):
            raise ValueError("信号重复或市场、日期不一致")
        weights[symbol] = row["target_weight"]
    if set(weights) != set(expected_symbols):
        raise ValueError("策略快照未覆盖完整标的池")
    _weights(weights, market)
    return weights


def _breadth(closes, benchmark, universe, session):
    """Require two consecutive confirmed closes for restoring the full budget."""
    if len(set(universe)) < 3 or len(set(universe)) != len(universe) or benchmark in universe:
        raise ValueError("市场广度需要独立基准及至少三个不同标的")
    if (len(closes) < 22 or not closes.index.is_monotonic_increasing
            or not closes.index.is_unique or not closes.columns.is_unique
            or closes.index[-1] != session or not all(type(d) is date for d in closes.index)):
        return None
    columns = [benchmark, *universe]
    if not set(columns).issubset(closes.columns):
        return None
    frame = closes.iloc[-22:][columns]
    if any(not math.isfinite(v) or v <= 0 for v in frame.to_numpy(dtype=float, na_value=math.nan).flat):
        return None
    observations = []
    for offset in (0, 1):
        last = frame.iloc[offset:offset + 21]
        moves = last.iloc[-1] / last.iloc[0] - 1
        observations.append(dict(session=last.index[-1].isoformat(),
                                 benchmark_return=float(moves.iloc[0]),
                                 breadth=float((moves.iloc[1:] > 0).mean())))
    return observations


REENTRY = "基准20日涨幅转正且上涨占比至少40%可参与，连续两个收盘均满足基准上涨、上涨占比至少60%才恢复全部预算。"


def market_budget(observations):
    current = observations[-1]
    if current["benchmark_return"] <= 0 or current["breadth"] < .4:
        budget = 0.
        reason = "基准未上涨或上涨面不足，目标为全现金。"
    elif all(o["benchmark_return"] > 0 and o["breadth"] >= .6 for o in observations):
        budget = 1.
        reason = "连续两次满足参与条件，允许按策略原权重配置。"
    else:
        budget = .5
        reason = "市场参与度有限或恢复仍需确认，策略预算减半。"
    return budget, reason


def decide(*, session, closes, benchmark, universe, strategies, held, mode="normal",
           max_position=.33):
    """Close-of-day advisory weights. Caller supplies complete as-of snapshots."""
    market = split_symbol(benchmark)[1].code
    for symbol in (benchmark, *universe):
        _valid_symbol(symbol, market)
    _weights(held, market)
    if mode not in ("normal", "halt", "close_only") or not 0 < max_position <= 1:
        raise ValueError("风控模式或仓位上限无效")
    result = dict(session=session.isoformat(), market=market, mode=mode)
    if mode == "halt":
        return dict(result, status="paused", message="全面暂停，不生成调仓建议。")
    for weights in strategies.values():
        _weights(weights, market)
    observations = _breadth(closes, benchmark, universe, session)
    required = set(held).union(*strategies.values())
    if (observations is None or not strategies or any(not w for w in strategies.values())
            or not required.issubset(closes.columns)
            or any(not math.isfinite(v) or v <= 0 for v in
                   closes.iloc[-1][sorted(required)].to_numpy(dtype=float, na_value=math.nan))):
        return dict(result, status="unknown", message="行情或策略快照不完整，保留原状态，暂停判断。")
    current = observations[-1]
    budget, reason = market_budget(observations)
    if mode == "close_only":
        reason += "只许减仓，不新增或加仓。"
    decisions = {}
    for symbol in sorted(required):
        votes = {k: v.get(symbol, 0.) for k, v in strategies.items()}
        proposed = fmean(votes.values())
        old = held.get(symbol, 0.)
        desired = min(max_position, proposed * budget)
        if mode == "close_only":
            desired = min(old, desired)
        action = ("exit" if old else "skip") if desired == 0 else (
            "hold" if math.isclose(desired, old, abs_tol=1e-10) else
            "reduce" if desired < old else "increase" if old else "enter")
        decisions[symbol] = dict(current=old, target=desired, votes=votes, action=action)
    exposure = math.fsum(d["target"] for d in decisions.values())
    cash = max(0., 1-exposure)
    message = (f"过去20个交易日，观察池中 {current['breadth']:.0%} 的标的上涨。"
               f"{reason}目标现金占比 {cash:.1%}。")
    return dict(result, status="evaluated", observations=observations, budget=budget,
                cash=cash, positions=decisions, message=message,
                reentry=REENTRY)
