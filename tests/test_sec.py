"""小型 SEC 契约样本，金额按苹果 2025 10-K 的百万美元口径换算。"""
import gzip
import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import datetime

import pytest

from prism_trader import sec

CIK = "0000320193"
ACC = "0000320193-25-000079"
OBS = "2026-01-01T01:00:00Z"
ACCEPTED = "2025-10-31T10:01:26Z"


def inputs():
    filings = dict(accessionNumber=[ACC], form=["10-K"], filingDate=["2025-10-31"],
                   reportDate=["2025-09-27"], acceptanceDateTime=[ACCEPTED], primaryDocument=["aapl-20250927.htm"])
    sub = dict(cik=CIK, filings=dict(recent=filings))
    row = dict(accn=ACC, form="10-K", filed="2025-10-31", end="2025-09-27")
    tags = {}
    for tag, val in (("Assets", 359241), ("LiabilitiesAndStockholdersEquity", 359241),
                     ("NetIncomeLoss", 112010)):
        fact = dict(row, val=val*1_000_000)
        if tag in sec.DURATION:
            fact["start"] = "2024-09-29"
        tags[tag] = {"units": {"USD": [fact]}}
    return sub, dict(cik=320193, facts={"us-gaap": tags})


def encode(sub, facts):
    return json.dumps(sub).encode(), json.dumps(facts).encode()


def test_snapshot_cutoff_and_raw(tmp_path):
    path = tmp_path / "sec.sqlite"
    sub, facts = inputs()
    pair = encode(sub, facts)
    assert sec.ingest(path, CIK, *pair, OBS, "offline")["inserted"]
    later = "2026-01-02T01:00:00Z"
    assert not sec.ingest(path, CIK, *pair, later, "offline")["inserted"]
    facts["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"][0]["val"] += 1
    sec.ingest(path, CIK, *encode(sub, facts), later, "offline")
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ValueError):
            sec.report(db, CIK, ACCEPTED)
        old = sec.report(db, CIK, OBS, ACC)["filings"][0]
        assert old["facts"][-1]["usd"] == 112010000000
        assert old["facts"][-1]["start"] == "2024-09-29"
        assert sec.report(db, CIK, later, ACC)["filings"][0]["facts"][-1]["usd"] == 112010000001
        assert gzip.decompress(db.execute("select companyfacts from sec_batches order by rowid").fetchone()[0]) == pair[1]


@pytest.mark.parametrize("case", ["cik", "date", "duplicate", "columns", "form", "unit", "total",
                                  "conflict", "float", "future", "duration", "empty"])
def test_reject_before_storage(tmp_path, case):
    sub, facts = inputs()
    meta = sub["filings"]["recent"]
    tags = facts["facts"]["us-gaap"]
    units = tags["Assets"]["units"]
    row = units["USD"][0]
    if case == "cik":
        facts["cik"] = 1
    elif case == "date":
        row["filed"] = "2025-11-01"
    elif case == "columns":
        meta["form"].append("10-Q")
    elif case == "duplicate":
        for column in meta.values():
            column.extend(column[:])
    elif case == "form":
        row["form"] = "10-K/A"
    elif case == "unit":
        units["EUR"] = units.pop("USD")
    elif case == "total":
        row["val"] -= 1
    elif case == "conflict":
        units["USD"].append(dict(row, val=1))
    elif case == "float":
        row["val"] = 1.25
    elif case == "future":
        meta["acceptanceDateTime"][0] = "2027-01-01T00:00:00Z"
    elif case == "duration":
        tags["NetIncomeLoss"]["units"]["USD"][0].pop("start")
    elif case == "empty":
        tags.clear()
    path = tmp_path / "rejected.sqlite"
    with pytest.raises(ValueError):
        sec.ingest(path, CIK, *encode(sub, facts), OBS, "offline")
    assert not path.exists()


def test_distinct_periods():
    sub, facts = inputs()
    rows = facts["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
    rows += [dict(rows[0], start="2025-06-29", val=15), dict(rows[0], end="2024-09-28"),
             dict(rows[0], accn="0000320193-20-111111")]
    _, values, stats = sec.normalize(CIK, *encode(sub, facts), OBS)
    assert stats == {"filings": 1, "facts": 4, "balance_checks": 1, "outside_recent": 1}
    assert values[ACC, "NetIncomeLoss", "2025-06-29"] == 15


def test_crosscheck(tmp_path):
    path = tmp_path / "sec.sqlite"
    sec.ingest(path, CIK, *encode(*inputs()), OBS, "offline")
    url = "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm"
    ts = datetime.fromisoformat(ACCEPTED).timestamp()
    entries = [(url, ts), (url.replace("/320193/", "//"), ts+10), (url, None),
               (url.replace("www.sec.gov", "example.org"), ts), (url.replace("079/", "078/"), ts)]
    with closing(sqlite3.connect(path)) as db:
        result = sec.crosscheck(db, CIK, OBS, entries)
    assert result["matched_time"] == 1
    assert [i["status"] for i in result["issues"]] == [
        "time_difference", "unknown_time", "unknown_url", "not_in_snapshot"]
    assert result["issues"][0]["source_minus_sec_seconds"] == 10


def test_member_only(tmp_path):
    path = tmp_path / "submissions.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("CIK0000320193.json", b'{"cik":320193}')
    assert sec.offline(path, 320193) == b'{"cik":320193}'
    with pytest.raises(ValueError):
        sec.cik_number("../secret")
    with pytest.raises(ValueError):
        sec.utc("2025-10-31T12:00:00")
    with pytest.raises(ValueError):
        sec._parse(b'{"cik":1,"cik":2}')
    with pytest.raises(ValueError):
        sec.download(320193, "no email")
