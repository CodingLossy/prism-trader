"""长桥港股公告索引、年度财务快照与发行人原文抽查。"""
import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from prism_trader.sec import MAX_BYTES, _parse, utc

HK = timezone(timedelta(hours=8))
FIELDS = {"BS": ("TotalAssets", "TotalLiability"), "IS": ("OperatingRevenue", "NetProfit"),
          "CF": ("NetOperateCashFlow",)}
PDF = re.compile(r"/listedco/listconews/sehk/([0-9]{4})/([0-9]{4})/([0-9]{8})[0-9]+(?:_[ce])?\.pdf", re.I)


def canonical(symbol):
    if not re.fullmatch(r"[0-9]{1,5}\.HK", symbol.upper()) or not int(symbol[:-3]):
        raise ValueError("invalid HK symbol")
    return f"{int(symbol[:-3])}.HK"


def classify(url, published):
    """只检查来源标识，不发起 URL 请求。域名和路径通过不代表正文已验证。"""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.query or parts.fragment or any(ch.isspace() for ch in url):
        return "other"
    if parts.netloc.lower() == "pub.lbkrs.com":
        return "mirror"
    if parts.netloc.lower() not in {"www1.hkexnews.hk", "www.hkexnews.hk"}:
        return "other"
    m = PDF.fullmatch(parts.path)
    if not m or m[1] + m[2] != m[3]:
        return "other"
    if datetime.fromisoformat(published).astimezone(HK).strftime("%Y%m%d") != m[3]:
        return "date_difference"
    return "hkex_link"


