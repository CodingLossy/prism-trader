"""基于同一批次原始 10-K 的年度研究指标，按报告期对齐，缺失不补零。"""
from datetime import date

from prism_trader.sec import cik_number, snapshot, utc

SALES = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")
CFO = "NetCashProvidedByUsedInOperatingActivities"


def _inputs(db, batch, accession, end):
    periods = {}
    amounts = {}
    for tag, start, value in db.execute(
            "SELECT tag,period_start,usd FROM sec_facts WHERE batch=? AND accession=?", (batch, accession)):
        if not start:
            amounts[tag] = value
        elif 350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 <= 378:
            periods.setdefault(start, {})[tag] = value
    warnings = []
    start = None
    if len(periods) == 1:
        start, annual = next(iter(periods.items()))
        amounts.update(annual)
    else:
        warnings.append("ambiguous_annual_period" if periods else "missing_annual_period")
    tags = [t for t in SALES if t in amounts]
    if len({amounts[t] for t in tags}) > 1:
        warnings.append("conflicting_revenue_tags")
        tags = []
    return dict(start=start, usd=amounts, revenue_tags=tags, warnings=warnings)


def _ratio(a, b):
    if a is None or b is None or b <= 0:
        return None
    return round(a / b, 8)


def annual_factors(db, cik, as_of, accession=None, limit=10, *, archive_cutoff=None):
    # 默认只使用当时已采集的快照。重建模式单独固定档案版本，受理时间仍按信号时点截断。
    batch, observed, source = snapshot(db, cik, archive_cutoff or as_of)
    rows = db.execute("""SELECT accession,period_end,accepted,form FROM sec_filings
        WHERE batch=? AND accepted<=? AND form IN ('10-K','10-K/A')
        ORDER BY period_end DESC,accepted DESC,accession""", (batch, utc(as_of))).fetchall()
    amendments = {end for _, end, _, form in rows if form == "10-K/A"}
    annual = []
    for acc, end, accepted, form in rows:
        if form == "10-K/A":
            continue
        info = _inputs(db, batch, acc, end)
        if info["usd"]:
            annual.append(dict(accession=acc, end=end, accepted=accepted, **info))
    result = []
    for item in annual:
        if accession and item["accession"] != accession:
            continue
        values = item["usd"]
        warnings = item["warnings"]
        if item["end"] in amendments:
            warnings.append("amendment_exists")
        prior = [p for p in annual if item["start"] and p["start"] and p["accepted"] < item["accepted"]
                 and (date.fromisoformat(item["start"]) - date.fromisoformat(p["end"])).days == 1]
        previous = prior[0] if len(prior) == 1 else None
        net_growth = sales_growth = tag = None
        if previous:
            if previous["end"] in amendments:
                warnings.append("prior_amendment_exists")
            before = previous["usd"]
            tag = next((t for t in item["revenue_tags"] if t in previous["revenue_tags"]), None)
            if tag:
                sales_growth = _ratio(values[tag] - before[tag], before[tag])
            else:
                warnings.append("no_matching_revenue_tag")
            if "NetIncomeLoss" in values and "NetIncomeLoss" in before:
                net_growth = _ratio(values["NetIncomeLoss"] - before["NetIncomeLoss"], before["NetIncomeLoss"])
        else:
            warnings.append("no_unique_adjacent_year")
        result.append(dict(**item, prior_accession=previous["accession"] if previous else None,
                           growth_revenue_tag=tag, revenue_yoy=sales_growth, net_income_yoy=net_growth,
                           operating_cash_to_net_income=_ratio(values.get(CFO), values.get("NetIncomeLoss")),
                           liabilities_to_assets=_ratio(values.get("Liabilities"), values.get("Assets"))))
        if len(result) >= limit:
            break
    if accession and not result:
        raise ValueError("no original annual data for this accession")
    return dict(cik=cik_number(cik), batch=batch, observed=observed, source=source,
                basis="reconstructed_10k" if archive_cutoff else "original_10k", years=result)
