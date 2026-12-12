from datetime import date, datetime, timedelta, timezone

import pytest

from prism_trader import screen as s

DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(61)]
TODAY = DAYS[-1] + timedelta(days=1)
INFO = dict(end="2025-12-31", cik=None, amounts=dict(
    TotalAssets="100", TotalLiability="30", NetProfit="-5", NetOperateCashFlow="12"))
BARS = {d: (100+i, 1) for i, d in enumerate(DAYS)}


def test_universe():
    assert s.universe(b'{"1.HK":null,"A.US":"1"}') == {"1.HK": None, "A.US": "0000000001"}


@pytest.mark.parametrize("raw", [b'{}', b'{"01.HK":null}', b'{"A.US":1,"B.US":"01"}',
                                 b'{"1.HK":null,"1.HK":null}', b'{"1.HK":"01"}'])
def test_identity(raw):
    with pytest.raises(ValueError):
        s.universe(raw)


def test_periods():
    row = s.factors(INFO, BARS, DAYS, TODAY, "1.HK", [])
    assert row["momentum_20"] == pytest.approx(160/140-1)
    assert row["momentum_60"] == pytest.approx(.6)
    assert row["profit_assets"] == -.05
    assert row["cashflow_assets"] == .12
    assert row["liabilities_assets"] == .3


@pytest.mark.parametrize("bad", [(0, 1), (100, 0), (float("inf"), 1), (float("nan"), 1), (200, 1)])
def test_invalid_bar(bad):
    with pytest.raises(ValueError):
        s.factors(INFO, {**BARS, DAYS[0]: bad}, DAYS, TODAY, "1.HK", [])


def test_gaps_and_cutoffs():
    with pytest.raises(ValueError):
        s.factors(INFO, BARS, DAYS, DAYS[-1], "1.HK", [])
    with pytest.raises(ValueError):
        s.factors(INFO, BARS, DAYS[1:], TODAY, "1.HK", [])
    with pytest.raises(ValueError):
        s.factors(dict(INFO, end="2021-01-01"), BARS, DAYS, TODAY, "1.HK", [])


def test_confirmation():
    audit = []
    s.check_moves("A.US", DAYS, [.31], audit, lambda *_: {DAYS[0]: 100, DAYS[1]: 131.1})
    assert audit[0]["confirmed"]
    for ref in [None, lambda *_: {}, lambda *_: {DAYS[0]: 100, DAYS[1]: 130}]:
        with pytest.raises(ValueError):
            s.check_moves("A.US", DAYS, [.31], [], ref)


def test_average_ranks():
    rows = {sym: {k: i*v for k, v in s.DIRECTION.items()} for i, sym in enumerate("ABC")}
    assert s.rank({"A": rows["A"]}) == []
    assert [r["score"] for r in s.rank(rows)] == [100, 50, 0]
    rows["A"] = rows["B"]
    assert [r["score"] for r in s.rank(rows)] == [100, 25, 25]
    assert s.rank(rows) == s.rank(dict(reversed(rows.items())))


def test_partial_coverage(monkeypatch):
    def annual(path, sym, cik, cutoff):
        if sym == "3.HK":
            raise ValueError("missing_annual")
        return INFO
    monkeypatch.setattr(s, "annual", annual)
    monkeypatch.setattr(s, "prices", lambda *_: BARS)
    monkeypatch.setattr(s, "sessions", lambda *_: DAYS)
    group = s.screen({"1.HK": None, "2.HK": None, "3.HK": None}, None, {"HK": None},
                     datetime(2026, 3, 4, tzinfo=timezone.utc))["markets"]["HK"]
    assert group["status"] == "insufficient_peers" and not group["ranking"]
    assert group["excluded"] == {"3.HK": "missing_annual"}