def download(symbol):
    from longbridge.openapi import Config, FinancialReportPeriod, FundamentalContext
    from prism_trader.watch.monitor import _open_quote_context
    from prism_trader.watch.notify import load_env_file

    load_env_file(Path(".env"))
    symbol = canonical(symbol)
    context = _open_quote_context()
    rows = context.filings(symbol)
    announcements = []
    for r in rows:
        title = r.file_name or r.title
        for url in r.file_urls:
            announcements.append(dict(id=r.id, title=title, url=url,
                                      published=r.published_at.astimezone(timezone.utc).isoformat()))
    time.sleep(0.5)
    annual = FundamentalContext(Config.from_apikey_env()).financial_report(
        symbol, period=FinancialReportPeriod.Annual)
    return json.dumps(dict(symbol=symbol, filings=announcements, financials=annual.list),
                      ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def money(raw):
    if not re.fullmatch(r"-?[0-9]{1,22}(?:\.[0-9]{1,12})?", str(raw)):
        raise ValueError("invalid amount")
    return Decimal(str(raw))


def normalize(symbol, raw, observed):
    symbol = canonical(symbol)
    obj = _parse(raw)
    if canonical(obj["symbol"]) != symbol:
        raise ValueError("symbol mismatch")
    observed = utc(observed)
    today = datetime.fromisoformat(observed).astimezone(HK).date()
    links = {}
    for item in obj["filings"]:
        when = utc(item["published"])
        key = (item["id"], item["url"])
        if not all(isinstance(v, str) and v.strip() for v in (*key, item["title"])) or when > observed:
            raise ValueError("invalid filing")
        row = (item["title"], when, classify(item["url"], when))
        if links.setdefault(key, row) != row:
            raise ValueError("inconsistent filing")
    if not links:
        raise ValueError("no filing links")
    annual = {}
    seen = {}
    for section, fields in FIELDS.items():
        for group in obj["financials"][section]["indicators"]:
            for account in group["accounts"]:
                tag = account["field"]
                if tag not in fields:
                    continue
                unit = re.search(r"\(([A-Z]{3})\)", account["name"])
                if not unit or account["percent"] is not False or unit[1] not in {"HKD", "USD", "CNY", "RMB"}:
                    raise ValueError("unknown unit")
                for value in account["values"]:
                    year = value["year"]
                    if type(year) is not int or value["period"] != f"FY {year}":
                        raise ValueError("non-annual row")
                    stamp = datetime.fromtimestamp(int(value["fp_end"]), HK)
                    if stamp.date() > today or abs(stamp.year - year) > 1:
                        raise ValueError("invalid period end")
                    end = stamp.date().isoformat()
                    if seen.setdefault(year, end) != end:
                        raise ValueError("inconsistent fiscal end")
                    currency = "CNY" if unit[1] == "RMB" else unit[1]
                    row = annual.setdefault(end, {"year": year, "currency": currency, "amounts": {}})
                    if row["currency"] != currency or row["year"] != year:
                        raise ValueError("mixed currency or fiscal year")
                    if value["value"] in (None, "", "-", "--"):
                        continue
                    amount = money(value["value"])
                    if (tag == "TotalAssets" and amount <= 0) or (tag == "TotalLiability" and amount < 0):
                        raise ValueError("invalid balance")
                    if row["amounts"].setdefault(tag, amount) != amount:
                        raise ValueError("conflicting amount")
    required = {t for fields in FIELDS.values() for t in fields}
    if not any(required == row["amounts"].keys() for row in annual.values()):
        raise ValueError("no complete year")
    for row in annual.values():
        a = row["amounts"].get("TotalAssets")
        b = row["amounts"].get("TotalLiability")
        row["liabilities_to_assets"] = str(b/a) if a and b is not None else None
        row["missing"] = sorted(required - row["amounts"].keys())
        row["amounts"] = {k: str(v) for k, v in row["amounts"].items()}
    return links, annual


def ingest(path, symbol, raw, observed, source):
    symbol, observed = canonical(symbol), utc(observed)
    links, annual = normalize(symbol, raw, observed)
    batch = hashlib.sha256(raw).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS hk_snapshots(
              batch TEXT PRIMARY KEY, symbol TEXT, observed TEXT, source TEXT, raw BLOB);
            CREATE INDEX IF NOT EXISTS hk_date ON hk_snapshots(symbol, observed);
            CREATE TABLE IF NOT EXISTS hk_documents(
              batch TEXT, provider_id TEXT, url TEXT, title TEXT, published TEXT, origin TEXT,
              PRIMARY KEY(batch,provider_id,url));
            CREATE TABLE IF NOT EXISTS hk_annual(
              batch TEXT, period_end TEXT, details TEXT, PRIMARY KEY(batch,period_end));""")
        added = db.execute("INSERT INTO hk_snapshots VALUES(?,?,?,?,?) ON CONFLICT(batch) DO NOTHING",
                           (batch, symbol, observed, source, gzip.compress(raw))).rowcount
        if added:
            db.executemany("INSERT INTO hk_documents VALUES(?,?,?,?,?,?)",
                           ((batch, *key, *data) for key, data in links.items()))
            db.executemany("INSERT INTO hk_annual VALUES(?,?,?)",
                           ((batch, end, json.dumps(row)) for end, row in annual.items()))
        else:
            observed = db.execute("SELECT observed FROM hk_snapshots WHERE batch=?", (batch,)).fetchone()[0]
    return dict(batch=batch, observed=observed, symbol=symbol, inserted=bool(added), years=len(annual),
                partial=sum(bool(v["missing"]) for v in annual.values()), links=len(links),
                origins={kind: sum(v[2] == kind for v in links.values())
                         for kind in ("hkex_link", "mirror", "date_difference", "other")})


def report(db, symbol, cutoff, limit=10, official_only=False):
    symbol = canonical(symbol)
    header = db.execute("""SELECT batch,observed,source FROM hk_snapshots WHERE symbol=? AND observed<=?
        ORDER BY observed DESC,rowid DESC LIMIT 1""", (symbol, utc(cutoff))).fetchone()
    if not header:
        raise ValueError("no observed snapshot")
    batch, observed, source = header
    years = [dict(end=end, **json.loads(data)) for end, data in db.execute(
        "SELECT period_end,details FROM hk_annual WHERE batch=? ORDER BY period_end DESC LIMIT ?", (batch, limit))]
    docs = [dict(id=i, url=u, title=t, published=p, origin=o) for i, u, t, p, o in db.execute(
        """SELECT provider_id,url,title,published,origin FROM hk_documents
        WHERE batch=? AND (?=0 OR origin='hkex_link') ORDER BY published DESC,provider_id,url LIMIT ?""",
        (batch, official_only, limit))]
    return dict(symbol=symbol, observed=observed, batch=batch, source=source, years=years, filings=docs)


def compare(snapshot, reference):
    """仅按报告期末匹配。跨币种仅检查同一时点的资产负债率。"""
    years = {y["end"]: y for y in snapshot["years"]}
    checks = []
    seen = set()
    for row in reference["statements"]:
        if canonical(row["symbol"]) != snapshot["symbol"]:
            continue
        end = date.fromisoformat(row["end"]).isoformat()
        if end in seen or row["currency"] not in {"CNY", "HKD", "USD"}:
            raise ValueError("duplicate period or invalid currency")
        seen.add(end)
        scale = row["scale"]
        source = row["source"]
        if type(scale) is not int or scale not in (1, 1000, 1000000) or urlsplit(source).scheme != "https":
            raise ValueError("bad scale or source")
        assets = money(row["TotalAssets"]) * scale
        debt = money(row["TotalLiability"]) * scale
        if assets <= 0 or debt < 0:
            raise ValueError("invalid reference")
        result = dict(end=end, source=source, reference_currency=row["currency"])
        record = years.get(end)
        if not record or not {"TotalAssets", "TotalLiability"} <= record["amounts"].keys():
            checks.append(dict(result, status="missing"))
            continue
        reported = record["amounts"]
        a, b = money(reported["TotalAssets"]), money(reported["TotalLiability"])
        delta = abs(debt/assets - b/a)
        result.update(currency=record["currency"], ratio=str(b/a), ratio_delta=str(delta))
        status = "ratio_only" if delta <= Decimal("0.000001") else "mismatch"
        if record["currency"] == row["currency"]:
            tolerance = Decimal(scale)/2
            exact = abs(a-assets) <= tolerance and abs(b-debt) <= tolerance
            status = "amounts_match" if exact and status != "mismatch" else "mismatch"
        checks.append(dict(result, status=status))
    if not checks:
        raise ValueError("no references for this issuer")
    return dict(symbol=snapshot["symbol"], batch=snapshot["batch"], checks=checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sync", "report", "check"))
    parser.add_argument("symbol")
    parser.add_argument("--db", type=Path, default=Path("data/hk.sqlite"))
    parser.add_argument("--file", type=Path, help="离线输入，须包含 symbol、financials、filings")
    parser.add_argument("--reference", type=Path, default=Path("research/hk_balance_reference.json"))
    parser.add_argument("--official-only", action="store_true", help="只显示符合披露易地址规则的链接")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--as-of", help="带时区的本地采集截止时间")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("limit must be positive")
    if args.action == "sync" and args.as_of:
        parser.error("cannot backdate a snapshot")
    if args.action != "sync" and args.file:
        parser.error("--file requires sync")
    try:
        symbol = canonical(args.symbol)
        if args.action == "sync":
            if args.file:
                with args.file.open("rb") as f:
                    raw = f.read(MAX_BYTES + 1)
            else:
                try:
                    raw = download(symbol)
                except Exception as exc:
                    parser.exit(1, f"Longbridge failed ({type(exc).__name__}). No snapshot written.\n")
            result = ingest(args.db, symbol, raw, datetime.now(timezone.utc).isoformat(),
                            "offline" if args.file else "longbridge")
        else:
            cutoff = args.as_of or datetime.now(timezone.utc).isoformat()
            with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro", uri=True)) as db:
                result = report(db, symbol, cutoff, args.limit if args.action == "report" else -1, args.official_only)
            if args.action == "check":
                result = compare(result, _parse(args.reference.read_bytes()))
        print(json.dumps(result, allow_nan=False))
        return int(args.action == "check" and any(c["status"] in {"missing", "mismatch"} for c in result["checks"]))
    except (KeyError, ValueError, TypeError, OSError, OverflowError, InvalidOperation, sqlite3.Error) as exc:
        parser.exit(1, f"HK input or storage error ({type(exc).__name__}). Check symbol, period, unit and paths.\n")


if __name__ == "__main__":
    raise SystemExit(main())
