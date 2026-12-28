"""Read-only risk attribution for fixed long-only weights in a single market."""

import math

import numpy as np
import pandas as pd

from prism_trader.data.daily import DailySource
from prism_trader.markets import split_symbol


def portfolio_weights(mapping):
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("需要股票代码到权重的映射")
    markets = set()
    for symbol, value in mapping.items():
        if not isinstance(symbol, str) or symbol != symbol.strip().upper():
            raise ValueError("使用大写完整股票代码")
        markets.add(split_symbol(symbol)[1].code)
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 1:
            raise ValueError("权重必须大于 0 且不超过 1")
    if len(markets) != 1 or math.fsum(mapping.values()) > 1 + 1e-12:
        raise ValueError("仅支持单一市场、无杠杆组合，剩余权重留作现金")
    return markets.pop(), np.array(list(mapping.values()), dtype=float)


def covariances(returns):
    """Maximum likelihood covariance and Ledoit-Wolf shrinkage to mean variance times I."""
    x = np.asarray(returns, dtype=float)
    if x.ndim != 2 or len(x) < 2 or not x.shape[1] or not np.isfinite(x).all():
        raise ValueError("需要至少两行完整收益")
    x = x - x.mean(axis=0)
    sample = x.T @ x / len(x)
    target = np.eye(x.shape[1]) * np.trace(sample) / x.shape[1]
    delta = np.square(sample - target).sum()
    beta = (np.square(np.square(x).sum(axis=1)).mean() - np.square(sample).sum()) / len(x)
    shrink = float(np.clip(beta / delta, 0, 1)) if delta else 0.
    return sample, sample + shrink * (target - sample), shrink


def attribution(cov, weights, symbols):
    marginal = cov @ weights
    variance = float(weights @ marginal)
    if variance <= 0:
        return dict(annual_volatility=0., contribution=None)
    shares = weights * marginal / variance
    return dict(annual_volatility=math.sqrt(252 * variance),
                contribution=dict(zip(symbols, shares.tolist())))


def historical_tail(returns):
    """95% empirical loss quantile and mean of the worst 5%, including fractional mass."""
    loss = np.sort(-np.asarray(returns, dtype=float))[::-1]
    if loss.ndim != 1 or not len(loss) or not np.isfinite(loss).all():
        raise ValueError("损失分布无效")
    n = len(loss)
    count = n / 20
    whole = int(count)
    tail = loss[:whole].sum() + (count - whole) * loss[whole]
    return dict(n=n, var95=float(loss[whole]), cvar95=float(tail/count), worst=float(loss[0]))


def stress(mapping, shocks):
    if not isinstance(shocks, dict) or set(shocks) != set(mapping):
        raise ValueError("压力情景必须逐一声明所有资产的冲击，未冲击请填 0")
    if any(type(x) not in (int, float) or not math.isfinite(x) or x < -1 for x in shocks.values()):
        raise ValueError("情景收益必须为有限数字且不能低于 -100%")
    parts = {s: w * shocks[s] for s, w in mapping.items()}
    return dict(portfolio_return=math.fsum(parts.values()), impacts=parts)


def validation(returns, weights, window):
    """Non-overlapping forward 20-day realized volatility, fixed weights every day."""
    errors = []
    for day in range(len(returns)-20, window-1, -20):
        train = returns.iloc[day-window:day].dropna()
        future = returns.iloc[day:day+20]
        if len(train) < math.ceil(.8 * window) or future.isna().any().any():
            continue
        realized = np.std(future.to_numpy() @ weights) * math.sqrt(252)
        sample, shrunk, _ = covariances(train)
        errors.append([abs(math.sqrt(252 * max(0., weights @ cov @ weights)) - realized)
                       for cov in (sample, shrunk)])
    if not errors:
        return {"periods": 0}
    raw, lw = np.mean(errors, axis=0).tolist()
    return dict(periods=len(errors), sample_mae=raw, shrinkage_mae=lw)


