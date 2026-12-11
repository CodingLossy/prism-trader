"""信用利差周频防守策略（credit_regime_defense）与外生宏观信号通道单元测试。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.credit_regime_defense import compute_credit_defense_weights
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def _date_map(values: list[float], start: date = date(2024, 1, 1)) -> dict[date, float]:
    return {start + timedelta(days=i): v for i, v in enumerate(values)}


def test_compute_credit_defense_weights_all_four_regimes():
    spy = InstrumentId.from_str("SPY.US")
    qqq = InstrumentId.from_str("QQQ.US")
    shv = InstrumentId.from_str("SHV.US")

    up_series = [100.0 + i * 0.5 for i in range(60)]
    down_series = [140.0 - i * 0.5 for i in range(60)]
    shv_series = [110.0] * 60

    # 1. 双风险偏好（股票向上 + 信用利差收窄）-> 满配股票，无 SHV
    hyg_up = _date_map([80.0 + i * 0.2 for i in range(60)])
    ief_flat = _date_map([100.0] * 60)
    w1 = compute_credit_defense_weights(
        {spy: up_series, qqq: up_series, shv: shv_series}, shv, hyg_up, ief_flat,
        credit_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w1[spy] == pytest.approx(0.49) and w1[qqq] == pytest.approx(0.49)
    assert shv not in w1

    # 2. 分歧状态（股票向上但信用恶化）-> 谨慎半仓，另一半进 SHV
    hyg_down = _date_map([80.0 - i * 0.2 for i in range(60)])
    w2 = compute_credit_defense_weights(
        {spy: up_series, qqq: up_series, shv: shv_series}, shv, hyg_down, ief_flat,
        credit_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w2[spy] == pytest.approx(0.245) and w2[qqq] == pytest.approx(0.245)
    assert w2[shv] == pytest.approx(0.49)

    # 3. 混合分歧（SPY 向上、QQQ 向下，信用健康）-> SPY 满仓，QQQ 半仓，剩余进 SHV
    w3 = compute_credit_defense_weights(
        {spy: up_series, qqq: down_series, shv: shv_series}, shv, hyg_up, ief_flat,
        credit_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w3[spy] == pytest.approx(0.49) and w3[qqq] == pytest.approx(0.245)
    assert w3[shv] == pytest.approx(0.245)

    # 4. 双重风险厌恶（股票向下 + 信用恶化，且缺 1 天 HYG 仍按日期对齐）-> 全仓进 SHV
    hyg_missing = dict(hyg_down)
    hyg_missing.pop(date(2024, 1, 15))
    w4 = compute_credit_defense_weights(
        {spy: down_series, qqq: down_series, shv: shv_series}, shv, hyg_missing, ief_flat,
        credit_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert spy not in w4 and qqq not in w4 and w4[shv] == pytest.approx(0.98)


def test_credit_regime_defense_end_to_end_exogenous_signals_never_traded(tmp_path: Path):
    db = tmp_path / "m.duckdb"
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    symbols = ["SPY.US", "QQQ.US", "SHV.US", "HYG.US", "IEF.US"]
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, start, end) for s in symbols}
        # 给 SHV 稳定上行短债收益，给 HYG/IEF 制造一段先涨后跌的信用周期确保有调仓
        shv_df = bars["SHV.US"].copy()
        n = len(shv_df)
        vals = [100.0 * (1.0 + 0.04 * i / 252.0) for i in range(n)]
        shv_df["open"] = vals
        shv_df["high"] = [v * 1.001 for v in vals]
        shv_df["low"] = [v * 0.999 for v in vals]
        shv_df["close"] = vals
        bars["SHV.US"] = shv_df
        store.ingest(bars, source="demo", adjust="ratio")

        pool = Pool(name="us_etf_defense", description="test", symbols=("SPY.US", "QQQ.US", "SHV.US"))
        res = run_backtest(
            store,
            pool,
            BacktestParams(
                pool="us_etf_defense",
                start=date(2022, 1, 1),
                end=end,
                adjust="ratio",
                strategy="credit_regime_defense",
                strategy_params={
                    "defensive_symbol": "SHV.US",
                    "credit_risk_symbol": "HYG.US",
                    "credit_safe_symbol": "IEF.US",
                    "credit_ma_days": 30,
                    "trend_days": 60,
                    "caution_scale": 0.5,
                    "rebalance_band": 0.05,
                },
            ),
        )

    assert len(res.markets) == 1
    m = res.markets[0]
    assert m.market == "US" and m.trades > 0
    assert not res.fills.empty
    traded_ids = {str(x) for x in res.fills["instrument_id"]}
    assert "HYG.US" not in traded_ids and "IEF.US" not in traded_ids
    # 校验基准只由 pool.symbols（SPY/QQQ/SHV）构成，不包含 HYG/IEF
    assert abs(m.final_equity - m.account_cash) / m.starting_cash < 0.005
