"""Read-only risk attribution for fixed long-only weights in a single market."""

import math

import numpy as np
import pandas as pd

from prism_trader.data.store import BarStore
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


def run(db, mapping, end=None, window=252, shocks=None):
    market, _ = portfolio_weights(mapping)
    benchmark = {"US": "SPY.US", "HK": "2800.HK"}[market]
    symbols = sorted(set(mapping) | {benchmark})
    with BarStore(db, read_only=True) as store:
        frames = store.load(symbols, adjust="ratio", source="derived", end=end, as_of=pd.Timestamp.now(tz="UTC"))
        flags = store.flags(list(mapping), end=end)
    closes = {}
    for symbol, frame in frames.items():
        if frame.empty:
            raise ValueError(f"{symbol} 缺少等比复权日线")
        frame.index = frame.index.tz_convert(split_symbol(symbol)[1].tz).tz_localize(None).normalize()
        closes[symbol] = frame.close
    prices = pd.DataFrame(closes).sort_index()
    prices.loc[prices[benchmark].isna(), :] = np.nan
    for symbol, group in flags.groupby("symbol"):
        prices.loc[prices.index.isin(pd.to_datetime(group.trade_date)), symbol] = np.nan
    result = analyze(prices, mapping, window, shocks)
    return dict(result, calendar_proxy=benchmark, data_mode="latest_revisions")