def analyze(prices, mapping, window=252, shocks=None):
    market, weights = portfolio_weights(mapping)
    symbols = list(mapping)
    if type(window) is not int or not 60 <= window <= 1260:
        raise ValueError("估计窗口需为 60 至 1260 个交易日")
    if prices.empty or not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("行情日期必须非空且严格递增")
    selected = prices[symbols]
    valid = selected.where(np.isfinite(selected) & (selected > 0))
    # Each gap invalidates both returns around it. Never forward-fill missing days.
    daily = valid.pct_change(fill_method=None).iloc[1:]
    recent = daily.tail(window).dropna()
    result = dict(schema="prism.portfolio.v1", market=market, session=str(prices.index[-1].date()),
                  weights=mapping, cash=max(0., 1-math.fsum(mapping.values())), unit="decimal",
                  window=window, usable=len(recent))
    if shocks is not None:
        result["scenario"] = stress(mapping, shocks)
    if len(daily) < window or len(recent) < math.ceil(.8 * window) or daily.iloc[-1].isna().any():
        return dict(result, status="unavailable", reason="insufficient_or_stale_prices")
    raw, lw, shrink = covariances(recent)
    corr = recent.corr()
    pairs = [dict(left=s, right=t, correlation=float(corr.loc[s, t]))
             for i, s in enumerate(symbols) for t in symbols[i+1:] if np.isfinite(corr.loc[s, t])]
    returns = recent.to_numpy() @ weights
    worst = int(np.argmin(returns))
    return dict(result, status="ok", sample=attribution(raw, weights, symbols),
                shrinkage=attribution(lw, weights, symbols), shrinkage_intensity=shrink,
                correlation_pairs=sorted(pairs, key=lambda x: -x["correlation"]),
                daily_loss=historical_tail(returns),
                worst_session=str(recent.index[worst].date()),
                worst_scenario=stress(mapping, recent.iloc[worst].to_dict()),
                validation=validation(daily, weights, window))


def _load_market_prices(db, symbols, market, end=None, *, daily=DailySource()):
    benchmark = {"US": "SPY.US", "HK": "2800.HK"}[market]
    requested = sorted(set(symbols) | {benchmark})
    frames, flags, info = daily.load(db, requested, as_of=pd.Timestamp.now(tz="UTC"), end=end)
    closes = {}
    for symbol, frame in frames.items():
        if frame.empty:
            raise ValueError(f"{symbol} 缺少指定来源的复权日线")
        frame.index = frame.index.tz_convert(split_symbol(symbol)[1].tz).tz_localize(None).normalize()
        closes[symbol] = frame.close
    prices = pd.DataFrame(closes).sort_index()
    prices.loc[prices[benchmark].isna(), :] = np.nan
    for symbol, group in flags[flags.symbol.isin(symbols)].groupby("symbol"):
        prices.loc[prices.index.isin(pd.to_datetime(group.trade_date)), symbol] = np.nan
    return prices, benchmark, info


def run(db, mapping, end=None, window=252, shocks=None, *, daily=DailySource()):
    market, _ = portfolio_weights(mapping)
    prices, benchmark, info = _load_market_prices(db, set(mapping), market, end, daily=daily)
    result = analyze(prices, mapping, window, shocks)
    return dict(result, calendar_proxy=benchmark, data_mode="latest_revisions", daily=info)


def _evaluate_stress_slice(daily_slice, full_portfolio_returns, end_pos, mapping, symbols):
    arr = daily_slice[symbols].to_numpy(dtype=float)
    weights = np.array([mapping[s] for s in symbols], dtype=float)
    port_daily = arr @ weights
    equity = np.cumprod(1.0 + port_daily)
    cumulative = float(equity[-1] - 1.0)
    peaks = np.maximum.accumulate(np.concatenate(([1.0], equity)))[1:]
    drawdowns = equity / peaks - 1.0
    max_dd = float(min(0.0, drawdowns.min()))
    asset_cum = np.prod(1.0 + arr, axis=0) - 1.0
    contributions = {s: float(mapping[s] * c) for s, c in zip(symbols, asset_cum.tolist())}
    bh_return = float(math.fsum(contributions.values()))
    recovery = None
    if cumulative < 0 and end_pos + 1 < len(full_portfolio_returns):
        level = 1.0 + cumulative
        for step, val in enumerate(full_portfolio_returns[end_pos + 1:], 1):
            if not math.isfinite(val):
                break
            level *= 1.0 + float(val)
            if level >= 1.0 - 1e-12:
                recovery = step
                break
    elif cumulative >= 0:
        recovery = 0
    return dict(
        status="ok",
        start=str(daily_slice.index[0].date()),
        end=str(daily_slice.index[-1].date()),
        sessions=len(daily_slice),
        cumulative_return=cumulative,
        buy_and_hold_return=bh_return,
        max_drawdown=max_dd,
        asset_contributions=contributions,
        recovery_sessions=recovery,
    )


