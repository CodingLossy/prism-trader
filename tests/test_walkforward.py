from datetime import date, timedelta

import pytest

from prism_trader import walkforward as wf

POOL = {"1.HK": None, "2.HK": None, "3.HK": None}
BENCH = "2800.HK"
N = 60 + (wf.HOLD+1) * (wf.TRAIN+2)
DAYS = [date(2024, 1, 1) + timedelta(days=i) for i in range(N)]


def sample():
    return {s: [[100, 100+i*step, 1000] for i in range(N)]
            for s, step in zip([*POOL, BENCH], [.1, 0, -.05, 0])}


def run(bars):
    return wf.evaluate(DAYS, bars, POOL, BENCH)


def test_separation():
    data = run(sample())
    assert len(data["warmup"]) == 6
    first, second = data["folds"]
    assert first["trained_through"] < first["signal"] < first["entry"] < first["exit"] < second["signal"]
    assert second["training"] == first["training"][1:] + [first["signal"]]
    assert first["entry"] == DAYS[187].isoformat()
    assert first["exit"] == DAYS[206].isoformat()
    assert first["benchmark"] == 0
    assert first["net"]["momentum_20"] == pytest.approx(.206 - wf.COST)
    assert data["stats"]["momentum_20"]["n"] == 2


def test_future_change_does_not_change_decisions():
    bars = sample()
    before = run(bars)["folds"][0]
    for row in bars["1.HK"][187:]:
        row[1] = 45
    after = run(bars)["folds"][0]
    for key in ("ranking", "picks", "training_excess", "chosen"):
        assert before[key] == after[key]
    assert before["net"] != after["net"]


def test_ties_split_equally():
    bars = sample()
    for rows in bars.values():
        for row in rows:
            row[1] = 100
    bars["1.HK"][206][1] = 130
    first = run(bars)["folds"][0]
    assert first["chosen"] == "equal"
    assert set(first["picks"]["equal"]) == set(POOL)
    assert first["selected"] == pytest.approx(.1 - wf.COST)


def test_financial_cutoff_and_gap_reset(monkeypatch):
    def annual(path, sym, cik, cutoff):
        assert cutoff.endswith("+08:00")
        return dict(observed="2024-07-05T23:00:00+08:00" if sym == "1.HK" else "2023-12-31T12:00:00Z",
                    batch="old", end="2023-12-31", cik=None,
                    amounts=dict(TotalAssets=10, TotalLiability=3, NetProfit=1, NetOperateCashFlow=1))
    monkeypatch.setattr(wf.screen, "annual", annual)
    out = wf.evaluate(DAYS, sample(), POOL, BENCH, "db")
    assert out["status"] == "insufficient_history"
    assert not out["stats"] and len(out["warmup"]) == 2
    assert out["skipped"][0]["unavailable"] == {"1.HK": "snapshot_after_signal"}


def test_complete_financials(monkeypatch):
    def annual(path, sym, cik, cutoff):
        return dict(observed="2024-01-10T12:00:00Z", batch=sym, end="2023-12-31", cik=None,
                    amounts=dict(TotalAssets=10, TotalLiability=3, NetProfit=1, NetOperateCashFlow=1))
    monkeypatch.setattr(wf.screen, "annual", annual)
    out = wf.evaluate(DAYS, sample(), POOL, BENCH, "db")
    assert out["stats"]["profit_assets"]["n"] == 2
    assert out["folds"][0]["batches"]["1.HK"] == "1.HK"


@pytest.mark.parametrize("value", [0, float("inf"), float("nan"), -1])
def test_bad_prices(value):
    bars = sample()
    bars[BENCH][-1][1] = value
    with pytest.raises(ValueError):
        run(bars)


def test_missing_bar_never_shifts():
    bars = sample()
    bars["2.HK"].pop(10)
    with pytest.raises(ValueError):
        run(bars)
    with pytest.raises(ValueError):
        wf.evaluate(DAYS[:-1]+[DAYS[-2]], sample(), POOL, BENCH)
