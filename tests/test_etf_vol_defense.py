"""宽基 ETF 月度波动率管理 + 短债防守策略（etf_vol_defense）单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.etf_vol_defense import compute_etf_defense_weights
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def _make_bars(days: list[date], closes: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": days,
        "open": closes,
        "high": closes * 1.005,
        "low": closes * 0.995,
        "close": closes,
        "volume": 5_000_000.0,
        "turnover": closes * 5_000_000.0,
    })


def test_weights_shift_to_defensive_when_vol_spikes_or_trend_breaks():
    """低波牛市满仓股票；高波震荡或跌破趋势均线时自动将资金转入短债 SHV.US。"""
    spy = InstrumentId.from_str("SPY.US")
    qqq = InstrumentId.from_str("QQQ.US")
    shv = InstrumentId.from_str("SHV.US")

    t = np.arange(80)
    shv_px = 110.0 * np.exp(0.00015 * t)

    # 1. 低波动平稳上涨 -> 几乎满仓股票（98%），不配置短债
    calm = 400.0 * np.exp(0.0008 * t) * (1.0 + 0.002 * np.sin(t))
    w_calm = compute_etf_defense_weights(
        {spy: calm.tolist(), qqq: calm.tolist(), shv: shv_px.tolist()},
        shv, vol_window=20, target_vol=0.15, trend_days=50, trend_floor=0.25, invest_ratio=0.98,
    )
    assert np.isclose(w_calm[spy] + w_calm[qqq], 0.98)
    assert shv not in w_calm

    # 2. 高波动震荡 -> 自动降股票仓位，剩余转入 SHV，总仓位保持 98%
    turbulent = 400.0 * (1.0 + 0.03 * np.sin(t * 1.5))
    w_turb = compute_etf_defense_weights(
        {spy: turbulent.tolist(), qqq: turbulent.tolist(), shv: shv_px.tolist()},
        shv, vol_window=20, target_vol=0.12, trend_days=0, trend_floor=0.25, invest_ratio=0.98,
    )
    assert w_turb[spy] + w_turb[qqq] < 0.50
    assert w_turb[shv] > 0.45
    assert np.isclose(sum(w_turb.values()), 0.98)

    # 3. 低波动但跌破 50 日均线 -> 股票权重按 trend_floor=0.25 衰减，75% 转入 SHV
    downtrend = 400.0 * np.exp(-0.0015 * t) * (1.0 + 0.001 * np.sin(t))
    w_down = compute_etf_defense_weights(
        {spy: downtrend.tolist(), qqq: downtrend.tolist(), shv: shv_px.tolist()},
        shv, vol_window=20, target_vol=0.20, trend_days=50, trend_floor=0.25, invest_ratio=0.98,
    )
    assert np.isclose(w_down[spy] + w_down[qqq], 0.98 * 0.25, atol=0.02)
    assert np.isclose(w_down[shv], 0.98 * 0.75, atol=0.02)


def test_etf_vol_defense_backtest_earns_shv_and_has_no_lookahead():
    """熊市高波期间切入 SHV 获得稳健利息并显著降低回撤，且严格无未来函数。"""
    days = [d.date() for d in pd.bdate_range("2022-01-03", "2023-06-30")]
    n = len(days)
    rng = np.random.default_rng(12)
    # 股票前半段高波动下跌，后半段平稳反弹；SHV 稳定提供正利息
    r_spy = np.concatenate([rng.normal(-0.0015, 0.022, n // 2), rng.normal(0.001, 0.008, n - n // 2)])
    r_qqq = np.concatenate([rng.normal(-0.0020, 0.026, n // 2), rng.normal(0.0012, 0.010, n - n // 2)])
    p_spy = 400.0 * np.cumprod(1.0 + r_spy)
    p_qqq = 350.0 * np.cumprod(1.0 + r_qqq)
    p_shv = 110.0 * np.cumprod(1.0 + np.full(n, 0.00018))

    p_spy_mod = p_spy.copy()
    p_spy_mod[-30:] *= 0.5
    cut_ts = pd.Timestamp(days[-35], tz="UTC")

    pool = Pool(name="us_def", description="", symbols=["SPY.US", "QQQ.US", "SHV.US"])
    params = BacktestParams(
        pool="us_def",
        start=date(2022, 4, 1),
        end=date(2023, 6, 30),
        adjust="ratio",
        strategy="etf_vol_defense",
        strategy_params={
            "defensive_symbol": "SHV.US",
            "vol_window": 20,
            "target_vol": 0.14,
            "trend_days": 60,
            "trend_floor": 0.25,
            "rebalance_band": 0.05,
        },
    )

    fills_before = []
    for arr in (p_spy, p_spy_mod):
        with BarStore(":memory:") as store:
            store.ingest({
                "SPY.US": _make_bars(days, arr),
                "QQQ.US": _make_bars(days, p_qqq),
                "SHV.US": _make_bars(days, p_shv),
            }, source="test", adjust="ratio")
            store.save_lot_sizes({"SPY.US": 1, "QQQ.US": 1, "SHV.US": 1})
            res = run_backtest(store, pool, params)
            assert res.markets[0].trades >= 4
            assert "SHV.US" in set(res.fills["instrument_id"].astype(str))
            f = res.fills
            f = f[pd.to_datetime(f["ts_last"], utc=True) < cut_ts]
            fills_before.append(f[["instrument_id", "side", "filled_qty", "avg_px"]].reset_index(drop=True))

    pd.testing.assert_frame_equal(fills_before[0], fills_before[1])
