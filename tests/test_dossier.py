import json
from datetime import date

import pytest

from prism_trader.backtest.sector_lab import SYMBOLS as SECTOR_SYMBOLS, walk_forward_oos
from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.dossier import build_dossier, render_markdown
from prism_trader.research.event_study import summarize_earnings_impact


def test_sector_lab_walk_forward_oos_whole_shares():
    bars = {s: demo_daily_bars(s, date(2020, 1, 1), date(2024, 12, 31)) for s in SECTOR_SYMBOLS}
    res_whole = walk_forward_oos(bars, whole_shares=True, train_sessions=252, test_sessions=63, bps=10)
    res_frac = walk_forward_oos(bars, whole_shares=False, train_sessions=252, test_sessions=63, bps=10)
    assert res_whole["schema"] == "prism.sector_lab.oos.v1"
    assert res_whole["status"] == "ok"
    assert res_whole["whole_shares"] is True
    assert res_whole["folds_count"] >= 4
    assert 0.0 <= res_whole["win_rate_vs_spy"] <= 1.0
    assert res_frac["folds_count"] == res_whole["folds_count"]
    with pytest.raises(ValueError):
        walk_forward_oos(bars, train_sessions=30)


def test_event_study_summarize_earnings_impact():
    sample_report = {
        "schema": "prism.event-study.v1",
        "symbol": "AAPL.US",
        "benchmark": "SPY.US",
        "source": "sec_accepted_retrospective",
        "form": "10-Q",
        "status": "available",
        "eligible_events": 12,
        "excluded": {"overlap": 2},
        "groups": {
            "10-Q": {
                "windows": {
                    "1": {"status": "available", "n": 10, "mean_car": 0.015, "median_car": 0.01,
                          "positive_fraction": 0.7, "mean_car95": [0.002, 0.028]},
                    "5": {"status": "available", "n": 10, "mean_car": -0.005, "median_car": -0.003,
                          "positive_fraction": 0.4, "mean_car95": [-0.02, 0.01]},
                    "20": {"status": "insufficient", "n": 3},
                }
            }
        },
    }
    summary = summarize_earnings_impact(sample_report)
    assert summary["schema"] == "prism.event-impact.v1"
    assert len(summary["highlights"]) == 1
    w = summary["highlights"][0]["windows"]
    assert w["1"]["direction"] == "positive" and w["1"]["ci95_excludes_zero"] is True
    assert w["5"]["direction"] == "negative" and w["5"]["ci95_excludes_zero"] is False
    assert w["20"]["status"] == "insufficient"
    with pytest.raises(ValueError):
        summarize_earnings_impact({"schema": "wrong"})


def test_dossier_markdown_and_cli_export_read_only(tmp_path, capsys):
    db = tmp_path / "market.duckdb"
    pools = tmp_path / "pools.toml"
    symbols = ["SPY.US", "AAPL.US", "MSFT.US"]
    pools.write_text(
        '[pools.mini]\ndescription = "mini"\nsymbols = ["SPY.US", "AAPL.US", "MSFT.US"]\n',
        encoding="utf-8",
    )
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2019, 1, 1), date(2022, 1, 1)) for s in symbols}
        store.ingest(bars, source="derived", adjust="ratio")
    before = db.stat().st_mtime_ns
    out_md = tmp_path / "report.md"

    args = build_parser().parse_args([
        "--db", str(db), "--pools-file", str(pools),
        "dossier", "--radar-pool", "mini", "--portfolio-pool", "mini",
        "--market", "US", "--ledger", str(tmp_path / "missing_ledger.jsonl"),
        "--end", "2021-12-31", "--out", str(out_md),
    ])
    assert args.func(args) == 0
    assert out_md.exists()
    content = out_md.read_text(encoding="utf-8")
    assert "# Prism Trader 研究简报" in content
    assert "## 1. 市场环境雷达与状态模型" in content
    assert "## 2. 组合风险与历史压力测试" in content
    assert db.stat().st_mtime_ns == before

    # JSON output mode
    data = build_dossier(db, pools, tmp_path / "missing_ledger.jsonl",
                         radar_pool="mini", portfolio_pool="mini", markets=("US",), end=date(2021, 12, 31))
    assert data["schema"] == "prism.dossier.v1"
    assert "Prism Trader 研究简报" in render_markdown(data)
