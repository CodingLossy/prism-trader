import gzip
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from prism_trader import hk

OBS = "2026-11-19T01:00:00Z"
LINK = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1118/2026111800449_c.pdf"
PUB = "2026-11-17T23:00:00Z"


def fixture():
    data = {}
    for section, tags in hk.FIELDS.items():
        accounts = []
        for tag in tags:
            rows = []
            for year in (2025, 2024):
                stamp = datetime(year, 12, 30, 16, tzinfo=timezone.utc)
                rows.append(dict(year=year, period=f"FY {year}", fp_end=str(int(stamp.timestamp())),
                                 value="100.0000" if tag == "TotalAssets" else "40.0000"))
            accounts.append(dict(field=tag, name=tag+"(HKD)", percent=False, values=rows))
        data[section] = {"indicators": [dict(accounts=accounts)]}
    return dict(symbol="700.HK", financials=data,
                filings=[dict(id="1", url=LINK, title="results", published=PUB)])


def raw(obj):
    return json.dumps(obj).encode()


def test_versions_and_market_time(tmp_path):
    path = tmp_path/"hk.sqlite"
    data = fixture()
    data["filings"].append(dict(id="2", url="https://pub.lbkrs.com/x.pdf", title="test", published=PUB))
    pair = raw(data)
    first = hk.ingest(path, "00700.hk", pair, OBS, "offline")
    assert first["origins"]["hkex_link"] == first["origins"]["mirror"] == 1
    later = "2026-11-20T01:00:00Z"
    assert not hk.ingest(path, "700.HK", pair, later, "offline")["inserted"]
    data["filings"][0]["title"] = "revised"
    assert hk.ingest(path, "700.HK", raw(data), later, "offline")["inserted"]
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ValueError):
            hk.report(db, "700.HK", PUB)
        old = hk.report(db, "700.HK", OBS, official_only=True)
        assert old["filings"][0]["title"] == "results"
        assert len(old["filings"]) == 1
        assert old["years"][0]["end"] == "2025-12-31"
        assert old["years"][0]["liabilities_to_assets"] == "0.4"
        assert hk.report(db, "700.HK", later)["filings"][0]["title"] == "revised"
        assert gzip.decompress(db.execute("SELECT raw FROM hk_snapshots ORDER BY rowid").fetchone()[0]) == pair


@pytest.mark.parametrize("url", [LINK.replace("hkexnews.hk", "hkexnews.hk.example.org"),
    LINK+"?redirect=1", LINK.replace("https:", "http:"), LINK.replace("/1118/", "/1119/"),
    LINK.replace("www1.", "user@www1."), LINK.replace(".pdf", ".txt")])
def test_false_links(url):
    assert hk.classify(url, PUB) == "other"
    assert hk.classify(LINK, OBS) == "date_difference"


@pytest.mark.parametrize("bad", ["mixed", "year", "percent", "negative", "infinite", "duplicate", "issuer",
                                 "time", "naive", "period", "empty"])
def test_bad_input_rejected(tmp_path, bad):
    obj = fixture()
    asset = obj["financials"]["BS"]["indicators"][0]["accounts"][0]
    row = asset["values"][0]
    if bad == "mixed":
        asset["name"] = "assets(USD)"
    elif bad == "year":
        row["fp_end"] = "0"
    elif bad == "percent":
        asset["percent"] = True
    elif bad == "negative":
        row["value"] = "-1"
    elif bad == "infinite":
        row["value"] = "NaN"
    elif bad == "duplicate":
        asset["values"].append(dict(row, value="2"))
    elif bad == "issuer":
        obj["symbol"] = "388.HK"
    elif bad == "time":
        obj["filings"][0]["published"] = "2027-01-01T00:00:00Z"
    elif bad == "naive":
        obj["filings"][0]["published"] = PUB[:-1]
    elif bad == "period":
        row["period"] = "Q1 2025"
    else:
        obj["filings"] = []
    path = tmp_path/"hk.sqlite"
    with pytest.raises(ValueError):
        hk.ingest(path, "700.HK", raw(obj), OBS, "offline")
    assert not path.exists()


def test_comparison():
    obj = fixture()
    obj["financials"]["BS"]["indicators"][0]["accounts"][0]["values"][1]["value"] = "--"
    _, years = hk.normalize("700.HK", raw(obj), OBS)
    assert years["2024-12-31"]["missing"] == ["TotalAssets"]
    snap = dict(symbol="700.HK", batch="a", years=[dict(end=k, **v) for k, v in years.items()])
    ref = dict(symbol="700.HK", end="2025-12-31", currency="HKD", scale=1, TotalAssets=100,
               TotalLiability=40, source=LINK)

    def compare(**changes):
        return hk.compare(snap, {"statements": [ref | changes]})["checks"][0]["status"]

    assert compare() == "amounts_match"
    assert compare(currency="CNY", scale=1000) == "ratio_only"
    assert compare(currency="CNY", TotalAssets=90) == "mismatch"
    assert compare(scale=1000) == "mismatch"
    assert compare(end="2024-12-31") == "missing"
    with pytest.raises(ValueError):
        compare(symbol="388.HK")
