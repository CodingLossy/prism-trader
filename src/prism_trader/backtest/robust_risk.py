"""Offline long-only stress checks for uncertain close prices and multiple horizons."""
from math import fsum, isfinite, sqrt

import numpy as np


def risk_bounds(primary, alternative, first, second):
    """Inputs end at the signal close. Both target sets have already passed risk checks."""
    if (first.keys() != second.keys() or not first or not set(first) <= set(primary.columns)
            or not primary.columns.is_unique or not alternative.columns.is_unique
            or not set(first) <= set(alternative.columns) or not primary.index.equals(alternative.index)
            or not primary.index.is_unique or not primary.index.is_monotonic_increasing):
        raise ValueError("调仓目标或历史价格没有对齐")
    for book in (first, second):
        if (any(type(w) not in (float, int) or not isfinite(w) or w < 0 for w in book.values())
                or fsum(book.values()) > 1+1e-12):
            raise ValueError("只允许非负、未加杠杆的目标")
    names = sorted(first)
    left, right = [f.iloc[-121:][names].to_numpy(dtype=float, na_value=np.nan)
                   for f in (primary, alternative)]
    if len(left) < 121 or not np.isfinite([left, right]).all() or np.minimum(left, right).min() <= 0:
        return dict(status="unknown", reason="双口径评估需要 121 个有效收盘")
    weights = np.array([min(first[s], second[s]) for s in names], dtype=float)

    # All symbols share one date pair, but either quoted value may be adverse.
    low = np.minimum(left, right)[-65:]
    high = np.maximum(left, right)[-65:]
    losses = (1 - low[5:] / high[:-5]) @ weights
    worst = int(losses.argmax())
    loss = max(0., float(losses[worst]))
    scale = min(1., .03 / loss) if loss else 1.
    bounded = weights * scale
    volatility = {}
    for n in (20, 60, 120):
        estimates = []
        for prices in (left, right):
            returns = prices[-n:] / prices[-n-1:-1] - 1
            estimates.append(float((returns @ bounded).std(ddof=1) * sqrt(252)))
        volatility[str(n)] = max(estimates)
    if not np.isfinite(losses).all() or not np.isfinite(list(volatility.values())).all():
        raise ValueError("历史收益计算溢出")
    peak = max(volatility.values())
    vol_scale = min(1., .15 / peak) if peak else 1.

    def targets(values):
        return {s: float(x) for s, x in zip(names, values, strict=True)}

    return dict(status="evaluated", common=targets(weights), bounded=targets(bounded),
                multi=targets(bounded*vol_scale), loss_before=loss, loss_after=loss*scale,
                worst_start=primary.index[worst-65].isoformat() if loss else None,
                worst_end=primary.index[worst-60].isoformat() if loss else None,
                volatility=volatility, vol_scale=vol_scale,
                differing_cells=int(np.count_nonzero(left != right)))
