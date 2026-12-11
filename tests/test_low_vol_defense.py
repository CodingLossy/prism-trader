"""low_vol_defense 低波动防守 + 独立桶趋势过滤策略单元测试。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.low_vol_defense import compute_low_vol_defense_weights
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def _smooth_series(n: int, drift: float, vol: float, seed: int) -> list[float]:
    rng = np.random.default_rng(seed)
    rets = drift + vol * rng.standard_normal(n - 1)
    prices = [100.0]
    for r in rets:
        prices.append(max(1.0, prices[-1] * (1.0 + float(r))))
    return prices


def test_compute_low_vol_defense_selects_lowest_vol_and_parks_broken_sleeves_in_cash():
    day = date(2025, 1, 2)
    low_up = InstrumentId.from_str("2.HK")
    low_down = InstrumentId.from_str("6.HK")
    high_up = InstrumentId.from_str("700.HK")

    closes = {
        low_up: [100.0 + 0.05 * i for i in range(160)],
        low_down: [100.0 + 0.05 * i for i in range(120)] + [106.0 - 0.15 * i for i in range(40)],
        high_up: _smooth_series(160, drift=0.002, vol=0.04, seed=42),
    }
    dates = {low_up: day, low_down: day, high_up: day}

    # 关闭趋势过滤时，两只低波标的满额分配 98%，且不会选中高波动 700.HK
    w_no_trend = compute_low_vol_defense_weights(
        closes, dates, set(), day,
        vol_window=60, top_n=2, buffer_ratio=1.5, trend_days=0, invest_ratio=0.98,
    )
    assert set(w_no_trend) == {low_up, low_down}
    assert sum(w_no_trend.values()) == pytest.approx(0.98, abs=1e-4)

    # 开启趋势过滤后，low_down 独立风险桶直接清零留作现金，绝不把权重转嫁给 low_up 或 700.HK
    w_trend = compute_low_vol_defense_weights(
        closes, dates, set(), day,
        vol_window=60, top_n=2, buffer_ratio=1.5, trend_days=100, invest_ratio=0.98,
    )
    assert set(w_trend) == {low_up}
    assert w_trend[low_up] == pytest.approx(w_no_trend[low_up], abs=1e-6)
    assert sum(w_trend.values()) < 0.98 - 0.20  # low_down 风险桶留作现金


def test_compute_low_vol_defense_hysteresis_buffer_reduces_churn():
    day = date(2025, 1, 2)
    a = InstrumentId.from_str("1.HK")
    b = InstrumentId.from_str("2.HK")
    c = InstrumentId.from_str("3.HK")
    d = InstrumentId.from_str("5.HK")
    closes = {
        a: _smooth_series(120, 0.0004, 0.003, 1),
        b: _smooth_series(120, 0.0004, 0.006, 2),
        c: _smooth_series(120, 0.0004, 0.009, 3),
        d: _smooth_series(120, 0.0004, 0.025, 4),
    }
    dates = {k: day for k in closes}
    w = compute_low_vol_defense_weights(
        closes, dates, {c}, day,
        vol_window=60, top_n=2, buffer_ratio=1.5, trend_days=0, invest_ratio=0.98,
    )
    assert set(w) == {a, c}


def test_low_vol_defense_backtest_executes_at_market_open_without_lookahead(tmp_path: Path):
    idx = pd.bdate_range("2022-01-03", "2024-12-31", tz="Asia/Hong_Kong") + pd.Timedelta(hours=16)
    idx_utc = idx.tz_convert("UTC")

    def make_df(vals: list[float]) -> pd.DataFrame:
        arr = np.asarray(vals, dtype=float)
        return pd.DataFrame(
            {
                "trade_date": idx.date,
                "open": arr * 0.999,
                "high": arr * 1.005,
                "low": arr * 0.995,
                "close": arr,
                "volume": 1e6,
            }
        )

    n = len(idx_utc)
    syms = ["2.HK", "6.HK", "941.HK", "700.HK"]
    bars = {
        "2.HK": make_df(_smooth_series(n, 0.0005, 0.004, 11)),
        "6.HK": make_df(_smooth_series(n, 0.0004, 0.005, 12)),
        "941.HK": make_df(_smooth_series(n, 0.0005, 0.006, 13)),
        "700.HK": make_df(_smooth_series(n, 0.0002, 0.030, 14)),
    }
    db = tmp_path / "m.duckdb"
    with BarStore(db) as store:
        store.ingest(bars, source="demo", adjust="ratio")
        store.save_lot_sizes({"2.HK": 500, "6.HK": 500, "941.HK": 500, "700.HK": 100})
        pool = Pool(name="hk_lv_test", description="test", symbols=tuple(syms))
        res = run_backtest(
            store,
            pool,
            BacktestParams(
                pool="hk_lv_test",
                start=date(2023, 1, 3),
                end=date(2024, 12, 31),
                adjust="ratio",
                strategy="low_vol_defense",
                strategy_params={
                    "vol_window": 60,
                    "top_n": 2,
                    "buffer_ratio": 1.5,
                    "trend_days": 100,
                    "rebalance_band": 0.20,
                },
            ),
        )
    assert len(res.markets) == 1
    hk = res.markets[0]
    assert hk.market == "HK" and hk.trades >= 2
    assert abs(hk.final_equity - hk.account_cash) / hk.starting_cash < 0.005


def test_low_vol_defense_paper_signals_and_plan_orders(tmp_path: Path):
    from prism_trader.paper.broker import LocalPaperBroker
    from prism_trader.paper.engine import compute_low_vol_defense_signals, execute_plan
    from prism_trader.paper.risk import AuditLog, KillSwitch, RiskConfig, RiskGuard
    from prism_trader.research.hypothesis import Ledger

    idx = pd.bdate_range("2023-01-02", "2024-12-31", tz="Asia/Hong_Kong") + pd.Timedelta(hours=16)

    def make_df(vals: list[float]) -> pd.DataFrame:
        arr = np.asarray(vals, dtype=float)
        return pd.DataFrame(
            {"trade_date": idx.date, "open": arr, "high": arr * 1.005, "low": arr * 0.995, "close": arr, "volume": 1e6}
        )

    n = len(idx)
    syms = ["2.HK", "6.HK", "941.HK", "700.HK"]
    bars = {
        "2.HK": make_df([50.0 + 0.03 * i for i in range(n)]),
        "6.HK": make_df([40.0 + 0.02 * i for i in range(n)]),
        "941.HK": make_df([60.0 + 0.01 * i for i in range(n - 50)] + [65.0 - 0.3 * i for i in range(50)]),
        "700.HK": make_df(_smooth_series(n, 0.0002, 0.035, 99)),
    }
    db = tmp_path / "m.duckdb"
    pools_file = tmp_path / "pools.toml"
    pools_file.write_text(
        '[pools.hk_lv]\ndescription = "test"\nsymbols = ["2.HK", "6.HK", "941.HK", "700.HK"]\n',
        encoding="utf-8",
    )
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.append({
        "event": "register", "id": "LV01", "hash": "abcd", "title": "t",
        "strategy": "low_vol_defense", "pool": "hk_lv", "pool_symbols": syms, "adjust": "ratio",
    })
    ledger.append({
        "event": "test", "id": "LV01", "passed": True,
        "params": {"vol_window": 60, "top_n": 2, "buffer_ratio": 1.5, "trend_days": 100, "rebalance_band": 0.20},
        "data_range": ["2024-01-01", "2024-12-31"],
    })
    paper_dir = tmp_path / "paper"
    cfg = RiskConfig()
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    guard = RiskGuard(cfg, ks, audit, ledger)
    broker = LocalPaperBroker(paper_dir / "accounts" / "LV01.json", cfg)

    with BarStore(db) as store:
        store.ingest(bars, source="demo", adjust="ratio")
        store.save_lot_sizes({"2.HK": 500, "6.HK": 500, "941.HK": 500, "700.HK": 100})
        loaded = store.load(syms, adjust="ratio")
        sigs = compute_low_vol_defense_signals(
            loaded, syms,
            {"vol_window": 60, "top_n": 2, "buffer_ratio": 1.5, "trend_days": 100, "rebalance_band": 0.20},
            now_utc=pd.Timestamp("2025-01-01 00:00", tz="UTC"),
        )
        active = {s["symbol"] for s in sigs if s["hold"]}
        assert active == {"2.HK", "6.HK"}
        plan = execute_plan(
            "LV01", store=store, ledger=ledger, broker=broker, risk_guard=guard,
            pools_file=pools_file, execute=True, now_utc=pd.Timestamp("2025-01-01 00:00", tz="UTC"),
        )
    assert len(plan.receipts) == 2
    assert {r.symbol for r in plan.receipts} == {"2.HK", "6.HK"}

