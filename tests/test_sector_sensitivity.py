from datetime import date
from pathlib import Path
from runpy import run_path

import pandas as pd
import pytest

mod = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "sector_sensitivity.py"))
day = date(2020, 1, 2)


def test_separate_price_and_signal_inputs_preserve_factors_and_original():
    frame = pd.DataFrame(dict(open=[10.], close=[11.], adj_open=[5.], adj_close=[5.5]), index=[day])
    fields = dict(open=dict(yahoo=10., tencent=12.), close=dict(yahoo=11., tencent=14.))
    report = dict(symbols={"s":dict(sha256={"yahoo":"h"}, compared=1,
                                   differences={day.isoformat():fields})})
    args = {"s":frame}, report, {"s":"h"}
    signals, fills, counts = mod["alternatives"](*args)
    assert counts == {"open":1,"close":1}
    assert signals["s"].iloc[0].tolist() == [10.,11.,5.,7.]
    assert fills["s"].iloc[0].tolist() == [12.,11.,5.,5.5]
    assert frame.iloc[0].tolist() == [10.,11.,5.,5.5]
    with pytest.raises(ValueError):
        mod["alternatives"]({"s":frame}, report, {"s":"wrong"})
    fields["close"]["yahoo"] = 10.
    with pytest.raises(ValueError):
        mod["alternatives"](*args)


def test_selection_changes_even_when_cash_masks_target_and_new_intramonth_order():
    def decision(pick):
        return dict(session="2020-01-02", budget=0., positions={pick:dict(votes={"a":.3})})
    before = ({"monthly":{0:{}}, "fast":{}}, [decision("X")])
    after = ({"monthly":{0:{}}, "fast":{1:{"Y":.15}}}, [decision("Y")])
    result = mod["changes"](before,after,[day,date(2020,1,3)])
    assert result["votes"] == ["2020-01-02"]
    assert not result["budgets"] and not result["targets"]["monthly"]
    entry, = result["targets"]["fast"]
    assert entry["before"] is None and entry["exposure_change"] == .15
