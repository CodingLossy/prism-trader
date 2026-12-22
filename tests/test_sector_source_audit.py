from pathlib import Path
from runpy import run_path

import numpy as np
import pandas as pd
import pytest

module = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "sector_source_audit.py"))
audit = module["audit"]
DAYS = pd.bdate_range("2023-02-01", periods=5)
PRICES = pd.DataFrame(dict(open=10., high=11., low=9., close=10.), index=DAYS)


def test_full_calendar_even_if_both_missing_or_no_overlap():
    row = audit("SPY.US", PRICES.iloc[1:], PRICES.iloc[1:-1], DAYS)
    assert row["compared"] == row["matched"] == 3
    assert row["status"] == "review"
    assert len(row["gaps"]["yahoo"]["missing"]) == 1
    assert len(row["gaps"]["tencent"]["missing"]) == 2
    assert audit("SPY.US", PRICES.iloc[:2], PRICES.iloc[2:], DAYS)["compared"] == 0


def test_tick_invalid_and_relative_tolerance():
    ref = PRICES.copy()
    ref.iloc[:,0] = [10.01,10.011,10.,np.nan,12.]
    row = audit("SPY.US", PRICES, ref, DAYS)
    assert row["matched"] == 2
    assert len(row["invalid"]) == 2 and row["by_field"]["open"] == 1
    large = PRICES * 100
    assert audit("SPY.US",large,large+.2,DAYS)["status"] == "matched"


def test_impact_requires_same_input_and_counts_held_exits():
    ref = PRICES.copy()
    ref.iloc[1,0] = 10.1
    row = audit("SPY.US", PRICES, ref.iloc[:-1], DAYS)
    report = {"symbols":{"SPY.US":dict(row, sha256={"yahoo":"v1"})}}
    orders = [dict(day=str(d.date()), shares={"SPY.US":q}) for d,q in zip(DAYS,[0,1,1,1,0])]
    run = {k:{"10":{"test":{"whole":{"orders":orders}}}} for k in ("early","seen","late")}
    run["sha256"] = {"SPY.US":"v1"}
    result = module["execution_impact"](report,run)["seen"]["test"]
    assert result["positions_at_rebalance"] == 4
    assert len(result["unavailable"]) == len(result["disputed"]) == 1
    run["sha256"]["SPY.US"] = "v2"
    with pytest.raises(ValueError):
        module["execution_impact"](report,run)
