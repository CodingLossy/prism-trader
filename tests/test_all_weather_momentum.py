"""跨资产月度风险平价 + 超额动量防守策略（all_weather_momentum）单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.all_weather_momentum import compute_all_weather_weights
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


def test_all_weather_filters_losers_respects_cap_and_shifts_to_shv():
    """跑输 SHV 的资产被踢出，单一入选资产受 50% 上限约束，其余全部切入 SHV 防守。"""
    spy = InstrumentId.from_str("SPY.US")
    gld = InstrumentId.from_str("GLD.US")
    ief = InstrumentId.from_str("IEF.US")
    shv = InstrumentId.from_str("SHV.US")

    t = np.arange(80)
    shv_px = 110.0 * np.exp(0.0002 * t)  # 年化 ~5%
    spy_down = 400.0 * np.exp(-0.0015 * t) * (1.0 + 0.01 * np.sin(t))
    ief_down = 100.0 * np.exp(-0.0008 * t) * (1.0 + 0.004 * np.sin(t))
    gld_up = 180.0 * np.exp(0.0012 * t) * (1.0 + 0.005 * np.sin(t))

    # 1. 股债双杀，仅黄金跑赢 SHV：黄金封顶 50%，其余 48% 进 SHV
    w1 = compute_all_weather_weights(
        {spy: spy_down.tolist(), gld: gld_up.tolist(), ief: ief_down.tolist(), shv: shv_px.tolist()},
        shv, lookback_days=60, vol_window=40, target_vol=0.20, max_asset_weight=0.50, invest_ratio=0.98,
    )
    assert set(w1) == {gld, shv}
    assert np.isclose(w1[gld], 0.50)
    assert np.isclose(w1[shv], 0.48)

    # 2. 全部风险资产跑输 SHV：98% 全仓 SHV
    gld_down = 180.0 * np.exp(-0.0005 * t)
    w2 = compute_all_weather_weights(
        {spy: spy_down.tolist(), gld: gld_down.tolist(), ief: ief_down.tolist(), shv: shv_px.tolist()},
        shv, lookback_days=60, vol_window=40, target_vol=0.12, max_asset_weight=0.50, invest_ratio=0.98,
    )
    assert set(w2) == {shv}
    assert np.isclose(w2[shv], 0.98)

    # 3. 股票和低波债同时跑赢 SHV：波动率倒数给低波债更大权重
    spy_up = 400.0 * np.exp(0.0015 * t) * (1.0 + 0.02 * np.sin(t))
    ief_up = 100.0 * np.exp(0.0006 * t) * (1.0 + 0.003 * np.sin(t))
    w3 = compute_all_weather_weights(
        {spy: spy_up.tolist(), gld: gld_up.tolist(), ief: ief_up.tolist(), shv: shv_px.tolist()},
        shv, lookback_days=60, vol_window=40, target_vol=0.15, max_asset_weight=0.50, invest_ratio=0.98,
    )
    assert w3[ief] > w3[spy]
    assert np.isclose(sum(w3.values()), 0.98)


def test_all_weather_backtest_rotates_to_gold_and_shv_without_lookahead():
    """验证股债下跌而黄金上涨时自动切换至黄金与短债，且修改未来价格不影响此前成交。"""
    days = [d.date() for d in pd.bdate_range("2022-01-03", "2023-06-30")]
    n = len(days)
    rng = np.random.default_rng(21)
    p_spy = 400.0 * np.cumprod(1.0 + rng.normal(-0.001, 0.015, n))
    p_ief = 105.0 * np.cumprod(1.0 + rng.normal(-0.0006, 0.006, n))
    p_gld = 170.0 * np.cumprod(1.0 + rng.normal(0.0012, 0.008, n))
    p_shv = 110.0 * np.cumprod(1.0 + np.full(n, 0.00018))

    p_gld_mod = p_gld.copy()
    p_gld_mod[-30:] *= 0.5
    cut_ts = pd.Timestamp(days[-35], tz="UTC")

    pool = Pool(name="aw_test", description="", symbols=["SPY.US", "GLD.US", "IEF.US", "SHV.US"])
    params = BacktestParams(
        pool="aw_test",
        start=date(2022, 5, 1),
        end=date(2023, 6, 30),
        adjust="ratio",
        strategy="all_weather_momentum",
        strategy_params={
            "defensive_symbol": "SHV.US",
            "lookback_days": 60,
            "vol_window": 40,
            "target_vol": 0.10,
            "max_asset_weight": 0.50,
            "rebalance_band": 0.05,
        },
    )

    fills_before = []
    for arr in (p_gld, p_gld_mod):
        with BarStore(":memory:") as store:
            store.ingest({
                "SPY.US": _make_bars(days, p_spy),
                "GLD.US": _make_bars(days, arr),
                "IEF.US": _make_bars(days, p_ief),
                "SHV.US": _make_bars(days, p_shv),
            }, source="test", adjust="ratio")
            store.save_lot_sizes({"SPY.US": 1, "GLD.US": 1, "IEF.US": 1, "SHV.US": 1})
            res = run_backtest(store, pool, params)
            assert res.markets[0].trades >= 4
            bought = set(res.fills["instrument_id"].astype(str))
            assert "GLD.US" in bought and "SHV.US" in bought
            f = res.fills
            f = f[pd.to_datetime(f["ts_last"], utc=True) < cut_ts]
            fills_before.append(f[["instrument_id", "side", "filled_qty", "avg_px"]].reset_index(drop=True))

    pd.testing.assert_frame_equal(fills_before[0], fills_before[1])
