"""绩效指标。所有指标都基于每日权益曲线计算，无风险利率按 0 处理。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

TRADING_DAYS = 252


@dataclass
class Metrics:
    total_return: float
    cagr: float  # 年化收益
    sharpe: float  # 年化夏普（无风险利率 0）
    max_drawdown: float  # 负数，例如 -0.25
    volatility: float  # 年化波动率


def compute(curve: pd.Series) -> Metrics:
    curve = curve.dropna()
    if len(curve) < 2 or curve.iloc[0] <= 0:
        return Metrics(0.0, 0.0, 0.0, 0.0, 0.0)
    total = float(curve.iloc[-1] / curve.iloc[0] - 1)
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    cagr = float((1 + total) ** (1 / years) - 1) if years > 0 and total > -1 else -1.0
    rets = curve.pct_change().dropna()
    std = float(rets.std())
    sharpe = float(rets.mean() / std * np.sqrt(TRADING_DAYS)) if std > 0 else 0.0
    mdd = float((curve / curve.cummax() - 1).min())
    return Metrics(total, cagr, sharpe, mdd, std * np.sqrt(TRADING_DAYS))


def buy_and_hold_curve(closes: pd.DataFrame) -> pd.Series:
    """等权买入持有组合：第一天每只股票投入相同金额，之后不再调仓。

    中途才有数据的股票（例如后来才上市），从它的第一天开始按 0 收益处理，
    避免用到它上市前不存在的价格。
    """
    closes = closes.dropna(how="all").ffill()
    normalized = closes / closes.bfill().iloc[0]
    return normalized.fillna(1.0).mean(axis=1)
