import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from prism_trader.cli import build_parser
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research.journal_review import read_backup, review, run


def ms(iso):
    return pd.Timestamp(iso, tz="UTC").value // 1_000_000


def entry(**changes):
    return dict({"symbol": "ABC.US", "at": ms("2023-01-03 14:29"), "thesis": "SECRET",
                 "counter": "private text", "review": None}, **changes)


def save(tmp_path, rows):
    path = tmp_path / "prism-journal-backup.json"
    path.write_text(json.dumps(dict(schema="prism.journal.backup.v1", entries=rows)), encoding="utf8")
    return path


def frames():
    dates = pd.bdate_range("2023-01-02", periods=30).date
    stock = pd.DataFrame(dict(open=100., close=102., high=105., low=99.), index=dates)
    bench = pd.DataFrame(dict(open=100., close=101., high=102., low=99.), index=dates)
    return {"ABC.US": stock, "SPY.US": bench}


def test_default_output_preserves_privacy_and_counts_overlap(tmp_path):
    now = ms("2023-03-01")
    rows = read_backup(save(tmp_path, [
        entry(at=ms("2023-01-03 14:30")), entry(),
        entry(at=ms("2023-01-05"), review=dict(at=now, outcome="反驳", evidence="sensitive")),
    ]), now)
    report = review(rows, frames(), now)
    assert report["reviewed"] == 1 and report["outcomes"]["反驳"] == 1
    assert report["due20"] == [1, 2]
    windows = report["markets"]["US"]["windows"]
    assert windows["20"] == dict(counts={"settled": 3}, nonoverlapping=1, median_excess=None)
    assert windows["1"]["nonoverlapping"] == 3
    for text in ["ABC.US", "SECRET", "private text", "sensitive"]:
        assert text not in json.dumps(report)
    details = review(rows, frames(), now, True)["entries"]
    first, at_open = [r["windows"]["1"] for r in details[:2]]
    assert first["first"] == "2023-01-03" and at_open["first"] == "2023-01-04"
    assert first["excess"] == pytest.approx(.01)
    assert first["high_from_open"] == pytest.approx(.05)
    assert first["low_from_open"] == pytest.approx(-.01)
    assert "SECRET" not in json.dumps(details)


def test_gap_and_right_censoring(tmp_path):
    now = ms("2023-03-01")
    rows = read_backup(save(tmp_path, [entry(), entry(at=ms("2023-02-08")),
                                        entry(at=ms("2022-12-01"))]), now)
    prices = frames()
    prices["SPY.US"].iloc[4] = np.nan
    result = review(rows, prices, now)
    assert not result["due20"]
    assert result["markets"]["US"]["windows"]["5"]["counts"] == {
        "outside_history": 1, "gap": 1, "pending": 1}
    prices["ABC.US"] = prices["ABC.US"].iloc[:0]
    assert review(rows, prices, now)["markets"]["US"]["windows"]["1"]["counts"] == {"missing_prices": 3}


@pytest.mark.parametrize("entries", [
    [entry(), entry()], [entry(at=True)], [entry(at=ms("2028-01-01"))], [entry(thesis="  ")],
    [entry(symbol="ABC")], [entry(review=dict(at=1, outcome="支持", evidence="secret"))],
])
def test_invalid_backup_fails_without_echoing_text(tmp_path, entries):
    with pytest.raises(ValueError) as exc:
        read_backup(save(tmp_path, entries), ms("2025-01-01"))
    assert "SECRET" not in str(exc.value)


def test_empty_backup_does_not_open_db(tmp_path):
    db = tmp_path / "nonexistent.duckdb"
    assert run(db, save(tmp_path, []))["total"] == 0
    assert not db.exists()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_real_mobile_export_cli_and_flag(tmp_path, capsys):
    script = """
    const j = require('./mobile/app/journal');
    const row = j.createEntry({symbol:'ABC.US', thesis:'SECRET', counter:'private'}, Date.UTC(2023,0,3));
    process.stdout.write(j.exportBackup([row]));
    """
    data = subprocess.check_output([shutil.which("node"), "-e", script],
                                   cwd=Path(__file__).resolve().parents[1], timeout=10)
    path = tmp_path / "prism-journal-backup.json"
    path.write_bytes(data)
    db = tmp_path / "db.duckdb"
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2022, 12, 1), date(2023, 3, 1)) for s in ["SPY.US", "ABC.US"]}
        store.ingest(bars, source="derived", adjust="ratio")
        day = date(2023, 1, 3)
        store.replace_flags(["SPY.US"], day, day, [("SPY.US", day, "flag", "test")])
    before = db.stat().st_mtime_ns
    args = build_parser().parse_args(["--db", str(db), "journal-review", str(path)])
    assert args.func(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["markets"]["US"]["windows"]["20"]["counts"] == {"gap": 1}
    assert path.read_bytes() == data and db.stat().st_mtime_ns == before


def test_behavior_analysis_calibration_timing_and_privacy(tmp_path):
    now = ms("2023-06-01")
    dates = pd.bdate_range("2023-01-02", periods=90).date
    # Stock rallies > 10% in first 25 days, then rises further
    c_stock = np.linspace(100.0, 140.0, 90)
    stock = pd.DataFrame(dict(open=c_stock, close=c_stock * 1.005, high=c_stock * 1.01, low=c_stock * 0.99), index=dates)
    c_bench = np.full(90, 100.0)
    bench = pd.DataFrame(dict(open=c_bench, close=c_bench, high=c_bench * 1.002, low=c_bench * 0.998), index=dates)
    price_frames = {"ABC.US": stock, "DEF.US": stock.copy(), "SPY.US": bench}

    # Entry 1: after 25 sessions (chasing >5% pre-return), reviewed "支持" (aligned since excess > 0)
    t1 = ms(f"{dates[25].isoformat()} 10:00")
    # Entry 2: after 50 sessions, reviewed "反驳" (misaligned since excess > 0)
    t2 = ms(f"{dates[50].isoformat()} 10:00")
    # Entry 3: after 55 sessions on DEF.US, unreviewed
    t3 = ms(f"{dates[55].isoformat()} 10:00")

    rows = read_backup(save(tmp_path, [
        entry(symbol="ABC.US", at=t1, review=dict(at=now, outcome="支持", evidence="private1")),
        entry(symbol="ABC.US", at=t2, review=dict(at=now, outcome="反驳", evidence="private2")),
        entry(symbol="DEF.US", at=t3, review=None),
    ]), now)

    report = review(rows, price_frames, now, details=False, behavior=True)
    # Privacy check: no symbols or free text leaked
    dumped = json.dumps(report)
    for forbidden in ("ABC.US", "DEF.US", "SECRET", "private1", "private2"):
        assert forbidden not in dumped

    beh = report["behavior"]
    assert beh["review_discipline"]["settled20"] == 3
    assert beh["review_discipline"]["reviewed_settled20"] == 2
    assert beh["review_discipline"]["overdue20"] == 1
    assert beh["review_discipline"]["completion_rate"] == pytest.approx(2 / 3)
    assert beh["outcome_calibration"]["evaluated"] == 2
    assert beh["outcome_calibration"]["aligned"] == 1
    assert beh["outcome_calibration"]["alignment_rate"] == pytest.approx(0.5)
    assert beh["entry_timing"]["chasing"]["count"] == 3
    assert beh["concentration"]["unique_symbols"] == 2
    assert beh["concentration"]["top1_share"] == pytest.approx(2 / 3)
    assert beh["concentration"]["hhi"] == pytest.approx((2 / 3) ** 2 + (1 / 3) ** 2)
