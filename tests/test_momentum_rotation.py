"""月度横截面双动量轮动策略（momentum_rotation）单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from prism_trader.backtest.runner import BacktestParams, run_backtest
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


def test_momentum_rotation_picks_leaders_and_rotates_cleanly():
    """构造 3 只美股：前半年 A/B 上涨、C 下跌；后半年 C 大涨、A 下跌。验证策略只买赢家并按月换仓。"""
    days = [d.date() for d in pd.bdate_range("2023-01-03", "2024-06-28")]
    n = len(days)
    mid = n // 2

    # A: 前半段大涨，后半段下跌
    p_a = np.concatenate([
        np.linspace(100, 180, mid),
        np.linspace(180, 110, n - mid),
    ])
    # B: 全程稳步上涨
    p_b = np.linspace(100, 170, n)
    # C: 前半段下跌，后半段飙升
    p_c = np.concatenate([
        np.linspace(100, 70, mid),
        np.linspace(70, 220, n - mid),
    ])

    pool = Pool(name="test_mom", description="", symbols=["AAA.US", "BBB.US", "CCC.US"])
    with BarStore(":memory:") as store:
        store.ingest({
            "AAA.US": _make_bars(days, p_a),
            "BBB.US": _make_bars(days, p_b),
            "CCC.US": _make_bars(days, p_c),
        }, source="test", adjust="ratio")
        store.save_lot_sizes({"AAA.US": 1, "BBB.US": 1, "CCC.US": 1})

        res = run_backtest(store, pool, BacktestParams(
            pool="test_mom",
            start=date(2023, 6, 1),
            end=date(2024, 6, 28),
            adjust="ratio",
            strategy="momentum_rotation",
            strategy_params={"lookback_days": 60, "skip_days": 5, "top_n": 1, "abs_filter": True},
        ))

    m = res.markets[0]
    assert m.market == "US"
    assert m.trades >= 4  # 至少有开仓、换仓和结束平仓
    assert m.total_return > 0.3  # 抓住前半段 A 和后半段 C，大幅正收益
    # 早期买入 AAA.US（动量第一），后期换入 CCC.US
    buys = res.fills[res.fills["side"].astype(str).str.upper() == "BUY"]
    bought_syms = [str(x) for x in buys["instrument_id"]]
    assert bought_syms[0] == "AAA.US"
    assert "CCC.US" in bought_syms


def test_momentum_rotation_stays_cash_in_bear_market():
    """所有股票持续下跌时，绝对动量过滤（abs_filter=True）应保持空仓，不产生开仓交易。"""
    days = [d.date() for d in pd.bdate_range("2023-01-03", "2024-03-29")]
    n = len(days)
    p1 = np.linspace(100, 50, n)
    p2 = np.linspace(80, 45, n)

    pool = Pool(name="bear", description="", symbols=["700.HK", "2800.HK"])
    with BarStore(":memory:") as store:
        store.ingest({
            "700.HK": _make_bars(days, p1),
            "2800.HK": _make_bars(days, p2),
        }, source="test", adjust="ratio")
        store.save_lot_sizes({"700.HK": 100, "2800.HK": 500})

        res = run_backtest(store, pool, BacktestParams(
            pool="bear",
            start=date(2023, 6, 1),
            end=date(2024, 3, 29),
            adjust="ratio",
            strategy="momentum_rotation",
            strategy_params={"lookback_days": 60, "skip_days": 5, "top_n": 2, "abs_filter": True},
        ))

    m = res.markets[0]
    assert m.trades == 0
    assert m.total_return == 0.0
    assert m.max_drawdown == 0.0
    assert m.buy_and_hold_return < -0.25


def test_momentum_rotation_no_lookahead():
    """修改某日之后的价格，不得影响该日之前的成交记录（严格因果无未来函数）。"""
    days = [d.date() for d in pd.bdate_range("2023-01-03", "2024-03-29")]
    n = len(days)
    rng = np.random.default_rng(42)
    p1 = 100 * np.cumprod(1 + rng.normal(0.001, 0.015, n))
    p2 = 100 * np.cumprod(1 + rng.normal(0.0005, 0.015, n))

    # 修改最后 40 个交易日的价格
    p1_mod = p1.copy()
    p1_mod[-40:] *= 0.4
    cut_ts = pd.Timestamp(days[-45], tz="UTC")

    pool = Pool(name="causal", description="", symbols=["AAA.US", "BBB.US"])
    params = BacktestParams(
        pool="causal",
        start=date(2023, 6, 1),
        end=date(2024, 3, 29),
        adjust="ratio",
        strategy="momentum_rotation",
        strategy_params={"lookback_days": 60, "skip_days": 5, "top_n": 1, "abs_filter": True},
    )

    fills_before = []
    for arr in (p1, p1_mod):
        with BarStore(":memory:") as store:
            store.ingest({"AAA.US": _make_bars(days, arr), "BBB.US": _make_bars(days, p2)}, source="test", adjust="ratio")
            store.save_lot_sizes({"AAA.US": 1, "BBB.US": 1})
            res = run_backtest(store, pool, params)
            f = res.fills
            f = f[pd.to_datetime(f["ts_last"], utc=True) < cut_ts]
            fills_before.append(f[["instrument_id", "side", "filled_qty", "avg_px"]].reset_index(drop=True))

    pd.testing.assert_frame_equal(fills_before[0], fills_before[1])
