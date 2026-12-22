"""Describe already simulated returns by conditions known before each trading day."""
import numpy as np


def states(benchmark, start):
    """One label per return, using close t-1 and earlier for the day ending at t."""
    prices = np.asarray(benchmark, dtype=float)
    if (prices.ndim != 1 or start < 63 or start >= len(prices)-1
            or not np.isfinite(prices).all() or (prices <= 0).any()):
        raise ValueError("基准需要完整价格及至少 63 个交易日预热")
    daily = prices[1:] / prices[:-1] - 1
    vol = np.lib.stride_tricks.sliding_window_view(daily, 20).std(axis=1, ddof=1)
    high = vol[start-20:-1] * np.sqrt(252) >= .25
    rising = prices[start:-1] > prices[start-63:-64]
    return np.select([rising & high, rising, high],
                     ["up_high", "up_low", "weak_high"], default="weak_low")


def attribute(labels, path, baseline):
    """Separate each account's P&L by day. Contributions sum to the terminal gap."""
    labels = np.asarray(labels)
    path = np.asarray(path, dtype=float)
    baseline = np.asarray(baseline, dtype=float)
    if (labels.shape != (len(path)-1,) or baseline.shape != path.shape or path.ndim != 1
            or not np.isfinite([path, baseline]).all() or min(path.min(), baseline.min()) <= 0):
        raise ValueError("每日状态与两组净值不匹配")
    diff = np.diff(path)
    reference = np.diff(baseline)
    daily = diff/path[:-1]
    edge = daily-reference/baseline[:-1]
    linked = diff/path[0]-reference/baseline[0]
    result = {}
    for name in ("up_low", "up_high", "weak_low", "weak_high"):
        mask = labels == name
        count = int(mask.sum())
        result[name] = dict(days=count, net_contribution=float(diff[mask].sum()/path[0]),
                            gap_contribution=float(linked[mask].sum()),
                            mean_daily=float(daily[mask].mean()) if count else None,
                            mean_edge=float(edge[mask].mean()) if count else None)
    if sum(row["days"] for row in result.values()) != len(labels):
        raise ValueError("市场状态无效")
    return result
