"""SEC 历史分页完整性、时点限制、同口径年度计算。"""
import json
import sqlite3
import zipfile
from contextlib import closing

import pytest

from prism_trader import sec
from prism_trader.fundamentals import annual_factors

CIK = "0000320193"
PAGE = f"CIK{CIK}-submissions-001.json"
CURRENT = "0000320193-25-000079"
PRIOR = "0000320193-24-000123"
OBS = "2026-01-04T08:00:00Z"


def metadata(acc, filed, end):
    return dict(accessionNumber=[acc], form=["10-K"], filingDate=[filed],
                reportDate=[end], acceptanceDateTime=[filed+"T10:00:00Z"],
                primaryDocument=["annual.htm"])


def fixture():
    recent = metadata(CURRENT, "2025-10-31", "2025-09-27")
    old = metadata(PRIOR, "2024-11-01", "2024-09-28")
    index = dict(name=PAGE, filingCount=1, filingFrom="2024-11-01", filingTo="2024-11-01")
    sub = dict(cik=CIK, filings=dict(recent=recent, files=[index]))
    tags = {}
    for period, start, revenue, income in [(recent, "2024-09-29", 416161, 112010),
                                           (old, "2023-10-01", 391035, 93736)]:
        for tag, n in [("SalesRevenueNet", revenue), ("NetIncomeLoss", income),
                       ("NetCashProvidedByUsedInOperatingActivities", 111482),
                       ("Assets", 359241), ("Liabilities", 285508)]:
            row = dict(accn=period["accessionNumber"][0], end=period["reportDate"][0], form="10-K",
                       filed=period["filingDate"][0], val=n*1000000)
            if tag not in sec.INSTANT:
                row["start"] = start
            tags.setdefault(tag, dict(units=dict(USD=[])))["units"]["USD"].append(row)
    return sub, dict(cik=CIK, facts={"us-gaap": tags}), old


def raw(obj):
    return json.dumps(obj).encode()


def load(path, sub, facts, old):
    return sec.ingest(path, CIK, raw(sub), raw(facts), OBS, "offline", {PAGE: raw(old)})


def test_history_coexists_with_existing_batch(tmp_path):
    sub, facts, old = fixture()
    path = tmp_path / "data.sqlite"
    t0 = "2026-01-02T08:00:00Z"
    recent = sec.ingest(path, CIK, raw(sub), raw(facts), t0, "offline")
    result = load(path, sub, facts, old)
    assert result["batch"] != recent["batch"]
    assert result["history_filings"] == 1 and result["unmatched"] == 0
    assert result["legacy_sales"] == 2
    assert not load(path, sub, facts, old)["inserted"]
    with closing(sqlite3.connect(path)) as db:
        assert sec.gzip.decompress(db.execute("select raw from sec_pages").fetchone()[0]) == raw(old)
        assert annual_factors(db, CIK, t0)["years"][0]["net_income_yoy"] is None
        with pytest.raises(ValueError):
            annual_factors(db, CIK, "2025-11-01T12:00:00Z")
        current = annual_factors(db, CIK, OBS, CURRENT, 1)["years"][0]
        assert current["prior_accession"] == PRIOR
        assert current["revenue_yoy"] == pytest.approx(416161/391035-1)
        assert current["net_income_yoy"] == pytest.approx(112010/93736-1)
        assert current["operating_cash_to_net_income"] == pytest.approx(111482/112010)
        assert current["liabilities_to_assets"] == pytest.approx(285508/359241)
        assert sec.report(db, CIK, OBS, PRIOR)["filings"][0]["accession"] == PRIOR


@pytest.mark.parametrize("case", ["missing", "wrong_cik", "path", "count", "date", "overlap", "duplicate"])
def test_bad_history_rejected(tmp_path, case):
    sub, facts, old = fixture()
    index = sub["filings"]["files"][0]
    if case == "missing":
        sub["filings"]["files"] = []
    elif case == "wrong_cik":
        index["name"] = "CIK0000000001-submissions-001.json"
    elif case == "path":
        index["name"] = "../" + PAGE
    elif case == "count":
        index["filingCount"] = 2
    elif case == "date":
        index["filingFrom"] = "2024-01-01"
    elif case == "overlap":
        old["accessionNumber"] = [CURRENT]
    else:
        sub["filings"]["files"].append(index)
    path = tmp_path/"cache.sqlite"
    with pytest.raises(ValueError):
        load(path, sub, facts, old)
    assert not path.exists()


def test_transport_and_offline_files(tmp_path, monkeypatch):
    sub, _, old = fixture()
    monkeypatch.setattr(sec.time, "sleep", lambda _: None)
    urls = []
    monkeypatch.setattr(sec, "request_json", lambda url, agent: urls.append(url) or raw(old))
    pages = sec.history_pages(CIK, raw(sub), agent="Prism example@example.org")
    assert urls == ["https://data.sec.gov/submissions/" + PAGE]
    (tmp_path / PAGE).write_bytes(raw(old))
    assert pages == sec.history_pages(CIK, raw(sub), path=tmp_path/"sub.json")
    path = tmp_path/"submissions.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(PAGE, raw(old))
    assert pages == sec.history_pages(CIK, raw(sub), path=path)


@pytest.mark.parametrize("case", ["loss", "zero_assets", "tag_switch", "short", "gap", "conflict"])
def test_no_spurious_ratios(tmp_path, case):
    sub, facts, old = fixture()
    tags = facts["facts"]["us-gaap"]
    sales = tags["SalesRevenueNet"]["units"]["USD"]
    if case == "loss":
        for row in tags["NetIncomeLoss"]["units"]["USD"]:
            row["val"] = -1
    elif case == "zero_assets":
        tags["Assets"]["units"]["USD"][0]["val"] = 0
    elif case == "tag_switch":
        tags["Revenues"] = dict(units=dict(USD=[sales.pop()]))
    elif case == "short":
        sales[0]["start"] = "2025-06-29"
    elif case == "gap":
        for tag, unit in tags.items():
            if tag not in sec.INSTANT:
                unit["units"]["USD"][0]["start"] = "2024-10-01"
    else:
        tags["Revenues"] = dict(units=dict(USD=[dict(sales[0], val=30)]))
    path = tmp_path / "data.sqlite"
    load(path, sub, facts, old)
    with closing(sqlite3.connect(path)) as db:
        year = annual_factors(db, CIK, OBS)["years"][0]
        if case == "loss":
            assert year["net_income_yoy"] is None and year["operating_cash_to_net_income"] is None
        elif case == "zero_assets":
            assert year["liabilities_to_assets"] is None
        else:
            assert year["revenue_yoy"] is None


def test_reconstruction_respects_acceptance_time(tmp_path):
    from prism_trader import screen

    sub, facts, old = fixture()
    sub["tickers"] = ["AAPL"]
    path = tmp_path / "data.sqlite"
    load(path, sub, facts, old)
    args = path, "AAPL.US", CIK
    before = "2025-10-31T09:59:59Z"
    with pytest.raises(ValueError):
        screen.annual(*args, before)
    assert screen.annual(*args, before, archive_cutoff=OBS)["accession"] == PRIOR
    assert screen.annual(*args, "2025-10-31T10:00:00Z", archive_cutoff=OBS)["accession"] == CURRENT
