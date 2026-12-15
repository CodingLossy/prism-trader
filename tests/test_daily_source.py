import json
import sys
from datetime import date

import pandas as pd
import pytest

from prism_trader import mobile_api, mobile_study
from prism_trader.cli import build_parser
from prism_trader.data.daily import DailySource, daily_source
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research import analog, event_study, journal_review, portfolio, radar


def sample(*names, start=date(2023, 1, 2), end=date(2023, 1, 6)):
    return pd.concat([demo_daily_bars(s, start, end).assign(symbol=s, source="fixture", adjust="ratio")
                      for s in names], ignore_index=True)


@pytest.mark.parametrize("kind", ["csv", "parquet"])
def test_file_cutoffs_and_no_write(tmp_path, kind, capsys):
    path = tmp_path / ("bars." + kind)
    data = sample("SPY.US", "2800.HK").iloc[::-1]
    getattr(data, "to_" + kind)(path, index=False)
    before = path.read_bytes()
    daily = daily_source(path)
    names = ["SPY.US", "2800.HK", "ABC.US"]
    frames, _, meta = daily.load(None, names, as_of=pd.Timestamp("2023-01-05T10:00Z"))
    assert [len(frames[s]) for s in names] == [3, 4, 0]
    assert meta["available"] == 2 and meta["requested"] == 3 and meta["flagged"] is None
    assert meta["missing_vs_market_union"] == 3
    frames["SPY.US"].iloc[0, 0] = -1
    again, _, _ = daily.load(None, names, as_of=pd.Timestamp("2023-01-07T00:00Z"), end=date(2023, 1, 3))
    assert len(again["SPY.US"]) == 2 and again["SPY.US"].iloc[0, 0] > 0
    args = build_parser().parse_args(["daily-check", "--daily-file", str(path)])
    assert args.func(args) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == 10
    assert path.read_bytes() == before


@pytest.mark.parametrize("col,value", [
    ("adjust", "forward"), ("source", "other"), ("open", "inf"), ("high", 0),
    ("volume", -1), ("trade_date", "2023-01-07"), ("trade_date", "2023-01-03"),
    ("symbol", "INVALID"), ("close", "NaN"),
])
def test_bad_file_rejected_as_a_whole(tmp_path, col, value):
    data = sample("ABC.US").astype(object)
    data.loc[0, col] = value
    path = tmp_path / "bad.csv"
    data.to_csv(path, index=False)
    with pytest.raises(ValueError):
        daily_source(path)


def test_basis_never_falls_back(tmp_path):
    db = tmp_path / "prices.duckdb"
    bars = sample("SPY.US")
    with BarStore(db) as store:
        store.ingest({"SPY.US": bars}, source="demo", adjust="forward")
    assert radar.run(db, [], ["US"])["markets"]["US"]["reason"] == "missing_benchmark"
    report = radar.run(db, [], ["US"], daily=daily_source(source="demo", adjust="forward"))
    assert report["daily"]["available"] == 1 and report["daily"]["adjust"] == "forward"
    path = tmp_path / "prices.csv"
    for invalid in [bars.assign(adjust="none"), bars.assign(frequency="1m"), bars.drop(columns="adjust"),
                    bars.iloc[:0], pd.concat([bars, bars[["adjust"]]], axis=1)]:
        invalid.to_csv(path, index=False)
        with pytest.raises(ValueError):
            daily_source(path)
    with pytest.raises(ValueError):
        daily_source(path, "derived")
    with pytest.raises(ValueError):
        DailySource(adjust="none")
    sample("ABC.US").to_csv(path, index=False)
    with pytest.raises(ValueError, match="SPY.US"):
        analog.run(db, "ABC.US", daily=daily_source(path))


def test_all_reports_share_local_prices_without_market_db(tmp_path, monkeypatch):
    path = tmp_path / "private.csv"
    db = tmp_path / "market.duckdb"
    sample("SPY.US", "ABC.US", start=date(2019, 1, 1)).to_csv(path, index=False)
    daily = daily_source(path)
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps({"schema": "prism.journal.backup.v1", "entries": [
        dict(symbol="ABC.US", at=1641052800000, thesis="private", counter="test", review=None)]}))
    monkeypatch.setattr(event_study, "observations", lambda *_: ([(1641052800, "news")], {}))
    reports = [analog.run(db, "ABC.US", daily=daily),
               radar.run(db, ["ABC.US"], ["US"], daily=daily),
               portfolio.run(db, {"ABC.US": .5, "SPY.US": .5}, daily=daily),
               event_study.run(db, "ABC.US", daily=daily),
               journal_review.run(db, backup, daily=daily)]
    for report in reports:
        assert report["daily"]["source"] == "fixture" and report["daily"]["available"] == 2
        assert "private" not in json.dumps(report, allow_nan=False)
    assert reports[0]["status"] == reports[2]["status"] == "ok"
    assert reports[3]["source"] == "archive_first_seen"
    assert "ABC.US" not in json.dumps(reports[4])
    study = mobile_study.provider(tmp_path, ["ABC.US"], daily=daily, journal=backup)()
    assert study["stocks"]["ABC.US"]["analog"]["status"] == "ok"
    assert study["daily"] == daily.describe() and study["journal"]["total"] == 1
    assert study["stocks"]["ABC.US"]["analog"]["daily"]["available"] == 2
    assert not db.exists()


def test_offline_file_cli_does_not_include_raw_input(tmp_path, monkeypatch):
    path = tmp_path / "private.parquet"
    sample("SPY.US", "ABC.US").assign(private_note="not for export").to_parquet(path, index=False)
    dest = tmp_path / "report.prism.json"
    monkeypatch.setattr(sys, "argv", ["mobile_api", "--root", str(tmp_path), "--study", "ABC.US",
                                     "--daily-file", str(path), "--export-json", str(dest)])
    mobile_api.main()
    raw = dest.read_text(encoding="utf8")
    assert path.name not in raw and "not for export" not in raw
    study = json.loads(raw)["study"]
    assert study["daily"]["kind"] == "parquet"
    assert study["stocks"]["ABC.US"]["analog"]["daily"]["rows"] == 10
    assert not (tmp_path / "data/market.duckdb").exists()
