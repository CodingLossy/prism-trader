import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research import analog
from prism_trader.research.probability import (
    block_interval, crps, disjoint, first_touch, frequencies, interval_margin,
)


@pytest.mark.parametrize("last,label", [
    ([106, 110, 90, 96], "tp_first"),
    ([94, 110, 90, 101], "sl_first"),
    ([100, 105, 95, 99], "ambiguous"),
    ([100, 105, 96, 100], "tp_first"),
    ([100, 101, 95, 98], "sl_first"),
    ([100, 104, 98, 100], "timeout"),
])
def test_open_then_range(last, label):
    assert first_touch([[100, 101, 99, 100], last], .05, .05) == label


def test_first_touch_and_validation():
    assert first_touch([[100, 101, 95, 99], [110, 111, 108, 110]], .1, .05) == "sl_first"
    assert first_touch([[100, 110, 99, 100]], .1, .05) == "tp_first"
    for bars in [[], [[100, 90, 95, 100]], [[100, np.nan, 95, 100]]]:
        with pytest.raises(ValueError):
            first_touch(bars, .05, .05)
    with pytest.raises(ValueError):
        first_touch([[100, 101, 99, 100]], .05, 0)


def test_disjoint_and_probability():
    assert disjoint([30, 11, 10, 30, 49, 50, 70], 20, 3) == [10, 30, 50]
    np.testing.assert_allclose(frequencies(["tp_first", "ambiguous"]), [.375, .125, .125, .375])
    np.testing.assert_allclose(frequencies(["timeout"], 0), [0, 0, 1, 0])
    assert block_interval([1] * 14) is None
    assert block_interval([1] * 15) == [1., 1.]
    assert block_interval(list(range(25))) == block_interval(list(range(25)))
    assert interval_margin(list(range(19))) is None
    assert interval_margin(list(range(20))) == 16
    assert crps([0, 2], 1) == pytest.approx(.5)
    assert crps([1, 1], 1) == 0


def frame(n):
    days = pd.bdate_range("2018-01-01", periods=n)
    close = 100 + 5*np.sin(np.arange(n)/10) + np.arange(n)*.005
    return pd.DataFrame(dict(open=close, high=close+1, low=close-1, close=close), index=days)


def test_analogs_do_not_use_future_data():
    df = frame(1300)
    price = df.to_numpy()
    query = 1100
    a = analog.episodes(price, .05, .05)
    b = analog.episodes(price[:query+1], .05, .05)
    chosen = analog.select(a, df.index, query)
    assert chosen == analog.select(b, df.index[:query+1], query)
    for ids in chosen[:2]:
        assert min(np.diff(ids)) >= 20
        assert max(ids) + 20 < query - 20
    assert analog.walk_forward(a, df.index, query) == analog.walk_forward(b, df.index[:query+1], query)


def test_insufficient_history_missing_rows_and_calibration():
    assert analog.analyze(frame(100))["reason"] == "insufficient_disjoint_history"
    df = frame(1300)
    df.iloc[1200] = np.nan
    episodes = analog.episodes(df.to_numpy(), .05, .05)
    assert episodes[1180].path is None
    assert 1200 not in episodes and 1220 not in episodes
    report = analog.analyze(df)
    assert report["status"] == "ok"
    assert len(report["cases"]) == report["analogs"]["n"] == 15
    assert report["validation"]["calibrated_periods"] > 0
    for model in ["baseline", "analogs"]:
        result = report[model]
        assert sum(e["count"] for e in result["events"].values()) == result["n"]
        assert len(result["fan"]["p10"]) == 20
        assert result["calibrated_day20"][0] <= result["fan"]["p10"][-1]
        assert result["calibrated_day20"][1] >= result["fan"]["p90"][-1]
    json.dumps(report, allow_nan=False)
    df.iloc[-1] = np.nan
    assert analog.analyze(df)["reason"] == "invalid_query_window"


def test_cli_respects_end_and_rejects_flagged_query(tmp_path, capsys):
    db = tmp_path / "bars.duckdb"
    bars = {s: demo_daily_bars(s, date(2016, 1, 1), date(2022, 12, 31)) for s in ["SPY.US", "AAPL.US"]}
    bars["SPY.US"] = bars["SPY.US"].drop(index=150)
    with BarStore(db) as store:
        store.ingest(bars, source="derived", adjust="ratio")
        day = bars["AAPL.US"].trade_date.iloc[-1]
        store.replace_flags(["AAPL.US"], day, day, [("AAPL.US", day, "test", "test")])
    before = db.stat().st_mtime_ns
    args = build_parser().parse_args(["--db", str(db), "analog", "aapl.us", "--end", "2021-12-31"])
    assert args.func(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ok" and result["session"] <= "2021-12-31"
    assert analog.run(db, "AAPL.US")["reason"] == "invalid_query_window"
    assert db.stat().st_mtime_ns == before
