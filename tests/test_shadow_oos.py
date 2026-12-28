from datetime import date

import pandas as pd
import pytest

from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.paper.shadow import evaluate_oos


def _build_demo_inputs():
    universe = ["XLF.US", "XLK.US", "XLV.US", "XLE.US", "XLI.US"]
    benchmark = "SPY.US"
    bars = {
        s: demo_daily_bars(s, date(2020, 1, 1), date(2024, 12, 31)).set_index("trade_date")
        for s in [*universe, benchmark]
    }
    opens = pd.DataFrame({s: f["open"] for s, f in bars.items()})
    closes = pd.DataFrame({s: f["close"] for s, f in bars.items()})
    month_ends = closes.groupby([closes.index.map(lambda d: (d.year, d.month))]).apply(lambda g: g.index[-1]).tolist()
    valid_days = [d for d in month_ends if closes.index.get_loc(d) >= 130]
    snapshots = {
        d: {
            "fast": {s: (0.4 if i < 2 else 0.0) for i, s in enumerate(universe)},
            "slow": {s: (0.4 if i >= 3 else 0.0) for i, s in enumerate(universe)},
        }
        for d in valid_days
    }
    return opens, closes, snapshots, benchmark, universe, valid_days


def test_evaluate_oos_splits_and_reports_cost_sensitivity():
    opens, closes, snapshots, benchmark, universe, valid_days = _build_demo_inputs()
    split = valid_days[len(valid_days) // 2]
    report = evaluate_oos(opens, closes, snapshots, benchmark, universe, split, cost_bps=10, double_cost_bps=20)
    assert report["schema"] == "prism.shadow.oos.v1"
    assert report["in_sample_decisions"] + report["oos_decisions"] == len(valid_days)
    assert report["verdict"] in ("pass", "fail", "inconclusive")
    assert report["dynamic_vs_static"]["missed_rebound_20d_mean"] >= 0.0
    assert report["double_cost_sensitivity"]["dynamic_net_return"] <= report["oos_results"]["dynamic"]["net_return"] + 1e-12


def test_evaluate_oos_rejects_empty_split():
    opens, closes, snapshots, benchmark, universe, valid_days = _build_demo_inputs()
    with pytest.raises(ValueError, match="划分"):
        evaluate_oos(opens, closes, snapshots, benchmark, universe, valid_days[-1])
    with pytest.raises(ValueError, match="划分"):
        evaluate_oos(opens, closes, snapshots, benchmark, universe, date(2019, 1, 1))
