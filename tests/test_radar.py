import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research import radar


def panel(n=310):
    days = pd.bdate_range("2022-01-01", periods=n)
    x = np.arange(n, dtype=float)
    data = {f"A{i}.US": 500 + x * (1 if i < 6 else -1) for i in range(10)}
    return pd.DataFrame({"SPY.US": 100 + x, **data}, index=days)


def test_trend_breadth_and_reference_exclusion():
    frame = panel()
    report = radar.analyze(frame, "US")
    assert report["status"] == "ok" and report["trend"] == "up"
    assert report["drawdown60"] == 0 and report["percentile_windows"] == 252
    assert report["breadth"] == dict(status="ok", total=10, usable=10, advancing20=.6, above_ma20=.6)
    assert "experimental_hmm" not in report
    frame["SPY.US"] = frame["SPY.US"].values[::-1]
    assert radar.analyze(frame, "US")["trend"] == "down"
    frame["SPY.US"] = 100.
    report = radar.analyze(frame, "US")
    assert report["volatility_percentile"] == .5 and report["trend"] == "mixed"


def test_partial_data_is_not_filled_or_backdated():
    frame = panel()
    frame.iloc[-2, 1:5] = np.nan
    result = radar.analyze(frame, "US")
    assert result["status"] == "partial" and result["trend"] == "up"
    assert result["breadth"] == dict(status="insufficient", total=10, usable=6)
    frame.iloc[-45, 0] = np.nan
    assert radar.analyze(frame, "US")["trend"] is None
    frame.iloc[-1, 0] = np.nan
    assert radar.analyze(frame, "US")["status"] == "unavailable"
    assert radar.analyze(panel(20), "US")["status"] == "unavailable"


def test_filter_is_causal_and_missing_emissions_only_advance_time():
    x = np.array([.001, .00001, .0001, np.nan, .001])
    p = radar._filter(x, .0001, .001)
    np.testing.assert_allclose(p[:3], radar._filter(x[:3], .0001, .001))
    assert p[3] == pytest.approx(.05 + .9 * p[2])
    assert (p >= 0).all() and (p <= 1).all()


def test_volatility_model_and_degenerate_inputs():
    rng = np.random.default_rng(41)
    x = rng.normal(size=505) * np.repeat([.005, .035, .005, .035, .005], 101)
    model = radar.volatility_model(x)
    assert model["low_vol"] < model["forecast_vol20"] < model["high_vol"]
    shock = x.copy()
    shock[-1] = .1
    after = radar.volatility_model(shock)
    assert after["low_vol"] == model["low_vol"] and after["high_vol"] == model["high_vol"]
    assert after["high_probability"] > model["high_probability"]
    assert radar.volatility_model(np.zeros(505)) is None
    assert radar.volatility_model(x[:-1]) is None
    x[30:150] = np.nan
    assert radar.volatility_model(x) is None


def test_validation_does_not_pass_test_data_to_filter(monkeypatch):
    x = np.arange(545, dtype=float) / 10000
    observed = []

    def model(window):
        observed.append(window[-1])
        return {"forecast_vol20": .1}

    monkeypatch.setattr(radar, "volatility_model", model)
    result = radar.compare(x)
    assert observed == [x[504], x[524]]
    assert result["periods"] == 2 and result["hmm_minus_trailing95"] is None
    x[-1] = np.nan
    assert radar.compare(x)["skipped"] == 1


def test_cli_separates_markets_respects_cutoff_and_flags(tmp_path, capsys):
    db = tmp_path / "bars.duckdb"
    symbols = ["SPY.US", "QQQ.US", "AAPL.US", "MSFT.US", "700.HK"]
    pools = tmp_path / "pools.toml"
    pools.write_text('[pools.broad]\nsymbols = ' + json.dumps(symbols))
    bars = {s: demo_daily_bars(s, date(2020, 1, 1), date(2022, 1, 1)) for s in symbols}
    last = bars["SPY.US"].trade_date.iloc[-1]
    with BarStore(db) as store:
        store.ingest(bars, source="derived", adjust="ratio")
        store.replace_flags(["SPY.US"], last, last, [("SPY.US", last, "test", "test")])
    before = db.stat().st_mtime_ns
    args = build_parser().parse_args(["--db", str(db), "--pools-file", str(pools), "radar", "--end", "2021-06-30"])
    assert args.func(args) == 0
    data = json.loads(capsys.readouterr().out)["markets"]
    assert data["US"]["session"] <= "2021-06-30" and data["US"]["breadth"]["total"] == 2
    assert data["HK"]["reason"] == "missing_benchmark"
    args.end = None
    assert args.func(args) == 1
    assert db.stat().st_mtime_ns == before


def test_regime_model_classification_and_validate_output():
    frame = panel(530)
    res = radar.analyze(frame, "US", validate=True)
    assert "regime_model" in res
    rm = res["regime_model"]
    assert rm["label"] in ("bull_calm", "bull_volatile", "transition")
    assert rm["trend_state"] == "bull"

    # Bear volatile check via direct classifier
    bear_v = radar.classify_regime("down", {"status": "ok", "advancing20": 0.2}, -0.15, 0.85, {"high_probability": 0.8})
    assert bear_v["label"] == "bear_volatile"
    assert bear_v["persistence_20d"] is not None and 0.5 < bear_v["persistence_20d"] < 1.0

    insuff = radar.classify_regime(None, {"status": "insufficient"}, None, None, None)
    assert insuff["label"] == "insufficient"
