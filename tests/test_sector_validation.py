from pathlib import Path
from runpy import run_path

import numpy as np
import pandas as pd
import pytest

from prism_trader.backtest.sector_lab import SYMBOLS

module = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "sector_validation.py"))
load_history = module["load_history"]


@pytest.fixture
def source(tmp_path):
    dates = pd.bdate_range("2020-01-02", periods=450)
    frame = pd.DataFrame(dict(trade_date=dates, open=100., high=100., low=99., close=100., volume=10))
    for s in SYMBOLS:
        frame.to_csv(tmp_path / (s + ".csv"), index=False)
    return tmp_path, dates, frame


def test_calendar_catches_shared_gap(source):
    folder, dates, frame = source
    for s in SYMBOLS:
        frame.drop(15).to_csv(folder / (s + ".csv"), index=False)
    with pytest.raises(ValueError, match="日历"):
        load_history(folder, dates)


@pytest.mark.parametrize("field,value", [("close",100.01), ("low",101.), ("high",np.nan), ("volume",0)])
def test_invalid_ohlcv(source, field, value):
    folder, dates, frame = source
    frame.loc[10, field] = value
    frame.to_csv(folder / (SYMBOLS[-1]+".csv"), index=False)
    with pytest.raises(ValueError, match="异常"):
        load_history(folder, dates)


def test_rounding_and_separate_models(source):
    folder, dates, frame = source
    frame.loc[5, "high"] = np.nextafter(100., 0.)
    frame.to_csv(folder / (SYMBOLS[0]+".csv"), index=False)
    bars, hashes = load_history(folder, dates)
    assert len(hashes) == 12 and hashes[SYMBOLS[0]] != hashes[SYMBOLS[1]]
    report, replay = module["evaluate"](bars)
    assert report["rotation"]["start"] == report["reversal"]["start"]
    assert [row["cost_bps"] for row in report["shadow"]] == [10,20]
    assert replay["cost_bps"] == 10
    assert all(d["cash"] == 1 for d in replay["decisions"])
