"""Multi-factor cross-stock historical analogues and deterministic block-bootstrap scenario simulation."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd

from prism_trader.data.daily import DailySource
from prism_trader.markets import split_symbol
from prism_trader.research.probability import (
    OUTCOMES, block_interval, crps, first_touch, frequencies, interval_margin,
)

H = 20
LOOKBACK = 60
DEFAULT_K = 15
QUANTILES = [0.1, 0.25, 0.5, 0.75, 0.9]
FACTOR_NAMES = ("shape", "volatility", "trend", "drawdown", "relative")
DEFAULT_WEIGHTS = {name: 1.0 for name in FACTOR_NAMES}


@dataclass
class MultiFactorEpisode:
    symbol: str
    index: int
    signal_date: pd.Timestamp
    window_start: pd.Timestamp
    shape: np.ndarray
    log_atr: float
    trend60: float
    drawdown60: float
    rel_return20: float
    entry_date: pd.Timestamp | None = None
    exit_date: pd.Timestamp | None = None
    path: np.ndarray | None = None
    low_path: np.ndarray | None = None
    high_path: np.ndarray | None = None
    event: str | None = None


def normalize_weights(weights: dict[str, float] | None) -> dict[str, float]:
    if weights is None:
        return dict(DEFAULT_WEIGHTS)
    if not isinstance(weights, dict) or not weights:
        raise ValueError("因子权重必须为非空映射")
    unknown = set(weights) - set(FACTOR_NAMES)
    if unknown:
        raise ValueError(f"未知的匹配因子: {sorted(unknown)}")
    result = {}
    for name in FACTOR_NAMES:
        val = weights.get(name, 0.0)
        if type(val) not in (int, float) or not math.isfinite(val) or val < 0:
            raise ValueError(f"因子权重 {name} 必须为非负有限数字")
        result[name] = float(val)
    total = math.fsum(result.values())
    if total <= 0:
        raise ValueError("因子权重之和必须大于 0")
    return result


def extract_episodes(symbol: str, frame: pd.DataFrame, bench_close: pd.Series, take: float, stop: float) -> dict[int, MultiFactorEpisode]:
    """Extract multi-factor episodes without crossing missing or invalid bars."""
    if frame.empty or not frame.index.is_monotonic_increasing or not frame.index.is_unique:
        raise ValueError(f"{symbol} 需要按交易日递增的非空行情")
    dates = frame.index
    bars = frame[["open", "high", "low", "close"]].to_numpy(dtype=float)
    bench = bench_close.reindex(dates).to_numpy(dtype=float)

    valid = np.isfinite(bars).all(axis=1)
    o, h, l, c = bars.T
    valid &= (l > 0) & (l <= np.minimum(o, c)) & (np.maximum(o, c) <= h)
    bench_valid = np.isfinite(bench) & (bench > 0)

    result: dict[int, MultiFactorEpisode] = {}
    for i in range(LOOKBACK, len(bars)):
        if not valid[i - LOOKBACK:i + 1].all():
            continue
        if not (bench_valid[i] and bench_valid[i - H]):
            continue
        closes20 = c[i - H + 1:i + 1]
        sd = float(closes20.std())
        prev = c[i - 14:i]
        tr = np.maximum(h[i - 13:i + 1], prev) - np.minimum(l[i - 13:i + 1], prev)
        atr = float(tr.mean() / c[i])
        closes60 = c[i - LOOKBACK + 1:i + 1]
        ma60 = float(closes60.mean())
        peak60 = float(closes60.max())
        if sd <= 0 or atr <= 0 or ma60 <= 0 or peak60 <= 0:
            continue
        stock_ret20 = float(c[i] / c[i - H] - 1.0)
        bench_ret20 = float(bench[i] / bench[i - H] - 1.0)
        ep = MultiFactorEpisode(
            symbol=symbol,
            index=i,
            signal_date=dates[i],
            window_start=dates[i - LOOKBACK],
            shape=(closes20 - closes20.mean()) / sd,
            log_atr=float(math.log(atr)),
            trend60=float(c[i] / ma60 - 1.0),
            drawdown60=float(c[i] / peak60 - 1.0),
            rel_return20=stock_ret20 - bench_ret20,
        )
        if i + H < len(bars) and valid[i + 1:i + H + 1].all():
            entry_open = o[i + 1]
            ep.entry_date = dates[i + 1]
            ep.exit_date = dates[i + H]
            ep.path = c[i + 1:i + H + 1] / entry_open - 1.0
            ep.low_path = l[i + 1:i + H + 1] / entry_open - 1.0
            ep.high_path = h[i + 1:i + H + 1] / entry_open - 1.0
            ep.event = first_touch(bars[i + 1:i + H + 1], take, stop)
        result[i] = ep
    return result


def select_cross_stock(
    target: MultiFactorEpisode,
    pool_episodes: dict[str, dict[int, MultiFactorEpisode]],
    weights: dict[str, float],
    *,
    k: int = DEFAULT_K,
    lookback_years: int = 10,
) -> tuple[list[MultiFactorEpisode], list[tuple[MultiFactorEpisode, float]]] | None:
    """Select non-overlapping cross-stock analogues strictly ending before target window starts."""
    cutoff_early = target.signal_date - pd.DateOffset(years=lookback_years)
    candidates: list[MultiFactorEpisode] = []
    for eps in pool_episodes.values():
        for ep in eps.values():
            if ep.path is None or ep.exit_date is None:
                continue
            if ep.signal_date < cutoff_early:
                continue
            # Strictly prevent future leakage: candidate outcome must finish before query features start.
            if ep.exit_date >= target.window_start:
                continue
            candidates.append(ep)

    if len(candidates) < k:
        return None

    # Disjoint per-symbol baseline (most recent first)
    by_recency = sorted(candidates, key=lambda e: (e.signal_date, e.symbol), reverse=True)
    baseline: list[MultiFactorEpisode] = []
    used_base: dict[str, list[int]] = {}
    for ep in by_recency:
        if all(abs(ep.index - prev_i) >= H for prev_i in used_base.get(ep.symbol, [])):
            baseline.append(ep)
            used_base.setdefault(ep.symbol, []).append(ep.index)
    if len(baseline) < k:
        return None

    shapes = np.stack([ep.shape for ep in candidates])
    dist = np.zeros(len(candidates), dtype=float)
    if weights["shape"] > 0:
        dist += weights["shape"] * ((shapes - target.shape) ** 2).mean(axis=1)

    scalar_specs = [
        ("volatility", [ep.log_atr for ep in candidates], target.log_atr),
        ("trend", [ep.trend60 for ep in candidates], target.trend60),
        ("drawdown", [ep.drawdown60 for ep in candidates], target.drawdown60),
        ("relative", [ep.rel_return20 for ep in candidates], target.rel_return20),
    ]
    for name, vals, target_val in scalar_specs:
        w = weights[name]
        if w <= 0:
            continue
        arr = np.asarray(vals, dtype=float)
        var = float(arr.var())
        if var > 1e-12:
            dist += w * ((arr - target_val) ** 2) / var

    order = np.argsort(dist, kind="stable")
    nearest: list[tuple[MultiFactorEpisode, float]] = []
    used_near: dict[str, list[int]] = {}
    for pos in order:
        ep = candidates[int(pos)]
        if all(abs(ep.index - prev_i) >= H for prev_i in used_near.get(ep.symbol, [])):
            nearest.append((ep, float(dist[int(pos)])))
            used_near.setdefault(ep.symbol, []).append(ep.index)
            if len(nearest) == k:
                break
    if len(nearest) < k:
        return None
    return baseline, nearest


def simulate_scenarios(
    episodes_list: list[MultiFactorEpisode],
    *,
    take: float = 0.05,
    stop: float = 0.05,
    dd_limit: float = 0.10,
    n_sims: int = 1000,
    block_size: int = 5,
    seed: int = 42,
) -> dict:
    """Deterministic block-bootstrap scenario simulation over selected analogue paths."""
    if not episodes_list:
        raise ValueError("需要至少一个相似片段才能运行情景模拟")
    if n_sims < 100 or n_sims > 20000:
        raise ValueError("n_sims 需在 100 至 20000 之间")
    if block_size < 1 or block_size > H:
        raise ValueError("block_size 需在 1 至 20 之间")

    # Convert cumulative return paths (1 + r_t) into daily multiplicative step ratios
    paths = np.stack([ep.path for ep in episodes_list])  # (N, H)
    levels = 1.0 + paths
    if (levels <= 0).any():
        raise ValueError("相似片段存在非正净值，无法模拟")
    step_ratios = np.empty_like(levels)
    step_ratios[:, 0] = levels[:, 0]
    step_ratios[:, 1:] = levels[:, 1:] / levels[:, :-1]

    n_src = len(episodes_list)
    n_blocks = math.ceil(H / block_size)
    max_start = H - block_size
    rng = np.random.default_rng(seed)

    sim_paths = np.empty((n_sims, H), dtype=float)
    for sim_i in range(n_sims):
        chunks = []
        for _ in range(n_blocks):
            src_idx = int(rng.integers(0, n_src))
            start_pos = int(rng.integers(0, max_start + 1)) if max_start > 0 else 0
            chunks.append(step_ratios[src_idx, start_pos:start_pos + block_size])
        combined = np.concatenate(chunks)[:H]
        sim_paths[sim_i] = np.cumprod(combined) - 1.0

    terminal = sim_paths[:, -1]
    qs = np.quantile(terminal, QUANTILES)
    peaks = np.maximum.accumulate(np.hstack([np.ones((n_sims, 1)), 1.0 + sim_paths]), axis=1)[:, 1:]
    drawdowns = (1.0 + sim_paths) / peaks - 1.0
    max_dd = drawdowns.min(axis=1)

    hit_take = (sim_paths >= take).any(axis=1)
    hit_stop = (sim_paths <= -stop).any(axis=1)
    breach_dd = max_dd <= -dd_limit

    return dict(
        simulations=n_sims,
        block_size=block_size,
        seed=seed,
        horizon=H,
        terminal_mean=float(terminal.mean()),
        terminal_quantiles={f"p{int(q * 100)}": float(v) for q, v in zip(QUANTILES, qs)},
        prob_positive=float((terminal > 0).mean()),
        prob_touch_take=float(hit_take.mean()),
        prob_touch_stop=float(hit_stop.mean()),
        prob_drawdown_exceed=float(breach_dd.mean()),
        drawdown_limit=dd_limit,
        median_max_drawdown=float(np.median(max_dd)),
    )


def _summarize(episodes_list: list[MultiFactorEpisode], errors: list[float]) -> dict:
    labels = [ep.event for ep in episodes_list]
    indicators = np.asarray([[label == event for event in OUTCOMES] for label in labels], dtype=float)
    interval = block_interval(indicators)
    counts = Counter(labels)
    raw = frequencies(labels, alpha=0)
    posterior = frequencies(labels)
    events = {}
    for j, name in enumerate(OUTCOMES):
        bounds = None
        if interval is not None and 0 < counts[name] < len(labels):
            bounds = [endpoint[j] for endpoint in interval]
        events[name] = dict(
            count=counts[name],
            frequency=float(raw[j]),
            posterior_mean=float(posterior[j]),
            bootstrap95=bounds,
        )
    qs = np.quantile([ep.path for ep in episodes_list], QUANTILES, axis=0)
    margin = interval_margin(errors)
    return dict(
        n=len(episodes_list),
        unique_symbols=len({ep.symbol for ep in episodes_list}),
        events=events,
        fan={f"p{int(q * 100)}": row.tolist() for q, row in zip(QUANTILES, qs)},
        calibrated_day20=None if margin is None else [float(qs[0, -1] - margin), float(qs[-1, -1] + margin)],
    )


def _walk_forward(
    symbol: str,
    pool_episodes: dict[str, dict[int, MultiFactorEpisode]],
    weights: dict[str, float],
    last_idx: int,
    k: int,
) -> tuple[dict, list[list[float]]]:
    target_eps = pool_episodes[symbol]
    errors: list[list[float]] = [[], []]
    scores: list[list[list[float | None]]] = [[], []]
    for query in range(last_idx % H, last_idx - H + 1, H):
        actual = target_eps.get(query)
        if actual is None or actual.path is None:
            continue
        selection = select_cross_stock(actual, pool_episodes, weights, k=k)
        if selection is None:
            continue
        baseline, nearest_pairs = selection
        nearest = [ep for ep, _ in nearest_pairs]
        y = float(actual.path[-1])
        truth = np.array([name == actual.event for name in OUTCOMES], dtype=float)
        for slot, group in enumerate((baseline, nearest)):
            sample = [float(ep.path[-1]) for ep in group]
            p = frequencies([ep.event for ep in group])
            lo, hi = np.quantile(sample, [0.1, 0.9])
            miss = max(lo - y, y - hi, 0.0)
            margin = interval_margin(errors[slot])
            scores[slot].append([
                float(((p - truth) ** 2).sum()),
                crps(sample, y),
                float(miss == 0),
                float(hi - lo),
                None if margin is None else float(miss <= margin),
                None if margin is None else float(hi - lo + 2 * margin),
            ])
            errors[slot].append(miss)

    report: dict = dict(periods=len(scores[0]), calibrated_periods=max(0, len(scores[0]) - 20))
    if scores[0]:
        names = ("brier", "crps_day20", "coverage80", "width80", "calibrated_coverage80", "calibrated_width80")
        for key, rows in zip(("baseline", "analogs"), scores):
            report[key] = {}
            for name, col in zip(names, zip(*rows)):
                vals = [v for v in col if v is not None]
                report[key][name] = float(np.mean(vals)) if vals else None
            paired = [row for row in rows if row[4] is not None]
            for col_idx, name in [(2, "paired_raw_coverage80"), (3, "paired_raw_width80")]:
                report[key][name] = float(np.mean([r[col_idx] for r in paired])) if paired else None
        diff = [b[0] - a[0] for a, b in zip(*scores)]
        report["brier_delta95"] = block_interval(diff)
    return report, errors


def analyze_pool(
    frames: dict[str, pd.DataFrame],
    symbol: str,
    benchmark: str,
    *,
    weights: dict[str, float] | None = None,
    take: float = 0.05,
    stop: float = 0.05,
    k: int = DEFAULT_K,
    n_sims: int = 1000,
    dd_limit: float = 0.10,
    seed: int = 42,
) -> dict:
    if not (0 < take < 1 and 0 < stop < 1):
        raise ValueError("阈值必须在 0 和 1 之间")
    if type(k) is not int or k < 5:
        raise ValueError("k 必须为不少于 5 的整数")
    norm_weights = normalize_weights(weights)
    if symbol not in frames or benchmark not in frames:
        raise ValueError(f"缺少目标标的 {symbol} 或基准 {benchmark} 的行情数据")

    bench_close = frames[benchmark]["close"]
    pool_episodes = {
        sym: extract_episodes(sym, df, bench_close, take, stop)
        for sym, df in frames.items()
    }
    target_frame = frames[symbol]
    last_idx = len(target_frame) - 1
    result = dict(
        schema="prism.analog_pool.v1",
        symbol=symbol,
        calendar_proxy=benchmark,
        pool_size=len(frames),
        session=str(target_frame.index[last_idx].date()),
        horizon=H,
        take=take,
        stop=stop,
        k=k,
        weights=norm_weights,
        unit="decimal",
    )
    target_ep = pool_episodes[symbol].get(last_idx)
    if target_ep is None:
        return dict(result, status="unavailable", reason="invalid_query_window")

    selection = select_cross_stock(target_ep, pool_episodes, norm_weights, k=k)
    if selection is None:
        return dict(result, status="unavailable", reason="insufficient_disjoint_history")

    baseline, nearest_pairs = selection
    nearest = [ep for ep, _ in nearest_pairs]
    validation, errors = _walk_forward(symbol, pool_episodes, norm_weights, last_idx, k)
    cases = [
        dict(
            symbol=ep.symbol,
            signal=str(ep.signal_date.date()),
            entry=str(ep.entry_date.date()),
            exit=str(ep.exit_date.date()),
            distance=dist,
            event=ep.event,
            returns=ep.path.tolist(),
        )
        for ep, dist in nearest_pairs
    ]
    simulation = simulate_scenarios(
        nearest, take=take, stop=stop, dd_limit=dd_limit, n_sims=n_sims, seed=seed
    )
    return dict(
        result,
        status="ok",
        validation=validation,
        baseline=_summarize(baseline, errors[0]),
        analogs=_summarize(nearest, errors[1]),
        simulation=simulation,
        cases=cases,
    )


def run(
    db,
    symbol: str,
    pool_symbols: list[str],
    end=None,
    *,
    weights: dict[str, float] | None = None,
    take: float = 0.05,
    stop: float = 0.05,
    k: int = DEFAULT_K,
    n_sims: int = 1000,
    dd_limit: float = 0.10,
    seed: int = 42,
    daily: DailySource = DailySource(),
) -> dict:
    symbol = symbol.strip().upper()
    _, market = split_symbol(symbol)
    benchmark = {"US": "SPY.US", "HK": "2800.HK"}[market.code]
    same_market = [s.strip().upper() for s in pool_symbols if split_symbol(s.strip().upper())[1].code == market.code]
    symbols = sorted(set(same_market) | {symbol, benchmark})
    now = pd.Timestamp.now(tz="UTC")
    raw_frames, flags, info = daily.load(db, symbols, as_of=now, end=end)
    for frame in raw_frames.values():
        frame.index = frame.index.tz_convert(market.tz).tz_localize(None).normalize()
    calendar = raw_frames[benchmark].index
    if calendar.empty or raw_frames[symbol].empty:
        raise ValueError(f"需要 {symbol} 和 {benchmark} 的指定来源的复权日线")

    cleaned: dict[str, pd.DataFrame] = {}
    for sym, frame in raw_frames.items():
        if frame.empty:
            continue
        dates = calendar.union(frame.index)
        prices = frame.reindex(dates)
        prices.loc[~dates.isin(calendar), :] = np.nan
        marked = pd.to_datetime(flags.loc[flags.symbol == sym, "trade_date"])
        prices.loc[prices.index.isin(marked), :] = np.nan
        cleaned[sym] = prices

    out = analyze_pool(
        cleaned,
        symbol,
        benchmark,
        weights=weights,
        take=take,
        stop=stop,
        k=k,
        n_sims=n_sims,
        dd_limit=dd_limit,
        seed=seed,
    )
    return dict(out, data_mode="latest_revisions", daily=info)
