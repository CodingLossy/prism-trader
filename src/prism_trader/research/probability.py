"""Probability estimates for chronological, non-overlapping outcome windows."""

import math

import numpy as np

OUTCOMES = ("tp_first", "sl_first", "timeout", "ambiguous")


def first_touch(bars, take: float, stop: float) -> str:
    """Long position from first open. A gap precedes an intraday high/low."""
    if not (0 < take < 1 and 0 < stop < 1):
        raise ValueError("阈值必须在 0 和 1 之间")
    a = np.asarray(bars, dtype=float)
    if a.ndim != 2 or a.shape[1] != 4 or not len(a) or not np.isfinite(a).all():
        raise ValueError("需要完整 OHLC 路径")
    opened, high, low, close = a.T
    if (low <= 0).any() or (low > np.minimum(opened, close)).any() or (high < np.maximum(opened, close)).any():
        raise ValueError("价格区间无效")
    upper, lower = opened[0] * (1 + take), opened[0] * (1 - stop)
    # Avoid making a touch at exactly the threshold depend on floating point rounding.
    upper, lower = math.nextafter(upper, -math.inf), math.nextafter(lower, math.inf)
    for o, h, l, _ in a:
        if o >= upper:
            return "tp_first"
        if o <= lower:
            return "sl_first"
        if h >= upper and l <= lower:
            return "ambiguous"
        if h >= upper:
            return "tp_first"
        if l <= lower:
            return "sl_first"
    return "timeout"


def disjoint(ends, horizon, limit=None):
    """Greedy selection in preference order. end is the final feature session index."""
    if horizon < 1 or (limit is not None and limit < 1):
        raise ValueError("窗口和条数必须为正")
    blocked = set()
    chosen = []
    for end in ends:
        if end not in blocked:
            chosen.append(end)
            blocked.update(range(end - horizon + 1, end + horizon))
            if len(chosen) == limit:
                break
    return sorted(chosen)


def frequencies(labels, alpha=0.5):
    """Symmetric Dirichlet posterior mean. Include ambiguous cases in the denominator."""
    if not len(labels) or not math.isfinite(alpha) or alpha < 0:
        raise ValueError("样本为空或先验无效")
    counts = np.bincount([OUTCOMES.index(x) for x in labels], minlength=len(OUTCOMES))
    return (counts + alpha) / (len(labels) + alpha * len(OUTCOMES))


def block_interval(values, *, block=3, draws=2000, seed=42):
    """Percentile interval for the mean, resampling circular blocks along the time axis."""
    x = np.asarray(values, dtype=float)
    if x.ndim not in (1, 2) or not np.isfinite(x).all() or block < 1 or draws < 1:
        raise ValueError("重采样参数或输入无效")
    n = len(x)
    if n < 5 * block:
        return None
    starts = np.random.default_rng(seed).integers(n, size=(draws, math.ceil(n / block)))
    indices = (starts[:, :, None] + np.arange(block)) % n
    means = x[indices.reshape(draws, -1)[:, :n]].mean(axis=1)
    return np.quantile(means, [.025, .975], axis=0).tolist()


def interval_margin(errors, coverage=.8, minimum=20):
    """Widen only, based on already settled interval misses, in return units."""
    if not 0 < coverage < 1 or minimum < 1 or not np.isfinite(errors).all():
        raise ValueError("区间校准参数无效")
    k = math.ceil((len(errors) + 1) * coverage)
    if len(errors) < max(minimum, k):
        return None
    return max(0., float(np.partition(errors, k-1)[k-1]))


def crps(sample, actual):
    """Empirical CRPS via order statistics; returns use decimal units."""
    x = np.sort(np.asarray(sample, dtype=float))
    if x.ndim != 1 or not len(x) or not np.isfinite(x).all() or not math.isfinite(actual):
        raise ValueError("经验分布或观察值无效")
    n = len(x)
    weights = (2 * np.arange(n) - n + 1) / (n * n)
    return float(np.mean(np.abs(x - actual)) - weights @ x)
