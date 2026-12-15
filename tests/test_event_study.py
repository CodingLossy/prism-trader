import json
import sqlite3
from datetime import date, datetime, timezone

import numpy as np
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.event_study import filings, observations, statistics, study
from prism_trader.watch.events import archive_batches


def panel(n=360):
    """Two identical assets. Each shock affects the first open-to-close return only."""
    days = np.arange(n)
    price = 100 + np.sin(days/3)
    close = price * (1 + .01*np.cos(days))
    return np.column_stack([price, price]), np.column_stack([close, close]), days * 1000


def test_exact_open_is_excluded_and_intraday_alpha_is_recovered():
    op, cl, times = panel()
    entries = np.arange(150, 310, 30)
    op[entries, 0] = cl[entries, 0] / (cl[entries, 1]/op[entries, 1] + .025)
    records = [(times[i-1], "sample") for i in entries]
    result = study(records, op, cl, times)["sample"]["windows"]["1"]
    # Past shocks can affect later fits. The unadjusted benchmark spread is exact.
    assert result["n"] == len(entries) and result["median_car"] > .02
    assert result["mean_market_adjusted"] == pytest.approx(.025)
    assert result["mean_car95"] is None


def test_returns_include_overnight_moves_after_first_session():
    op, cl, times = panel(1100)
    entries = np.arange(150, 1000, 160)
    for i in entries:
        cl[i+1:, 0] *= 1.04
        op[i+1:, 0] *= 1.04
    rows = [(times[i] - 1, "a") for i in entries]
    result = study(rows, op, cl, times)["a"]["windows"]
    assert result["1"]["mean_car"] == pytest.approx(0)
    assert result["5"]["mean_car"] == pytest.approx(
        np.mean(.04 * cl[entries+1, 1] / cl[entries, 1]))
    assert result["20"]["mean_car"] == pytest.approx(result["5"]["mean_car"])


def test_no_overlap_or_short_pending_and_gap_leakage():
    op, cl, times = panel()
    cl[154, 0] = np.nan
    rows = [(times[i]-1, "a") for i in (10, 150, 150, 152, 359)]
    windows = study(rows, op, cl, times)["a"]["windows"]
    assert windows["1"] == dict(status="insufficient", n=3, excluded={"short_history": 1, "overlap": 1})
    assert windows["5"]["excluded"] == dict(short_history=1, overlap=2, price_gap=1, pending=1)
    assert "mean_car" not in windows["5"]
    for stats in windows.values():
        assert sum(stats["excluded"].values()) + stats["n"] == len(rows)
    cl[:, 1] = op[:, 1]
    assert study(rows, op, cl, times)["a"]["windows"]["1"]["excluded"]["insufficient_fit"] == 3


def test_bootstrap_and_sample_floor():
    assert statistics([(.01, 0)]*4) == {"status": "insufficient", "n": 4}
    assert statistics([(.01, 0)]*15)["mean_car95"] == pytest.approx([.01, .01])


def test_first_seen_filter_and_dedup(tmp_path):
    path = tmp_path / "observations.sqlite"
    archive_batches(path, [], {})
    now = datetime(2025, 1, 1, tzinfo=timezone.utc)
    t = now.timestamp()
    with sqlite3.connect(path) as db:
        for i, (seen, published) in enumerate([(t-50,t-950), (t-30,t-60), (t-20,t-921),
                                                (t-10,None), (t,t+1), (t+1,t)]):
            db.execute("""INSERT INTO observations(event_id,channel,symbol,category,title,published,first_seen)
                        VALUES(?, 'example','ABC.US','官方公告','10-Q - test',?,?)""", (str(i),published,seen))
    db.close()
    rows, excluded = observations(path, 'ABC.US', now)
    assert rows == [(t-50, '业绩/销量')]
    assert excluded == {'duplicate': 1, 'delayed': 1, 'unknown': 2}


def test_sec_only_official_deduplicated_and_read_only(tmp_path, capsys):
    path = tmp_path / "sec.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE sec_batches(batch, cik, source, observed);
            CREATE TABLE sec_filings(batch, accession, form, accepted);
            INSERT INTO sec_batches VALUES (1,'0000000001','data.sec.gov','2023-01-01T00:00:00+00:00'),
                (2,'0000000001','offline','2023-01-01T00:00:00+00:00'),
                (3,'0000000001','data.sec.gov','2099-01-01T00:00:00+00:00');
        """)
        for batch, key, form in [(1,'x','10-Q'),(1,'x','10-Q'),(2,'y','10-Q'),(3,'z','10-Q'),(1,'w','8-K')]:
            db.execute("INSERT INTO sec_filings VALUES(?,?,?,?)", (batch,key,form,"2021-01-02T20:00:00+00:00"))
    db.close()
    before = path.read_bytes()
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert len(filings(path, "1", "10-Q", now)) == 1
    bars = tmp_path / "market.duckdb"
    with BarStore(bars) as store:
        store.ingest({s: demo_daily_bars(s, date(2019,1,1), date(2022,1,1)) for s in ["ABC.US","SPY.US"]},
                     source="derived", adjust="ratio")
    mapping = tmp_path / "map.json"
    mapping.write_text('{"ABC.US":"1"}')
    args = build_parser().parse_args(["--db", str(bars), "event-study", "ABC.US", "--form", "10-Q",
                                      "--mapping", str(mapping)])
    assert args.func(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["source"] == "sec_accepted_retrospective"
    assert result["groups"]["10-Q"]["windows"]["20"]["n"] == 1
    assert path.read_bytes() == before
