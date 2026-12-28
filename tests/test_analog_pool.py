import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.analog_pool import (
    H, LOOKBACK, analyze_pool, normalize_weights, simulate_scenarios,
)


def _synth_ohlc(seed: int, periods: int = 500, start: str = "2018-01-01") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=periods)
    rets = rng.normal(0.0004, 0.015, size=periods)
    close = 100.0 * np.cumprod(1.0 + rets)
    open_ = close * (1.0 + rng.normal(0.0, 0.003, size=periods))
    high = np.maximum(open_, close) * (1.0 + np.abs(rng.normal(0.005, 0.004, size=periods)))
    low = np.minimum(open_, close) * (1.0 - np.abs(rng.normal(0.005, 0.004, size=periods)))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=dates)


def test_normalize_weights_validation():
    w = normalize_weights(None)
    assert set(w) == {"shape", "volatility", "trend", "drawdown", "relative"}
    assert normalize_weights({"shape": 2.0, "trend": 0.5})["volatility"] == 0.0
    with pytest.raises(ValueError, match="未知"):
        normalize_weights({"unknown": 1.0})
    with pytest.raises(ValueError, match="非负"):
        normalize_weights({"shape": -1.0})
    with pytest.raises(ValueError, match="大于 0"):
        normalize_weights({"shape": 0.0})


def test_cross_stock_no_leakage_and_deterministic_simulation():
    frames = {
        "SPY.US": _synth_ohlc(1, 520),
        "AAPL.US": _synth_ohlc(2, 520),
        "MSFT.US": _synth_ohlc(3, 520),
        "NVDA.US": _synth_ohlc(4, 520),
    }
    res1 = analyze_pool(frames, "AAPL.US", "SPY.US", k=12, n_sims=400, seed=99)
    res2 = analyze_pool(frames, "AAPL.US", "SPY.US", k=12, n_sims=400, seed=99)
    assert res1["status"] == "ok"
    assert res1["analogs"]["n"] == 12
    assert res1["analogs"]["unique_symbols"] >= 2
    assert res1["simulation"] == res2["simulation"]

    # Every selected analogue must finish strictly before the query 60-session lookback starts
    query_window_start = frames["AAPL.US"].index[-1 - LOOKBACK]
    for case in res1["cases"]:
        assert pd.Timestamp(case["exit"]) < query_window_start

    # Non-overlapping check within each symbol
    by_sym: dict[str, list[int]] = {}
    for case in res1["cases"]:
        idx = frames[case["symbol"]].index.get_loc(pd.Timestamp(case["signal"]))
        for prev in by_sym.get(case["symbol"], []):
            assert abs(idx - prev) >= H
        by_sym.setdefault(case["symbol"], []).append(idx)

    sim = res1["simulation"]
    assert 0.0 <= sim["prob_positive"] <= 1.0
    assert 0.0 <= sim["prob_touch_take"] <= 1.0
    assert 0.0 <= sim["prob_touch_stop"] <= 1.0
    assert 0.0 <= sim["prob_drawdown_exceed"] <= 1.0
    q = sim["terminal_quantiles"]
    assert q["p10"] <= q["p25"] <= q["p50"] <= q["p75"] <= q["p90"]


def test_custom_weights_change_selection_and_invalid_query_fails_closed():
    frames = {
        "SPY.US": _synth_ohlc(10, 480),
        "AAPL.US": _synth_ohlc(11, 480),
        "MSFT.US": _synth_ohlc(12, 480),
    }
    r_shape = analyze_pool(frames, "AAPL.US", "SPY.US", weights={"shape": 1.0}, k=10, n_sims=200)
    r_trend = analyze_pool(frames, "AAPL.US", "SPY.US", weights={"trend": 1.0, "drawdown": 1.0}, k=10, n_sims=200)
    assert r_shape["status"] == "ok" and r_trend["status"] == "ok"
    assert [(c["symbol"], c["signal"]) for c in r_shape["cases"]] != [
        (c["symbol"], c["signal"]) for c in r_trend["cases"]
    ]

    # Corrupting last bar of target must return unavailable, never fill forward
    broken = {k: v.copy() for k, v in frames.items()}
    broken["AAPL.US"].iloc[-1, 3] = np.nan
    assert analyze_pool(broken, "AAPL.US", "SPY.US")["status"] == "unavailable"


def test_cli_analog_pool_read_only(tmp_path, capsys):
    db = tmp_path / "market.duckdb"
    pools_file = tmp_path / "pools.toml"
    pools_file.write_text('[pools.mini]\ndescription = "mini"\nsymbols = ["SPY.US", "AAPL.US", "MSFT.US"]\n')
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2017, 1, 1), date(2021, 1, 1)) for s in ["SPY.US", "AAPL.US", "MSFT.US"]}
        store.ingest(bars, source="derived", adjust="ratio")
    before = db.stat().st_mtime_ns
    weights_file = tmp_path / "weights.json"
    weights_file.write_text('{"shape": 1.0, "volatility": 0.5, "trend": 1.0, "drawdown": 0.5, "relative": 1.0}')

    args = build_parser().parse_args([
        "--db", str(db), "--pools-file", str(pools_file),
        "analog-pool", "AAPL.US", "--pool", "mini", "--weights", str(weights_file),
        "--k", "10", "--sims", "250", "--end", "2020-12-31",
    ])
    assert args.func(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schema"] == "prism.analog_pool.v1"
    assert out["status"] == "ok"
    assert out["session"] <= "2020-12-31"
    assert out["simulation"]["simulations"] == 250
    assert db.stat().st_mtime_ns == before
