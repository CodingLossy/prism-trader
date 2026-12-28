import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.portfolio import (
    analyze, attribution, compare_portfolios, covariances, historical_stress,
    historical_tail, portfolio_weights, stress,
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


def test_historical_stress_rolling_episodes_and_recovery():
    dates = pd.bdate_range('2020-01-01', periods=40)
    # Asset A drops 10% for 5 days starting at index 10, then recovers quickly
    a = np.full(40, 100.0)
    for i in range(10, 15):
        a[i] = a[i - 1] * 0.95
    for i in range(15, 25):
        a[i] = a[i - 1] * 1.05
    a[25:] = a[24]
    b = np.full(40, 100.0)
    prices = pd.DataFrame({'A.US': a, 'B.US': b}, index=dates)
    res = historical_stress(
        prices,
        {'A.US': 0.5, 'B.US': 0.5},
        windows=(5, 20),
        episodes=[
            {'name': 'drop_week', 'start': str(dates[10].date()), 'end': str(dates[14].date())},
            {'name': 'missing_future', 'start': '2025-01-01', 'end': '2025-01-10'},
        ],
    )
    assert res['status'] == 'ok'
    w5 = res['rolling_worst']['5']
    assert w5['status'] == 'ok'
    assert w5['start'] == str(dates[10].date())
    assert w5['end'] == str(dates[14].date())
    assert w5['cumulative_return'] < -0.10
    assert w5['asset_contributions']['B.US'] == pytest.approx(0.0)
    assert w5['asset_contributions']['A.US'] < -0.10
    assert w5['recovery_sessions'] is not None and w5['recovery_sessions'] > 0
    assert res['episodes'][0]['status'] == 'ok'
    assert res['episodes'][0]['cumulative_return'] == pytest.approx(w5['cumulative_return'])
    assert res['episodes'][1]['status'] == 'unavailable'

    # A gap inside the drop week disqualifies that window from contiguous stress
    prices.iloc[12, 0] = np.nan
    gapped = historical_stress(
        prices,
        {'A.US': 0.5, 'B.US': 0.5},
        windows=(5,),
        episodes=[{'name': 'drop_week', 'start': str(dates[10].date()), 'end': str(dates[14].date())}],
    )
    assert gapped['episodes'][0]['status'] == 'unavailable'


def test_compare_portfolios_alignment_correlations_and_deltas():
    rng = np.random.default_rng(7)
    dates = pd.bdate_range('2020-01-01', periods=100)
    ret_a = rng.normal(0.0005, 0.02, size=99)
    ret_b = 0.2 * ret_a + rng.normal(0.0002, 0.005, size=99)
    prices = pd.DataFrame(
        {
            'A.US': np.concatenate(([100.0], 100.0 * np.cumprod(1 + ret_a))),
            'B.US': np.concatenate(([100.0], 100.0 * np.cumprod(1 + ret_b))),
        },
        index=dates,
    )
    portfolios = {
        'aggressive': {'A.US': 0.9, 'B.US': 0.1},
        'balanced': {'A.US': 0.5, 'B.US': 0.5},
        'defensive': {'A.US': 0.1, 'B.US': 0.5},
    }
    res = compare_portfolios(prices, portfolios, window=60, shocks={'A.US': -0.2, 'B.US': -0.05})
    assert res['status'] == 'ok'
    assert res['baseline'] == 'aggressive'
    assert len(res['portfolio_correlations']) == 3
    assert res['deltas_vs_baseline']['defensive']['annual_volatility_diff'] < 0
    assert res['deltas_vs_baseline']['defensive']['scenario_return_diff'] > 0
    assert res['portfolios']['defensive']['cash'] == pytest.approx(0.4)

    with pytest.raises(ValueError, match="同一市场"):
        compare_portfolios(prices, {'us': {'A.US': 0.5}, 'hk': {'700.HK': 0.5}}, window=60)


def test_cli_stress_and_compare_read_only(tmp_path, capsys):
    db = tmp_path / 'market.duckdb'
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2019, 1, 1), date(2021, 1, 1)) for s in ['SPY.US', 'AAPL.US', 'MSFT.US']}
        store.ingest(bars, source='derived', adjust='ratio')
    before = db.stat().st_mtime_ns

    weights = tmp_path / 'w.json'
    weights.write_text('{"AAPL.US":0.5,"MSFT.US":0.5}')
    episodes = tmp_path / 'ep.json'
    episodes.write_text('[{"name":"q1_2020","start":"2020-02-01","end":"2020-03-31"}]')
    args = build_parser().parse_args([
        '--db', str(db), 'portfolio-stress', '--weights', str(weights),
        '--windows', '5,20', '--episodes', str(episodes), '--end', '2020-12-31',
    ])
    assert args.func(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['schema'] == 'prism.portfolio.stress.v1'
    assert out['rolling_worst']['5']['status'] == 'ok'
    assert out['episodes'][0]['status'] == 'ok'

    portfolios = tmp_path / 'p.json'
    portfolios.write_text('{"tech":{"AAPL.US":0.6,"MSFT.US":0.4},"market":{"SPY.US":1.0}}')
    args = build_parser().parse_args([
        '--db', str(db), 'portfolio-compare', '--portfolios', str(portfolios),
        '--window', '60', '--end', '2020-12-31',
    ])
    assert args.func(args) == 0
    cmp_out = json.loads(capsys.readouterr().out)
    assert cmp_out['schema'] == 'prism.portfolio.compare.v1'
    assert cmp_out['status'] == 'ok'
    assert 'market' in cmp_out['deltas_vs_baseline']
    assert db.stat().st_mtime_ns == before
