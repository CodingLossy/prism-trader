"""全球多资产独立风险桶时间序列动量策略（global_tsmom）单元测试。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.global_tsmom import compute_global_tsmom_weights
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def _noisy_trend(start: float, drift: float, vol: float, n: int = 120) -> list[float]:
    rng = np.random.default_rng(7)
    rets = drift + vol * rng.standard_normal(n - 1)
    prices = [start]
    for r in rets:
        prices.append(prices[-1] * (1.0 + float(r)))
    return prices


def test_global_tsmom_fixed_sleeve_derisks_automatically():
    spy = InstrumentId.from_str("SPY.US")
    efa = InstrumentId.from_str("EFA.US")
    dbc = InstrumentId.from_str("DBC.US")
    gld = InstrumentId.from_str("GLD.US")
    shv = InstrumentId.from_str("SHV.US")

    shv_up = [100.0 * (1.0 + 0.03 * i / 252.0) for i in range(120)]
    up_low_vol = _noisy_trend(100.0, 0.0012, 0.006, 120)
    down_asset = _noisy_trend(100.0, -0.0015, 0.010, 120)

    # 1. 仅 1 个资产跑赢 SHV，其余 3 个下跌 -> 单个资产只占自己的 1/4 风险桶（不超过 max_asset_weight），其余进 SHV
    w1 = compute_global_tsmom_weights(
        {spy: down_asset, efa: down_asset, dbc: up_low_vol, gld: down_asset, shv: shv_up},
        shv,
        lookback_days=60,
        vol_window=30,
        target_vol=0.12,
        max_asset_weight=0.25,
        invest_ratio=0.98,
    )
    assert set(w1.keys()) == {dbc, shv}
    assert w1[dbc] <= 0.25 + 1e-9
    assert w1[shv] >= 0.73 - 1e-9
    assert sum(w1.values()) == pytest.approx(0.98)

    # 2. 全部 4 个资产均跑输 SHV -> 100% 转入 SHV
    w2 = compute_global_tsmom_weights(
        {spy: down_asset, efa: down_asset, dbc: down_asset, gld: down_asset, shv: shv_up},
        shv,
        lookback_days=60,
        vol_window=30,
        target_vol=0.12,
        max_asset_weight=0.25,
        invest_ratio=0.98,
    )
    assert w2 == {shv: pytest.approx(0.98)}


def test_global_tsmom_end_to_end_backtest(tmp_path: Path):
    db = tmp_path / "m.duckdb"
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    syms = ["SPY.US", "EFA.US", "DBC.US", "GLD.US", "SHV.US"]
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, start, end) for s in syms}
        shv_df = bars["SHV.US"].copy()
        vals = [100.0 * (1.0 + 0.03 * i / 252.0) for i in range(len(shv_df))]
        shv_df["open"] = vals
        shv_df["high"] = [v * 1.001 for v in vals]
        shv_df["low"] = [v * 0.999 for v in vals]
        shv_df["close"] = vals
        bars["SHV.US"] = shv_df
        store.ingest(bars, source="demo", adjust="ratio")

        pool = Pool(name="gma_test", description="test", symbols=tuple(syms))
        res = run_backtest(
            store,
            pool,
            BacktestParams(
                pool="gma_test",
                start=date(2022, 1, 1),
                end=end,
                adjust="ratio",
                strategy="global_tsmom",
                strategy_params={
                    "defensive_symbol": "SHV.US",
                    "lookback_days": 60,
                    "vol_window": 30,
                    "target_vol": 0.12,
                    "max_asset_weight": 0.25,
                    "rebalance_band": 0.03,
                },
            ),
        )

    assert len(res.markets) == 1
    m = res.markets[0]
    assert m.market == "US" and m.trades > 0
    assert abs(m.final_equity - m.account_cash) / m.starting_cash < 0.005
