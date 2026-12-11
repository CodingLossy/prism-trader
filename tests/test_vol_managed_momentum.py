"""月度波动率目标 + 风险调整动量轮动策略（vol_managed_momentum）单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.vol_managed_momentum import compute_target_weights
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def _make_bars(days: list[date], closes: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": days,
        "open": closes,
        "high": closes * 1.01,
        "low": closes * 0.99,
        "close": closes,
        "volume": 2_000_000.0,
        "turnover": closes * 2_000_000.0,
    })


def test_risk_adjusted_ranking_and_inverse_vol_and_vol_target():
    """平稳上涨股排名高于同等涨幅但大幅震荡的高波股，且高波动组合自动缩减总仓位。"""
    n = 100
    t = np.arange(n)
    # 两者 100 天涨幅接近，但 STEADY 波动极低，WILD 大幅震荡
    steady = 100.0 * np.exp(0.002 * t) * (1.0 + 0.002 * np.sin(t))
    wild = 100.0 * np.exp(0.0022 * t) * (1.0 + 0.04 * np.sin(t))

    iid_s = InstrumentId.from_str("STEADY.US")
    iid_w = InstrumentId.from_str("WILD.US")
    sig_day = date(2024, 6, 3)

    # 只选 top_n=1：虽然 WILD 原始涨幅略高，但风险调整动量应选 STEADY
    w1 = compute_target_weights(
        {iid_s: steady.tolist(), iid_w: wild.tolist()},
        {iid_s: sig_day, iid_w: sig_day},
        set(),
        sig_day,
        lookback_days=60, skip_days=5, vol_window=40, top_n=1,
        buffer_ratio=1.5, target_vol=0.15, abs_filter=True, invest_ratio=0.98,
    )
    assert set(w1) == {iid_s}
    assert np.isclose(w1[iid_s], 0.98)

    # 选 top_n=2：STEADY 权重大于 WILD；当 target_vol=0.05（低于篮子实际波动）时总仓位缩水
    w2 = compute_target_weights(
        {iid_s: steady.tolist(), iid_w: wild.tolist()},
        {iid_s: sig_day, iid_w: sig_day},
        set(),
        sig_day,
        lookback_days=60, skip_days=5, vol_window=40, top_n=2,
        buffer_ratio=1.5, target_vol=0.05, abs_filter=True, invest_ratio=0.98,
    )
    assert w2[iid_s] > w2[iid_w]
    assert sum(w2.values()) < 0.80  # 目标波动率触发平滑降仓


def test_rank_buffer_prevents_boundary_churn():
    """已持仓标的排在第 3 名（top_n=2, buffer_ratio=1.5 => exit_rank=3）时保留不换仓。"""
    n = 90
    t = np.arange(n)
    # 4 只平稳上涨股，涨幅 A > B > C > D
    closes = {
        InstrumentId.from_str(sym): (100.0 * np.exp(r * t) * (1.0 + 0.002 * np.sin(t))).tolist()
        for sym, r in [("AAA.US", 0.004), ("BBB.US", 0.003), ("CCC.US", 0.002), ("DDD.US", 0.001)]
    }
    sig_day = date(2024, 6, 3)
    dates = {k: sig_day for k in closes}

    # 当前持有 AAA 和 CCC（排名第 1 和第 3）：第 3 名在保留区内，不应被第 2 名 BBB 换掉
    w = compute_target_weights(
        closes, dates,
        {InstrumentId.from_str("AAA.US"), InstrumentId.from_str("CCC.US")},
        sig_day,
        lookback_days=60, skip_days=5, vol_window=40, top_n=2,
        buffer_ratio=1.5, target_vol=0.20, abs_filter=True, invest_ratio=0.98,
    )
    assert set(w) == {InstrumentId.from_str("AAA.US"), InstrumentId.from_str("CCC.US")}

    # 当前持有 AAA 和 DDD（排名第 1 和第 4）：第 4 名跌出保留区（>3），被第 2 名 BBB 替换
    w_drop = compute_target_weights(
        closes, dates,
        {InstrumentId.from_str("AAA.US"), InstrumentId.from_str("DDD.US")},
        sig_day,
        lookback_days=60, skip_days=5, vol_window=40, top_n=2,
        buffer_ratio=1.5, target_vol=0.20, abs_filter=True, invest_ratio=0.98,
    )
    assert set(w_drop) == {InstrumentId.from_str("AAA.US"), InstrumentId.from_str("BBB.US")}


def test_vol_managed_momentum_backtest_and_no_lookahead():
    """端到端跑通 Nautilus 回测（含现金自检），并验证修改未来价格不影响此前成交。"""
    days = [d.date() for d in pd.bdate_range("2023-01-03", "2024-06-28")]
    n = len(days)
    rng = np.random.default_rng(7)
    p1 = 100.0 * np.cumprod(1.0 + rng.normal(0.0012, 0.010, n))
    p2 = 100.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.014, n))
    p3 = 100.0 * np.cumprod(1.0 + rng.normal(0.0002, 0.018, n))

    p1_mod = p1.copy()
    p1_mod[-35:] *= 0.4
    cut_ts = pd.Timestamp(days[-40], tz="UTC")

    pool = Pool(name="vm_test", description="", symbols=["AAA.US", "BBB.US", "CCC.US"])
    params = BacktestParams(
        pool="vm_test",
        start=date(2023, 6, 1),
        end=date(2024, 6, 28),
        adjust="ratio",
        strategy="vol_managed_momentum",
        strategy_params={
            "lookback_days": 60, "skip_days": 5, "vol_window": 40,
            "top_n": 2, "buffer_ratio": 1.5, "target_vol": 0.12,
        },
    )

    fills_before = []
    for arr in (p1, p1_mod):
        with BarStore(":memory:") as store:
            store.ingest({
                "AAA.US": _make_bars(days, arr),
                "BBB.US": _make_bars(days, p2),
                "CCC.US": _make_bars(days, p3),
            }, source="test", adjust="ratio")
            store.save_lot_sizes({"AAA.US": 1, "BBB.US": 1, "CCC.US": 1})
            res = run_backtest(store, pool, params)
            assert res.markets[0].trades >= 2
            f = res.fills
            f = f[pd.to_datetime(f["ts_last"], utc=True) < cut_ts]
            fills_before.append(f[["instrument_id", "side", "filled_qty", "avg_px"]].reset_index(drop=True))

    pd.testing.assert_frame_equal(fills_before[0], fills_before[1])
