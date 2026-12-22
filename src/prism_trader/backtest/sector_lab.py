"""Offline US sector rotation experiment. No broker, data download or ledger writes."""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd

SECTORS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")
SYMBOLS = tuple(f"{s}.US" for s in (*SECTORS, "SPY"))
CAPITAL = 100_000
LOOKBACKS = (126, 105, 147)


def _prices(bars):
    """Require identical ordered sessions. Never fill gaps or silently drop a symbol."""
    if not set(SYMBOLS).issubset(bars):
        raise ValueError("缺少行业 ETF 或 SPY")
    frames = [bars[s] for s in SYMBOLS]
    dates = pd.DatetimeIndex(frames[0]["trade_date"])
    if (dates.hasnans or dates.tz is not None or not dates.equals(dates.normalize())
            or not dates.is_unique or not dates.is_monotonic_increasing
            or any(not dates.equals(pd.DatetimeIndex(f["trade_date"])) for f in frames)):
        raise ValueError("需要按交易日对齐、严格递增且无重复的美股日线")
    prices = np.stack([f[["open", "close"]].to_numpy(dtype=float) for f in frames], axis=1)
    if not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError("开收盘价格必须为有限正数")
    return dates, prices[:, :, 0], prices[:, :, 1]


def _targets(closes, i, window):
    # Exclude SPY from the investable sector universe. Stable ties follow SECTORS.
    scores = closes[i - 5, :-1] / closes[i - window, :-1] - 1
    best = np.argsort(-scores, kind="stable")[:3]
    weights = np.zeros(len(SYMBOLS))
    weights[best] = 0.33
    return weights


def _simulate(dates, opens, closes, signals, end, window, bps, *, targets=_targets):
    shares = np.zeros(len(SYMBOLS))
    cash = CAPITAL
    equity = [cash]
    orders = []
    turnover = cost = 0.
    for j in range(signals[0] + 1, end):
        i = j - 1
        if i in signals and (window != "SPY" or i == signals[0]):
            if window == "SPY":
                weights = np.zeros(len(SYMBOLS))
                weights[-1] = .99
            elif window == "equal":
                weights = np.full(len(SYMBOLS), .99 / len(SECTORS))
                weights[-1] = 0
            else:
                weights = targets(closes, i, window)
            value = cash + shares @ opens[j]
            target = weights * value
            trade = target - shares * opens[j]
            gross = np.abs(trade).sum()
            turnover += gross / value
            charge = gross * bps / 10000
            cost += charge
            cash = value - target.sum() - charge
            if cash < 0:
                raise ArithmeticError("资金不足")
            shares = target / opens[j]
            orders.append(dict(signal=str(dates[i].date()), execution=str(dates[j].date()),
                               targets={SYMBOLS[k]: float(weights[k]) for k in np.flatnonzero(weights)},
                               cash=float(cash), cost=float(charge)))
        equity.append(cash + shares @ closes[j])
    return np.asarray(equity), dict(turnover=float(turnover), costs_usd=float(cost), orders=orders)


def _metrics(values, reference):
    returns = values[1:] / values[:-1] - 1
    market = reference[1:] / reference[:-1] - 1
    peaks = np.maximum.accumulate(values)
    dd = values / peaks - 1
    low = int(dd.argmin())
    peak = int(np.flatnonzero(values[:low + 1] == peaks[low])[-1])
    recovered = np.flatnonzero(values[low:] >= peaks[low])
    def capture(mask):
        return float(returns[mask].sum() / market[mask].sum()) if mask.any() else None
    return dict(net_return=float(values[-1] / CAPITAL - 1), max_drawdown=float(dd[low]),
                recovery_sessions=low + int(recovered[0]) - peak if recovered.size else None,
                up_capture=capture(market > 0), down_capture=capture(market < 0))


def compare(bars):
    """Input: symbol -> daily DataFrame, same adjusted price basis and USD."""
    dates, opens, closes = _prices(bars)
    changes = np.flatnonzero(dates[1:].month != dates[:-1].month) + 1
    signals = [int(i) for i in changes if i >= max(LOOKBACKS) and i + 1 < len(dates)]
    if not signals or len(dates) - signals[0] - 1 < 252:
        return {"status": "证据不足", "runs": []}
    return _compare_models(dates, opens, closes, signals, LOOKBACKS, _targets, "126")


def _compare_models(dates, opens, closes, signals, models, targets, primary, *, blocks=False):
    runs = []
    for bps in (10, 20):
        series = {}
        for name in ("SPY", "equal", *models):
            curve, info = _simulate(dates, opens, closes, signals, len(dates), name, bps, targets=targets)
            series[name] = curve
            metrics = _metrics(curve, series["SPY"])
            runs.append(dict(model=str(name), cost_bps=bps, **metrics, **info,
                             excess_spy=float((curve[-1] - series["SPY"][-1]) / CAPITAL)))
        for row, v in zip(runs[-len(series):], series.values(), strict=True):
            row["excess_equal"] = row["net_return"] - float(series["equal"][-1] / CAPITAL - 1)
            if blocks:
                # Carry positions and costs across boundaries. Never reset to cash.
                row["forward_63"] = [
                    dict(base_close=str(dates[signals[0]+k].date()),
                         end=str(dates[signals[0]+k+63].date()),
                         net_return=float(v[k+63]/v[k]-1))
                    for k in range(252, len(v)-63, 63)]
            row["rolling_252"] = [dict(end=str(dates[signals[0]+k].date()),
                                       net_return=float(v[k]/v[k-252]-1))
                                  for k in range(252, len(v), 21)]
    return dict(status="仅供研究，未通过样本外验证", primary=primary, currency="USD",
                start=str(dates[signals[0]+1].date()), end=str(dates[-1].date()), runs=runs)


if __name__ == "__main__":
    from prism_trader.data.demo_source import demo_daily_bars

    demo = {s: demo_daily_bars(s, date(2020, 1, 1), date(2025, 12, 31)) for s in SYMBOLS}
    print(json.dumps(dict(source="合成演示，无投资参考价值", **compare(demo)),
                     ensure_ascii=False, allow_nan=False))
