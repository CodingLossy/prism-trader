"""SEC EDGAR 公开申报与 US-GAAP 财务数据。保留原始响应，失败时拒绝入库。"""
import argparse
import gzip
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

MAX_BYTES = 64 * 1024 * 1024
DURATION = {"RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
            "OperatingIncomeLoss", "NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities"}
INSTANT = {"Assets", "Liabilities", "StockholdersEquity", "LiabilitiesAndStockholdersEquity",
           "CashAndCashEquivalentsAtCarryingValue"}
REPORTS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}


def cik_number(raw):
    if not re.fullmatch(r"[0-9]{1,10}", str(raw)) or not int(raw):
        raise ValueError("invalid CIK")
    return f"{int(raw):010d}"


def utc(raw):
    stamp = datetime.fromisoformat(raw)
    if stamp.tzinfo is None:
        raise ValueError("explicit timezone required")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _unique(pairs):
    data = {}
    for k, v in pairs:
        if k in data:
            raise ValueError("duplicate JSON key")
        data[k] = v
    return data


def _parse(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("empty or oversized file")
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("object required")
    return obj


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request_json(url, agent):
    if not agent or not re.fullmatch(r"[ -~]+", agent) or not re.search(r"\S+@\S+\.\S+", agent):
        raise ValueError("set SEC_USER_AGENT with contact email")
    req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept": "application/json",
                                               "Accept-Encoding": "gzip"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("unexpected SEC response")
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("response too large")
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("response too large")
        return raw


def download(cik, agent):
    cik = cik_number(cik)
    files = []
    for path in ("submissions", "api/xbrl/companyfacts"):
        if files:
            time.sleep(0.5)
        raw = request_json(f"https://data.sec.gov/{path}/CIK{cik}.json", agent)
        if cik_number(_parse(raw)["cik"]) != cik:
            raise ValueError("CIK mismatch")
        files.append(raw)
    return files


def manifest(cik, sub):
    if cik_number(sub["cik"]) != cik_number(cik):
        raise ValueError("CIK mismatch")
    files = {}
    for entry in sub["filings"]["files"]:
        name = entry["name"]
        if not re.fullmatch("CIK" + cik_number(cik) + r"-submissions-[0-9]{3}\.json", name) or name in files:
            raise ValueError("bad history filename")
        files[name] = entry
    return files


def history_pages(cik, submissions, *, agent=None, path=None):
    pages = {}
    for name in manifest(cik, _parse(submissions)):
        if path is None:
            time.sleep(0.5)
            raw = request_json("https://data.sec.gov/submissions/" + name, agent)
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive, archive.open(name) as member:
                raw = member.read(MAX_BYTES + 1)
        else:
            with path.with_name(name).open("rb") as member:
                raw = member.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("history page too large")
        pages[name] = raw
    return pages


def offline(path, cik):
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            with archive.open(f"CIK{cik_number(cik)}.json") as member:
                return member.read(MAX_BYTES + 1)
    with path.open("rb") as file:
        return file.read(MAX_BYTES + 1)


def filings(sub, observed):
    recent = sub["filings"]["recent"]
    fields = ("accessionNumber", "form", "filingDate", "reportDate", "acceptanceDateTime", "primaryDocument")
    columns = [recent[k] for k in fields]
    if not all(isinstance(c, list) and c for c in columns):
        raise ValueError("missing filing columns")
    out = {}
    for acc, form, filed, end, accepted, doc in zip(*columns, strict=True):
        if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", acc) or acc in out:
            raise ValueError("invalid or repeated accession")
        filed = date.fromisoformat(filed)
        accepted = utc(accepted)
        if accepted > observed or not isinstance(form, str) or not form or not isinstance(doc, str):
            raise ValueError("invalid filing metadata")
        if end:
            date.fromisoformat(end)

        if form in REPORTS and (not end or date.fromisoformat(end) > filed):
            raise ValueError("invalid fiscal period")
        out[acc] = (form, filed.isoformat(), end, accepted, doc)
    return out


def normalize(cik, submissions, facts, observed, pages=None):
    cik = cik_number(cik)
    sub, data = _parse(submissions), _parse(facts)
    if any(cik_number(obj["cik"]) != cik for obj in (sub, data)):
        raise ValueError("CIK mismatch")
    headers = filings(sub, utc(observed))
    recent_count = len(headers)
    if pages is not None:
        files = manifest(cik, sub)
        if files.keys() != pages.keys():
            raise ValueError("incomplete history")
        for name, raw in pages.items():
            entry = files[name]
            extra = filings({"filings": {"recent": _parse(raw)}}, utc(observed))
            dates = [row[1] for row in extra.values()]
            if (len(extra) != entry["filingCount"] or min(dates) != entry["filingFrom"]
                    or max(dates) != entry["filingTo"] or headers.keys() & extra.keys()):
                raise ValueError("inconsistent history page")
            headers.update(extra)
    gaap = data["facts"]["us-gaap"]
    values = {}
    outside = other_form = comparison = repeated = 0
    duration = DURATION if pages is None else DURATION | {"SalesRevenueNet"}
    for tag in sorted((INSTANT | duration) & gaap.keys()):
        units = gaap[tag]["units"]
        if not isinstance(units.get("USD"), list):
            raise ValueError("USD facts required")
        for fact in units["USD"]:
            acc = fact["accn"]
            if acc not in headers:
                outside += 1
                continue
            form, filed, end, accepted, _ = headers[acc]
            if form not in REPORTS:
                other_form += 1
                continue
            if (fact["form"], fact["filed"]) != (form, filed):
                raise ValueError("inconsistent filing metadata")
            date.fromisoformat(fact["end"])
            if fact["end"] != end:
                comparison += 1
                continue  # 比较列不是本期值
            start = fact.get("start", "")
            if tag in duration:
                if not start or date.fromisoformat(start) > date.fromisoformat(end):
                    raise ValueError("invalid duration")
            elif start:
                raise ValueError("instant fact with duration")
            val = fact["val"]
            if type(val) is not int or not -(2**63) <= val < 2**63:
                raise ValueError("whole USD required")
            key = acc, tag, start
            repeated += key in values
            if values.setdefault(key, val) != val:
                raise ValueError("conflicting values for one period")
    if not values:
        raise ValueError("no matching current-period US-GAAP facts")
    checks = 0
    for acc in headers:
        assets = values.get((acc, "Assets", ""))
        total = values.get((acc, "LiabilitiesAndStockholdersEquity", ""))
        if assets is not None and total is not None:
            if assets != total:
                raise ValueError("balance sheet totals disagree")
            checks += 1
    stats = dict(filings=len(headers), facts=len(values), balance_checks=checks)
    if pages is None:
        stats["outside_recent"] = outside
    else:
        stats.update(legacy_sales=sum(key[1] == "SalesRevenueNet" for key in values),
                     pages=len(pages), history_filings=len(headers)-recent_count,
                     unmatched=outside, comparison=comparison, other_form=other_form, repeated=repeated)
    return headers, values, stats


SCHEMA = """
CREATE TABLE IF NOT EXISTS sec_batches(
    batch TEXT PRIMARY KEY, cik TEXT NOT NULL, observed TEXT NOT NULL, source TEXT NOT NULL,
    submissions BLOB NOT NULL, companyfacts BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS sec_pages(
    batch TEXT, name TEXT, raw BLOB NOT NULL, PRIMARY KEY(batch,name));
CREATE TABLE IF NOT EXISTS sec_filings(
    batch TEXT, accession TEXT, form TEXT, filed TEXT, period_end TEXT, accepted TEXT, document TEXT,
    PRIMARY KEY(batch,accession));
CREATE TABLE IF NOT EXISTS sec_facts(
    batch TEXT, accession TEXT, tag TEXT, period_start TEXT, usd INTEGER,
    PRIMARY KEY(batch,accession,tag,period_start));
CREATE INDEX IF NOT EXISTS sec_lookup ON sec_batches(cik,observed);
"""


def ingest(path, cik, submissions, facts, observed, source, pages=None):
    cik, observed = cik_number(cik), utc(observed)
    headers, values, result = normalize(cik, submissions, facts, observed, pages)
    hasher = hashlib.sha256(submissions + b"\0" + facts)
    if pages is not None:
        hasher.update(b"\0history-v1")
    for name, raw in sorted((pages or {}).items()):
        hasher.update(b"\0" + name.encode() + b"\0" + hashlib.sha256(raw).digest())
    digest = hasher.hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        cursor = db.execute("INSERT INTO sec_batches VALUES(?,?,?,?,?,?) ON CONFLICT(batch) DO NOTHING",
                            (digest, cik, observed, source, gzip.compress(submissions), gzip.compress(facts)))
        if cursor.rowcount:
            db.executemany("INSERT INTO sec_pages VALUES(?,?,?)",
                           ((digest, name, gzip.compress(raw)) for name, raw in (pages or {}).items()))
            db.executemany("INSERT INTO sec_filings VALUES(?,?,?,?,?,?,?)",
                           ((digest, acc, *row) for acc, row in headers.items()))
            db.executemany("INSERT INTO sec_facts VALUES(?,?,?,?,?)",
                           ((digest, *key, v) for key, v in values.items()))
        else:
            observed = db.execute("SELECT observed FROM sec_batches WHERE batch=?", (digest,)).fetchone()[0]
        return dict(result, batch=digest, cik=cik, observed=observed, inserted=bool(cursor.rowcount))


def snapshot(db, cik, as_of):
    row = db.execute("""SELECT batch,observed,source FROM sec_batches
        WHERE cik=? AND observed<=? ORDER BY observed DESC,rowid DESC LIMIT 1""",
                     (cik_number(cik), utc(as_of))).fetchone()
    if not row:
        raise ValueError("no snapshot observed by this cutoff")
    return row


def report(db, cik, as_of, accession=None, limit=10):
    cik = cik_number(cik)
    batch, observed, source = snapshot(db, cik, as_of)
    sql = """SELECT accession,form,filed,period_end,accepted,document FROM sec_filings
             WHERE batch=? AND accepted<=?"""
    params = [batch, utc(as_of)]
    if accession:
        sql += " AND accession=?"
        params.append(accession)
    result = []
    for acc, form, filed, end, accepted, doc in db.execute(
            sql+" ORDER BY accepted DESC,accession LIMIT ?", (*params, limit)):
        rows = db.execute("""SELECT tag,period_start,usd FROM sec_facts
            WHERE batch=? AND accession=? ORDER BY tag,period_start""", (batch, acc))
        facts = [{"tag": tag, "start": start or None, "end": end, "usd": usd} for tag, start, usd in rows]
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"
        result.append(dict(accession=acc, form=form, filed=filed, period_end=end, accepted=accepted,
                           primary_document=doc, index=url, facts=facts))
    if accession and not result:
        raise ValueError("accession not found in this snapshot")
    return dict(cik=cik, batch=batch, observed=observed, source=source, filings=result)


def crosscheck(db, cik, as_of, entries):
    """以 SEC 受理时间为参照。保留所有差异，不擅自回写来源时间。"""
    from urllib.parse import urlsplit

    batch, _, _ = snapshot(db, cik, as_of)
    expected = {a.replace("-", ""): (a, t) for a, t in db.execute(
        "SELECT accession,accepted FROM sec_filings WHERE batch=?", (batch,))}
    checked, issues = 0, []
    for url, stamp in entries:
        parts = urlsplit(url)
        match = re.search(r"^/archives/edgar/data/[0-9]*/([0-9]{18})/", parts.path, re.I)
        if parts.hostname not in {"www.sec.gov", "sec.gov"} or not match:
            issues.append({"status": "unknown_url"})
            continue
        key = match[1]
        if key not in expected:
            issues.append({"status": "not_in_snapshot", "id": key})
            continue
        acc, accepted = expected[key]
        if stamp is None or not math.isfinite(stamp):
            issues.append({"status": "unknown_time", "accession": acc})
            continue
        delta = stamp - datetime.fromisoformat(accepted).timestamp()
        if delta:
            issues.append(dict(status="time_difference", accession=acc,
                               accepted=accepted, source_minus_sec_seconds=delta))
        else:
            checked += 1
    return dict(matched_time=checked, issues=issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("sync", "report", "check", "factors"))
    parser.add_argument("--cik", required=True)
    parser.add_argument("--db", type=Path, default=Path("data/sec.sqlite"))
    parser.add_argument("--history", action="store_true", help="同步申报清单列出的全部历史分页")
    parser.add_argument("--files", type=Path, nargs=2, metavar=("SUBMISSIONS", "COMPANYFACTS"))
    parser.add_argument("--as-of", help="带时区的本地采集截止时间")
    parser.add_argument("--accession")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--event-db", type=Path)
    parser.add_argument("--symbol", type=str.upper)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("limit must be positive")
    if args.history and args.command != "sync":
        parser.error("--history requires sync")
    if args.command != "sync" and args.files:
        parser.error("--files requires sync")
    if args.command == "sync" and args.as_of:
        parser.error("cannot backdate ingestion")
    if args.command == "check" and not (args.event_db and args.symbol):
        parser.error("check requires --event-db and --symbol")
    try:
        cik = cik_number(args.cik)
        if args.command == "sync":
            if args.files:
                pair = [offline(p, cik) for p in args.files]
                source = "offline"
            else:
                agent = os.environ.get("SEC_USER_AGENT")
                if not agent:
                    parser.error("set SEC_USER_AGENT with a project name and contact email")
                pair = download(cik, agent)
                source = "data.sec.gov"
            pages = None
            if args.history:
                if args.files:
                    pages = history_pages(cik, pair[0], path=args.files[0])
                else:
                    pages = history_pages(cik, pair[0], agent=agent)
            result = ingest(args.db, cik, *pair, datetime.now(timezone.utc).isoformat(), source, pages)
        else:
            cutoff = args.as_of or datetime.now(timezone.utc).isoformat()
            with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro", uri=True)) as db:
                if args.command == "factors":
                    from prism_trader.fundamentals import annual_factors
                    result = annual_factors(db, cik, cutoff, args.accession, args.limit)
                elif args.command == "report":
                    result = report(db, cik, cutoff, args.accession, args.limit)
                else:
                    with closing(sqlite3.connect(args.event_db.resolve().as_uri()+"?mode=ro", uri=True)) as archive:
                        entries = archive.execute("""SELECT url,published FROM observations
                            WHERE channel='longbridge' AND symbol=? AND first_seen<=?
                            ORDER BY first_seen DESC,event_id LIMIT ?""",
                            (args.symbol, datetime.fromisoformat(utc(cutoff)).timestamp(), args.limit))
                        result = crosscheck(db, cik, cutoff, entries)
        print(json.dumps(result, allow_nan=False))
        return int(args.command == "check" and (bool(result["issues"]) or not result["matched_time"]))
    except urllib.error.HTTPError as exc:
        parser.exit(1, f"SEC HTTP {exc.code}. Check contact and access policy before retrying.\n")
    except (KeyError, TypeError, ValueError, OSError, OverflowError, sqlite3.Error, zipfile.BadZipFile) as exc:
        parser.exit(1, f"SEC input or storage error ({type(exc).__name__}). Check CIK, files and cutoff.\n")


if __name__ == "__main__":
    raise SystemExit(main())
