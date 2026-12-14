"""Single-stock historical analogues and a matched walk-forward comparison."""

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd

from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol
from prism_trader.research.probability import (
    OUTCOMES, block_interval, crps, disjoint, first_touch, frequencies, interval_margin,
)

H = 20
K = 15
QUANTILES = [.1, .25, .5, .75, .9]


@dataclass
class Episode:
    shape: np.ndarray
    log_atr: float
    path: np.ndarray | None = None
    event: str | None = None


def episodes(bars, take, stop):
    """Keep marked/missing rows in the calendar. Never join across a gap."""
    valid = np.isfinite(bars).all(axis=1)
    o, h, l, c = bars.T
    valid &= (l > 0) & (l <= np.minimum(o, c)) & (np.maximum(o, c) <= h)
    result = {}
    for i in range(H, len(bars)):
        if not valid[i-H:i+1].all():
            continue
        closes = c[i-H+1:i+1]
        sd = closes.std()
        prev = c[i-14:i]
        tr = np.maximum(h[i-13:i+1], prev) - np.minimum(l[i-13:i+1], prev)
        atr = tr.mean() / c[i]
        if sd <= 0 or atr <= 0:
            continue
        episode = Episode((closes - closes.mean()) / sd, float(np.log(atr)))
        if i + H < len(bars) and valid[i+1:i+H+1].all():
            episode.path = c[i+1:i+H+1] / o[i+1] - 1
            episode.event = first_touch(bars[i+1:i+H+1], take, stop)
        result[i] = episode
    return result


def select(history, dates, query):
    """Do not consult query outcomes. Historical outcomes end before query inputs start."""
    if query not in history:
        return None
    first = dates.searchsorted(dates[query] - pd.DateOffset(years=10))
    candidates = sorted(i for i, e in history.items()
                        if first + H <= i and i + H < query - H and e.path is not None)
    baseline = disjoint(reversed(candidates), H)
    if len(baseline) < K:
        return None
    shape = np.stack([history[i].shape for i in candidates])
    vol = np.array([history[i].log_atr for i in candidates])
    target = history[query]
    distance = ((shape - target.shape)**2).mean(axis=1)
    if vol.var() > 1e-12:
        distance += (vol - target.log_atr)**2 / vol.var()
    ordered = [candidates[i] for i in np.argsort(distance, kind="stable")]
    nearest = disjoint(ordered, H, K)
    if len(nearest) < K:
        return None
    return baseline, nearest, dict(zip(candidates, distance.tolist()))


def summarize(history, ids, errors):
    labels = [history[i].event for i in ids]
    indicators = np.asarray([[label == event for event in OUTCOMES] for label in labels], dtype=float)
    interval = block_interval(indicators)
    counts = Counter(labels)
    raw = frequencies(labels, alpha=0)
    posterior = frequencies(labels)
    events = {}
    for j, name in enumerate(OUTCOMES):
        # All-zero/all-one bootstrap samples cannot estimate uncertainty.
        bounds = None
        if interval is not None and 0 < counts[name] < len(labels):
            bounds = [endpoint[j] for endpoint in interval]
        events[name] = dict(count=counts[name], frequency=float(raw[j]),
                            posterior_mean=float(posterior[j]), bootstrap95=bounds)
    qs = np.quantile([history[i].path for i in ids], QUANTILES, axis=0)
    margin = interval_margin(errors)
    return dict(n=len(ids), events=events, fan={f"p{int(q*100)}": row.tolist() for q, row in zip(QUANTILES, qs)},
                calibrated_day20=None if margin is None else [float(qs[0,-1]-margin), float(qs[-1,-1]+margin)])