def historical_stress(prices, mapping, windows=(5, 20, 60), episodes=None):
    """Historical worst rolling drawdown windows and optional named date episodes."""
    market, weights = portfolio_weights(mapping)
    symbols = list(mapping)
    if not windows or any(type(w) is not int or w < 1 for w in windows):
        raise ValueError("压力测试窗口必须为正整数列表")
    if prices.empty or not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("行情日期必须非空且严格递增")
    selected = prices[symbols]
    valid = selected.where(np.isfinite(selected) & (selected > 0))
    daily = valid.pct_change(fill_method=None).iloc[1:]
    valid_row = daily.notna().all(axis=1).to_numpy()
    port_ret = np.where(valid_row, (daily.fillna(0.0).to_numpy(dtype=float) @ weights), np.nan)

    rolling = {}
    any_ok = False
    for w in windows:
        best = None
        for end_idx in range(w - 1, len(daily)):
            start_idx = end_idx - w + 1
            if not valid_row[start_idx:end_idx + 1].all():
                continue
            cum = float(np.prod(1.0 + port_ret[start_idx:end_idx + 1]) - 1.0)
            if best is None or cum < best[0]:
                best = (cum, start_idx, end_idx)
        if best is None:
            rolling[str(w)] = dict(status="unavailable", reason="insufficient_contiguous_history")
        else:
            _, s_idx, e_idx = best
            rolling[str(w)] = _evaluate_stress_slice(
                daily.iloc[s_idx:e_idx + 1], port_ret, e_idx, mapping, symbols
            )
            any_ok = True

    episode_results = []
    if episodes is not None:
        if not isinstance(episodes, list):
            raise ValueError("episodes 必须为情景列表")
        for item in episodes:
            if not isinstance(item, dict) or not item.get("name") or not item.get("start") or not item.get("end"):
                raise ValueError("每个历史情景需要 name、start 和 end 字段")
            start_ts = pd.Timestamp(item["start"])
            end_ts = pd.Timestamp(item["end"])
            if start_ts > end_ts:
                raise ValueError(f"情景 {item['name']} 起始日期晚于结束日期")
            mask = (daily.index >= start_ts) & (daily.index <= end_ts)
            positions = np.flatnonzero(mask)
            if not len(positions) or not valid_row[positions].all():
                episode_results.append(dict(
                    name=str(item["name"]),
                    requested_start=str(start_ts.date()),
                    requested_end=str(end_ts.date()),
                    status="unavailable",
                    reason="missing_or_incomplete_window",
                ))
            else:
                sliced = daily.iloc[positions[0]:positions[-1] + 1]
                ev = _evaluate_stress_slice(sliced, port_ret, int(positions[-1]), mapping, symbols)
                episode_results.append(dict(
                    name=str(item["name"]),
                    requested_start=str(start_ts.date()),
                    requested_end=str(end_ts.date()),
                    **ev,
                ))
                any_ok = True

    return dict(
        schema="prism.portfolio.stress.v1",
        status="ok" if any_ok else "unavailable",
        market=market,
        session=str(prices.index[-1].date()),
        weights=mapping,
        cash=max(0.0, 1.0 - math.fsum(mapping.values())),
        unit="decimal",
        rolling_worst=rolling,
        episodes=episode_results,
    )


