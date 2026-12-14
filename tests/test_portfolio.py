import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.portfolio import (
    analyze, attribution, covariances, historical_tail, portfolio_weights, stress,
)


def test_contributions_sum_and_negative_hedge():
    w = np.array([.5, .5])
    result = attribution(np.array([[4., -1.5], [-1.5, 1.]]), w, ['a', 'b'])
    assert result["contribution"] == {'a': 1.25, 'b': -.25}
    assert result["annual_volatility"] == pytest.approx(np.sqrt(.5 * 252))
    assert attribution(np.zeros((2, 2)), w, ['a', 'b'])["contribution"] is None


def test_shrinkage_matches_explicit_outer_products():
    x = np.random.default_rng(4).normal(size=(60, 3)) * [1, 2, 3]
    sample, shrunk, intensity = covariances(x)
    centered = x - x.mean(axis=0)
    target = np.eye(3) * np.trace(sample) / 3
    b = sum(np.linalg.norm(np.outer(r, r)-sample)**2 for r in centered) / len(x)**2
    assert intensity == pytest.approx(min(1., b / np.linalg.norm(sample-target)**2))
    np.testing.assert_allclose(sample, np.cov(x.T, bias=True))
    np.testing.assert_allclose(shrunk, (1-intensity)*sample + intensity*target)
    assert np.linalg.eigvalsh(shrunk).min() >= 0


def test_tail_fractional_mass_and_shocks():
    result = historical_tail([-.1, -.04] + [0.] * 28)
    assert result["var95"] == .04
    assert result["cvar95"] == pytest.approx(.08)
    assert result["worst"] == .1
    assert stress({"A.US": .3, "B.US": .5}, {"B.US": 0., "A.US": -.1})["portfolio_return"] == -.03
    with pytest.raises(ValueError):
        stress({"A.US": .5}, {})


@pytest.mark.parametrize("mapping", [
    {}, {"A.US": -.2}, {"A.US": .7, "B.US": .4}, {"A.US": .2, "700.HK": .2},
    {"A.US": True}, {"A.US": np.inf},
])
def test_invalid_portfolios(mapping):
    with pytest.raises(ValueError):
        portfolio_weights(mapping)


def test_gaps_are_not_filled_and_current_weights_are_fixed():
    x = pd.DataFrame({'A.US': np.arange(1., 122.)}, index=pd.bdate_range('2020-01-01', periods=121))
    x.iloc[-10] = np.nan
    data = analyze(x, {'A.US': .75}, window=60)
    assert data['usable'] == 58
    assert data['cash'] == .25
    assert data['validation']['periods'] == 2
    assert data['worst_scenario']['portfolio_return'] == -data['daily_loss']['worst']
    x.iloc[-1] = np.nan
    assert analyze(x, {'A.US': .75}, window=60)['status'] == 'unavailable'


def test_cli_read_only(tmp_path, capsys):
    db = tmp_path / 'market.duckdb'
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2018, 1, 1), date(2021, 1, 1)) for s in ['SPY.US', 'AAPL.US']}
        store.ingest(bars, source='derived', adjust='ratio')
    before = db.stat().st_mtime_ns
    weights = tmp_path / 'weights.json'
    weights.write_text('{"AAPL.US":0.6,"SPY.US":0.2}')
    scenario = tmp_path / 'scenario.json'
    scenario.write_text('{"SPY.US":-0.1,"AAPL.US":-0.2}')
    args = build_parser().parse_args(['--db', str(db), 'portfolio-risk', '--weights', str(weights),
                                     '--shocks', str(scenario), '--end', '2020-06-30'])
    assert args.func(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['session'] <= '2020-06-30'
    assert data['scenario']['portfolio_return'] == pytest.approx(-.14)
    assert db.stat().st_mtime_ns == before
    weights.write_text('{"AAPL.US":0.3,"AAPL.US":0.1}')
    with pytest.raises(ValueError, match="重复"):
        args.func(args)