def walk_forward(history, dates, last):
    """Matched 20-session steps. Only earlier settled errors enter each calibration."""
    errors = [[], []]
    scores = [[], []]
    for query in range(last % H, last-H+1, H):
        actual = history.get(query)
        if actual is None or actual.path is None:
            continue
        selection = select(history, dates, query)
        if selection is None:
            continue
        y = actual.path[-1]
        truth = np.array([name == actual.event for name in OUTCOMES], dtype=float)
        for k, ids in enumerate(selection[:2]):
            sample = [history[i].path[-1] for i in ids]
            p = frequencies([history[i].event for i in ids])
            lo, hi = np.quantile(sample, [.1, .9])
            miss = max(lo-y, y-hi, 0.)
            margin = interval_margin(errors[k])
            scores[k].append([float(((p-truth)**2).sum()), crps(sample, y), float(miss == 0),
                              float(hi-lo), None if margin is None else float(miss <= margin),
                              None if margin is None else float(hi-lo+2*margin)])
            errors[k].append(miss)
    report = dict(periods=len(scores[0]), calibrated_periods=max(0, len(scores[0])-20))
    if scores[0]:
        for key, rows in zip(('baseline', 'analogs'), scores):
            names = ('brier', 'crps_day20', 'coverage80', 'width80', 'calibrated_coverage80', 'calibrated_width80')
            report[key] = {}
            for name, column in zip(names, zip(*rows)):
                values = [v for v in column if v is not None]
                report[key][name] = float(np.mean(values)) if values else None
            # Compare calibration to raw bands over exactly the same settled dates.
            paired = [row for row in rows if row[4] is not None]
            for column, name in [(2, 'paired_raw_coverage80'), (3, 'paired_raw_width80')]:
                report[key][name] = float(np.mean([r[column] for r in paired])) if paired else None
        diff = [b[0]-a[0] for a, b in zip(*scores)]
        report['brier_delta95'] = block_interval(diff)
    return report, errors


def analyze(frame, *, take=.05, stop=.05):
    if not (0 < take < 1 and 0 < stop < 1):
        raise ValueError("阈值必须在 0 和 1 之间")
    if frame.empty or not frame.index.is_monotonic_increasing or not frame.index.is_unique:
        raise ValueError("需要按交易日递增的非空行情")
    dates = frame.index
    last = len(dates)-1
    history = episodes(frame[['open','high','low','close']].to_numpy(float), take, stop)
    selection = select(history, dates, last)
    result = dict(session=str(dates[last].date()), horizon=H, take=take, stop=stop, unit="decimal")
    if selection is None:
        reason = "invalid_query_window" if last not in history else "insufficient_disjoint_history"
        return dict(result, status="unavailable", reason=reason)
    baseline, nearest, distance = selection
    validation, errors = walk_forward(history, dates, last)
    cases = [dict(signal=str(dates[i].date()), entry=str(dates[i+1].date()), exit=str(dates[i+H].date()),
                  distance=distance[i], event=history[i].event, returns=history[i].path.tolist())
             for i in sorted(nearest, key=distance.get)]
    return dict(result, status="ok", validation=validation,
                baseline=summarize(history, baseline, errors[0]),
                analogs=summarize(history, nearest, errors[1]), cases=cases)


def run(db, symbol, end=None, take=.05, stop=.05):
    symbol = symbol.strip().upper()
    _, market = split_symbol(symbol)
    benchmark = {"US": "SPY.US", "HK": "2800.HK"}[market.code]
    symbols = sorted({benchmark, symbol})
    now = pd.Timestamp.now(tz="UTC")
    with BarStore(db, read_only=True) as store:
        frames = store.load(symbols, adjust="ratio", source="derived", end=end, as_of=now)
        flags = store.flags([symbol], end=end)
    for frame in frames.values():
        frame.index = frame.index.tz_convert(market.tz).tz_localize(None).normalize()
    calendar = frames[benchmark].index
    if calendar.empty or frames[symbol].empty:
        raise ValueError(f"需要 {symbol} 和 {benchmark} 的等比复权日线")
    # Neither proxy nor stock can silently compress a missing trading session.
    dates = calendar.union(frames[symbol].index)
    prices = frames[symbol].reindex(dates)
    prices.loc[~dates.isin(calendar), :] = np.nan
    prices.loc[prices.index.isin(pd.to_datetime(flags.trade_date)), :] = np.nan
    return dict(schema="prism.analog.v1", symbol=symbol, calendar_proxy=benchmark,
                data_mode="latest_revisions", **analyze(prices, take=take, stop=stop))