def compare_portfolios(prices, portfolios, window=252, shocks=None):
    """Compare multiple single-market portfolios on identical valid return dates."""
    if not isinstance(portfolios, dict) or len(portfolios) < 2:
        raise ValueError("至少需要两个命名组合进行对比")
    if type(window) is not int or not 60 <= window <= 1260:
        raise ValueError("估计窗口需为 60 至 1260 个交易日")
    if prices.empty or not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("行情日期必须非空且严格递增")

    parsed = {}
    markets = set()
    all_symbols = []
    for name, mapping in portfolios.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("组合名称必须为非空字符串")
        market, w = portfolio_weights(mapping)
        markets.add(market)
        parsed[name] = (mapping, w)
        for sym in mapping:
            if sym not in all_symbols:
                all_symbols.append(sym)
    if len(markets) != 1:
        raise ValueError("多组合对比仅支持同一市场内的组合")
    market = markets.pop()

    if shocks is not None:
        if not isinstance(shocks, dict) or not set(all_symbols).issubset(set(shocks)):
            raise ValueError("压力情景必须覆盖所有组合涉及的全部标的")
        if any(type(x) not in (int, float) or not math.isfinite(x) or x < -1 for x in shocks.values()):
            raise ValueError("情景收益必须为有限数字且不能低于 -100%")

    selected = prices[all_symbols]
    valid = selected.where(np.isfinite(selected) & (selected > 0))
    daily = valid.pct_change(fill_method=None).iloc[1:]
    recent = daily.tail(window).dropna()
    base = dict(
        schema="prism.portfolio.compare.v1",
        market=market,
        session=str(prices.index[-1].date()),
        window=window,
        usable=len(recent),
        unit="decimal",
    )
    if len(daily) < window or len(recent) < math.ceil(0.8 * window) or daily.iloc[-1].isna().any():
        return dict(base, status="unavailable", reason="insufficient_or_stale_prices")

    names = list(parsed)
    series_map = {}
    summaries = {}
    for name in names:
        mapping, weights = parsed[name]
        symbols = list(mapping)
        sub = recent[symbols]
        raw, lw, shrink = covariances(sub)
        p_ret = sub.to_numpy(dtype=float) @ weights
        series_map[name] = p_ret
        entry = dict(
            weights=mapping,
            cash=max(0.0, 1.0 - math.fsum(mapping.values())),
            sample=attribution(raw, weights, symbols),
            shrinkage=attribution(lw, weights, symbols),
            shrinkage_intensity=shrink,
            daily_loss=historical_tail(p_ret),
        )
        if shocks is not None:
            entry["scenario"] = stress(mapping, {s: shocks[s] for s in symbols})
        summaries[name] = entry

    corr_df = pd.DataFrame(series_map).corr()
    pairs = [
        dict(left=names[i], right=names[j], correlation=float(corr_df.loc[names[i], names[j]]))
        for i in range(len(names))
        for j in range(i + 1, len(names))
        if np.isfinite(corr_df.loc[names[i], names[j]])
    ]
    baseline_name = names[0]
    ref = summaries[baseline_name]
    deltas = {}
    for name in names[1:]:
        cur = summaries[name]
        delta = dict(
            annual_volatility_diff=float(cur["shrinkage"]["annual_volatility"] - ref["shrinkage"]["annual_volatility"]),
            var95_diff=float(cur["daily_loss"]["var95"] - ref["daily_loss"]["var95"]),
            cvar95_diff=float(cur["daily_loss"]["cvar95"] - ref["daily_loss"]["cvar95"]),
            worst_diff=float(cur["daily_loss"]["worst"] - ref["daily_loss"]["worst"]),
        )
        if shocks is not None:
            delta["scenario_return_diff"] = float(
                cur["scenario"]["portfolio_return"] - ref["scenario"]["portfolio_return"]
            )
        deltas[name] = delta

    return dict(
        base,
        status="ok",
        baseline=baseline_name,
        portfolios=summaries,
        portfolio_correlations=sorted(pairs, key=lambda x: -x["correlation"]),
        deltas_vs_baseline=deltas,
    )


def run_stress(db, mapping, end=None, windows=(5, 20, 60), episodes=None, *, daily=DailySource()):
    market, _ = portfolio_weights(mapping)
    prices, benchmark, info = _load_market_prices(db, set(mapping), market, end, daily=daily)
    result = historical_stress(prices, mapping, windows=windows, episodes=episodes)
    return dict(result, calendar_proxy=benchmark, data_mode="latest_revisions", daily=info)


def run_compare(db, portfolios, end=None, window=252, shocks=None, *, daily=DailySource()):
    if not isinstance(portfolios, dict) or len(portfolios) < 2:
        raise ValueError("至少需要两个命名组合进行对比")
    markets = set()
    symbols = set()
    for mapping in portfolios.values():
        market, _ = portfolio_weights(mapping)
        markets.add(market)
        symbols.update(mapping)
    if len(markets) != 1:
        raise ValueError("多组合对比仅支持同一市场内的组合")
    prices, benchmark, info = _load_market_prices(db, symbols, markets.pop(), end, daily=daily)
    result = compare_portfolios(prices, portfolios, window=window, shocks=shocks)
    return dict(result, calendar_proxy=benchmark, data_mode="latest_revisions", daily=info)
