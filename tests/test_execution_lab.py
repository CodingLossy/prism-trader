from pathlib import Path
from runpy import run_path

import pandas as pd
import pytest

from prism_trader.backtest.execution_lab import simulate
from prism_trader.backtest.sector_lab import CAPITAL

loader = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "execution_validation.py"))


def market(n=5):
    days = pd.bdate_range("2024-01-02", periods=n).date
    return {s: pd.DataFrame(dict(open=100., close=100., split=1., dividend=0.), index=days)
            for s in ("X", "Y")}


@pytest.mark.parametrize("mode", ["whole", "delayed", "retry", "fractional"])
def test_buying_power_and_account_conservation(mode):
    bars = market()
    curve, info = simulate(bars, 0, {0:{"X": .9}, 1:{"Y":.9}}, 10, mode)
    sale = info["orders"][1]
    assert sale["sold"] == 90000.
    assert sale["available"] >= 0
    assert curve[-1] == pytest.approx(CAPITAL-info["fees_usd"])
    if mode in ("delayed", "retry"):
        assert sale["locked"] == 89910.
        assert sale["bought"] == 9900.
        assert info["shortfalls"] == 1
        if mode == "retry":
            assert info["orders"][2]["shares"]["Y"] == 899
            assert not info["orders"][2]["fresh"]
    else:
        assert not sale["missing"] and not sale["locked"]


def test_replace_shortfall_and_expire_after_one_retry():
    bars = market()
    bars["Y"].iloc[3:, :2] = 300.
    orders = {0:{"X":1.}, 1:{"Y":1.}}
    _, result = simulate(bars, 0, orders, 0, "retry")
    assert len(result["orders"]) == 3
    assert result["orders"][-1]["missing"]["Y"] == 667
    _, replaced = simulate(bars, 0, {**orders, 2:{}}, 0, "retry")
    assert replaced["orders"][-1]["shares"]["Y"] == 0


def test_split_and_dividend_entitlement_before_trade():
    bars = market()
    bars["X"].iloc[2:, :2] = 50.
    bars["X"].iloc[2, 2] = 2.
    bars["X"].iloc[3, 3] = 1.
    path, details = simulate(bars, 0, {0:{"X":1.}, 2:{}}, 0, "whole")
    assert list(path) == [CAPITAL, CAPITAL, CAPITAL, CAPITAL+2000, CAPITAL+2000]
    assert details["orders"][-1]["locked"] == 2000


def test_loader_validates_corporate_actions(tmp_path):
    days = pd.bdate_range("2016-09-16", periods=2).date
    for s in [*loader["POOL"],loader["BENCHMARK"]]:
        f = pd.DataFrame(dict(trade_date=days, open=100., close=100., adj_open=100.,
                              adj_close=100., split=1., dividend=0., volume=100.))
        if s == "XLF.US":
            f.loc[0, ["open","close"]] = 123.1
            f.loc[1, "split"] = 1.231
        f.to_csv(tmp_path/(s+".csv"), index=False)
    frames, _ = loader["load_market"](tmp_path, days)
    assert frames["XLF.US"].split.iloc[-1] == 1
    assert frames["XLF.US"].dividend.iloc[-1] == pytest.approx(.139146*31.99)
    f.loc[1,"dividend"] = 1.
    f.to_csv(tmp_path/"SPY.US.csv", index=False)
    with pytest.raises(ValueError, match="分派"):
        loader["load_market"](tmp_path, days)
