"""Read-only US/HK trend, breadth and filtered volatility regimes."""

import math

import numpy as np
import pandas as pd

from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol
from prism_trader.research.probability import block_interval

BENCHMARKS = {"US": "SPY.US", "HK": "2800.HK"}
TRAIN = 504
HORIZON = 20
STAY = .95


def _filter(squares, low, high):
    """Forward P(high | observations through t). Missing emissions only advance the chain."""
    log_ratio = .5 * (math.log(low / high) + squares * (1 / low - 1 / high))
    likelihood = np.exp(np.clip(np.where(np.isnan(squares), 0., log_ratio), -60, 60))
    filtered = np.empty(len(squares))
    p = .5
    for i, ratio in enumerate(likelihood.tolist()):
        prior = (1 - STAY) + (2 * STAY - 1) * p
        p = prior * ratio / ((1 - prior) + prior * ratio)
        filtered[i] = p
    return filtered


def volatility_model(returns):
    """Two zero-mean Gaussian states. Fit variances on prior returns and filter the final day."""
    x = np.asarray(returns, dtype=float)
    if x.ndim != 1 or len(x) < TRAIN + 1:
        return None
    x = x[-TRAIN-1:]
    if np.isinf(x).any() or not np.isfinite(x[-HORIZON:]).all():
        return None
    squares = x[:-1] ** 2
    valid = np.isfinite(squares)
    if valid.sum() < math.ceil(.8 * TRAIN):
        return None
    observed = squares[valid]
    variance = float(observed.mean())
    if variance < 1e-14:
        return None
    low, high = .5 * variance, 1.5 * variance
    for _ in range(25):
        filtered = _filter(squares, low, high)
        # Backward probabilities estimate parameters only inside the training slice.
        smoothed = filtered.copy()
        for i in range(len(filtered) - 2, -1, -1):
            p = filtered[i]
            prior = (1 - STAY) + (2 * STAY - 1) * p
            q = smoothed[i+1]
            smoothed[i] = p * (q * STAY / prior + (1-q) * (1-STAY) / (1-prior))
        w = smoothed[valid]
        if min(w.sum(), (1-w).sum()) < 10:
            return None
        a = float(np.average(observed, weights=1-w))
        b = float(np.average(observed, weights=w))
        if a <= 1e-14 or b <= a * 1.01:
            return None
        change = max(abs(a/low - 1), abs(b/high - 1))
        low, high = a, b
        if change < 1e-5:
            break
    current = float(_filter(x*x, low, high)[-1])
    future = .5 + (current - .5) * (2*STAY-1) ** np.arange(1, HORIZON+1)
    forecast = math.sqrt(252 * (low + future.mean() * (high - low)))
    return dict(high_probability=current, low_vol=math.sqrt(252*low), high_vol=math.sqrt(252*high),
                forecast_vol20=forecast, training_observations=int(valid.sum()))


def _realized(x):
    return math.sqrt(252 * np.mean(np.square(x)))


def compare(returns):
    """Compare matched 20-session forecasts. Later outcomes are never passed to the filter."""
    errors = []
    skipped = 0
    for end in reversed(range(len(returns)-HORIZON, TRAIN, -HORIZON)):
        future = returns[end:end+HORIZON]
        model = volatility_model(returns[end-TRAIN-1:end])
        if model is None or not np.isfinite(future).all():
            skipped += 1
            continue
        actual = _realized(future)
        baseline = _realized(returns[end-HORIZON:end])
        errors.append((abs(baseline-actual), abs(model["forecast_vol20"]-actual)))
    result = dict(periods=len(errors), skipped=skipped)
    if errors:
        baseline, model = np.asarray(errors).T
        result.update(trailing_mae=float(baseline.mean()), hmm_mae=float(model.mean()),
                      hmm_minus_trailing95=block_interval(model-baseline))
    return result


def breadth(frame):
    """Equal weights. Only complete 21-close histories enter either fraction."""
    count = frame.shape[1]
    columns = frame.tail(21).dropna(axis=1)
    usable = columns.shape[1] if len(columns) == 21 else 0
    result = dict(total=count, usable=usable, status="insufficient")
    if usable < max(5, math.ceil(count * .7)):
        return result
    last = columns.iloc[-1]
    return dict(result, status="ok", advancing20=float((last > columns.iloc[0]).mean()),
                above_ma20=float((last > columns.tail(20).mean()).mean()))


def analyze(prices, market, validate=False):
    benchmark = BENCHMARKS[market]
    if prices.empty or not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("需要非空且按日期严格递增的行情")
    prices = prices.where(np.isfinite(prices) & (prices > 0))
    close = prices[benchmark]
    result = dict(market=market, benchmark=benchmark, session=str(prices.index[-1].date()),
                  breadth=breadth(prices.drop(columns=benchmark)))
    ret = np.log(close).diff().iloc[1:].to_numpy()
    if validate:
        result["validation"] = compare(ret)
        result["experimental_hmm"] = volatility_model(ret)
    if len(close) < 21 or close.tail(21).isna().any():
        return dict(result, status="unavailable", reason="benchmark_gap_or_short_history")
    move = float(close.iloc[-1]/close.iloc[-21]-1)
    result.update(return20=move, volatility20=_realized(ret[-20:]), trend=None, drawdown60=None,
                  volatility_percentile=None)
    if len(close) >= 60 and close.tail(60).notna().all():
        ma = close.tail(60).mean()
        last = close.iloc[-1]
        result["trend"] = ("up" if last > ma and move > 0 else
                           "down" if last < ma and move < 0 else "mixed")
        result["drawdown60"] = float(last / close.tail(60).max() - 1)
    # Rank today's RMS against previous valid windows only, using half-ranks for ties.
    past = pd.Series(ret[:-1]**2).rolling(20).mean().tail(252).dropna().to_numpy()
    result["percentile_windows"] = len(past)
    if len(past) >= 126:
        current = np.mean(ret[-20:]**2)
        tied = np.isclose(past, current, rtol=1e-10, atol=1e-16)
        result["volatility_percentile"] = float(((past < current) & ~tied).mean() + .5*tied.mean())
    complete = (result["breadth"]["status"] == "ok" and result["trend"] is not None
                and result["volatility_percentile"] is not None)
    return dict(result, status="ok" if complete else "partial")


def run(db, symbols, markets, end=None, validate=False):
    groups = {}
    for market in markets:
        bench = BENCHMARKS[market]
        members = {s for s in symbols if split_symbol(s)[1].code == market}
        groups[market] = [bench, *sorted(members - {bench, "QQQ.US"})]
    requested = [s for group in groups.values() for s in group]
    now = pd.Timestamp.now(tz="UTC")
    with BarStore(db, read_only=True) as store:
        frames = store.load(requested, adjust="ratio", source="derived", end=end, as_of=now)
        flags = store.flags(requested, end=end)
    for symbol, frame in frames.items():
        frame.index = frame.index.tz_convert(split_symbol(symbol)[1].tz).tz_localize(None).normalize()
    reports = {}
    for market, group in groups.items():
        if frames[group[0]].empty:
            reports[market] = dict(status="unavailable", benchmark=group[0], reason="missing_benchmark")
            continue
        panel = pd.DataFrame({s: frames[s].close for s in group}).sort_index()
        for symbol, rows in flags[flags.symbol.isin(group)].groupby("symbol"):
            panel.loc[panel.index.isin(pd.to_datetime(rows.trade_date)), symbol] = np.nan
        reports[market] = analyze(panel, market, validate)
    return dict(schema="prism.radar.v1", data_mode="latest_revisions", unit="decimal", markets=reports)
