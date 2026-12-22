import json
import threading
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import pytest

from prism_trader.dashboard.analytics import _ma_cross_signal, load_dashboard_snapshot
from prism_trader.dashboard.server import DashboardState, make_handler
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.store import BarStore
from prism_trader.research import hypothesis as hy

POOLS = """
[pools.t]
symbols = ["SPY.US", "2800.HK"]
[pools.t.lot_sizes]
"2800.HK" = 500
"""

HYPO = """
id = "T001"
title = "测试假设"
statement = "测试"
strategy = "ma_cross"
pool = "t"
[param_grid]
fast_period = [1]
slow_period = [50]
[split]
train = ["2016-01-01", "2019-12-31"]
test = ["2020-01-01", "2022-12-31"]
[criteria]
min_trades = 0
"""


@pytest.fixture
def env(tmp_path: Path):
    pools = tmp_path / "pools.toml"
    pools.write_text(POOLS, encoding="utf-8")
    db = tmp_path / "m.duckdb"
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, date(2015, 1, 1), date(2022, 12, 31)) for s in ["SPY.US", "2800.HK"]}
        bars["SPY.US"].loc[5, "high"] = bars["SPY.US"].loc[5, "low"] - 50  # 一条会被拒绝的K线
        store.ingest(bars, source="demo", adjust="forward")
    return tmp_path, pools, db


def _snapshot(tmp_path, pools, db):
    return load_dashboard_snapshot(db_path=db, pools_file=pools, pool_name="t",
                                   ledger_path=tmp_path / "ledger.jsonl", runs_path=tmp_path / "runs.jsonl")


def test_empty_ledger_shows_no_signals(env):
    snap = _snapshot(*env)
    assert snap["signals"] == [] and snap["performance"] == []
    assert snap["ledger"]["hypotheses"] == []
    assert snap["overview"]["demo_data"] is True
    assert {q["symbol"] for q in snap["watchlist"]} == {"SPY.US", "2800.HK"}
    assert snap["data_quality"]["issue_counts"]["rejected"] == 1
    assert snap["data_quality"]["flag_count"] == 0 and snap["data_quality"]["flags"] == []
    # 页面上不应再有编造的资金流和手写评分
    # 临时目录名可能包含 score 等关键词，只去掉本次夹具的目录前缀。
    text = json.dumps(snap, ensure_ascii=False).replace(env[0].as_posix() + "/", "")
    for word in ("capital_flows", "sectors", "recommendations", "score", "买入", "止损"):
        assert word not in text


def test_passed_hypothesis_produces_signals_and_curves(env):
    tmp_path, pools, db = env
    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "T001.toml").write_text(HYPO, encoding="utf-8")
    h = hy.find_hypothesis("T001", hdir)
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        hy.register(h, ledger, pools)
        hy.train(h, store, ledger, pools_file=pools)
        rec = hy.test(h, store, ledger, pools_file=pools)
    assert rec["passed"]  # min_trades = 0，一定通过

    snap = _snapshot(tmp_path, pools, db)
    (group,) = snap["signals"]
    assert group["id"] == "T001" and len(group["items"]) == 2
    assert all(i["state"] in ("持有", "空仓") for i in group["items"])
    (perf,) = snap["performance"]
    assert [m["market"] for m in perf["markets"]] == ["US", "HK"]
    for m in perf["markets"]:
        assert m["strategy_curve"][0][1] == pytest.approx(1.0)
        assert m["bh_curve"][0][1] == pytest.approx(1.0)
    json.dumps(snap)  # 必须能序列化（不能有 NaN）


def test_failed_hypothesis_gives_no_signal(env):
    tmp_path, pools, db = env
    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "T001.toml").write_text(HYPO.replace("min_trades = 0", "min_trades = 100000"), encoding="utf-8")
    h = hy.find_hypothesis("T001", hdir)
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        hy.register(h, ledger, pools)
        hy.train(h, store, ledger, pools_file=pools)
        assert not hy.test(h, store, ledger, pools_file=pools)["passed"]
    snap = _snapshot(tmp_path, pools, db)
    assert snap["signals"] == []
    assert snap["ledger"]["hypotheses"][0]["status"] == "失败"


def test_ma_cross_signal_matches_strategy_rule():
    idx = pd.date_range("2024-01-01", periods=60, freq="B", tz="UTC")
    rising = pd.Series(range(1, 61), index=idx, dtype=float)
    sig = _ma_cross_signal(rising, 1, 20)
    assert sig["state"] == "持有" and not sig["changed"]
    # 最后一天跌破均线：状态变成空仓，次日开盘卖出
    falling_last = rising.copy()
    falling_last.iloc[-1] = 1.0
    sig = _ma_cross_signal(falling_last, 1, 20)
    assert sig["state"] == "空仓" and sig["changed"] and "卖出" in sig["next_action"]
    assert _ma_cross_signal(rising.head(10), 1, 20) is None  # 数据不够


def test_server_is_read_only(env):
    tmp_path, pools, db = env
    state = DashboardState(db, pools, "t")
    state.snapshot = lambda refresh=False: _snapshot(tmp_path, pools, db)  # 用临时台账
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        data = json.load(urllib.request.urlopen(f"{base}/api/dashboard"))
        assert data["meta"]["pool"] == "t"
        with urllib.request.urlopen(f"{base}/") as home:
            assert home.status == 200
            assert "frame-ancestors 'none'" in home.headers["Content-Security-Policy"]
            assert home.headers["Referrer-Policy"] == "no-referrer"
        for asset in ("assets/prism.png", "styles.css", "app.js"):
            with urllib.request.urlopen(f"{base}/{asset}") as response:
                assert response.status == 200
        with pytest.raises(urllib.error.HTTPError) as wrong_host:
            urllib.request.urlopen(urllib.request.Request(base, headers={"Host": "unrelated.invalid"}))
        assert wrong_host.value.code == 403
        for asset in ("assets/coast-bg.jpg", "assets/caveat-latin.woff2"):
            with pytest.raises(urllib.error.HTTPError) as hidden:
                urllib.request.urlopen(f"{base}/{asset}")
            assert hidden.value.code == 404
        def broken_snapshot(refresh=False):
            raise ValueError("private-path")
        state.snapshot = broken_snapshot
        with pytest.raises(urllib.error.HTTPError) as failed:
            urllib.request.urlopen(f"{base}/api/dashboard")
        assert failed.value.code == 500 and b"private-path" not in failed.value.read()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(f"{base}/api/recommendations/generate", data=b"{}"))
        assert e.value.code == 501  # 没有任何写接口
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{base}/..%2f..%2fpyproject.toml")
    finally:
        server.shutdown()


def test_dashboard_withholds_signals_when_pool_changed(env):
    tmp_path, pools, db = env
    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "T001.toml").write_text(HYPO, encoding="utf-8")
    h = hy.find_hypothesis("T001", hdir)
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        hy.register(h, ledger, pools)
        hy.train(h, store, ledger, pools_file=pools)
        hy.test(h, store, ledger, pools_file=pools)
    pools.write_text(POOLS.replace('"SPY.US", "2800.HK"', '"SPY.US"'), encoding="utf-8")
    snap = _snapshot(tmp_path, pools, db)
    (group,) = snap["signals"]
    assert group["items"] == [] and "被修改" in group["unsupported"]
    assert "被修改" in snap["performance"][0]["error"]


def test_dashboard_renders_global_tsmom_signals(tmp_path: Path):
    pools = tmp_path / "pools.toml"
    pools.write_text('[pools.gma]\nsymbols = ["SPY.US", "DBC.US", "SHV.US"]\n', encoding="utf-8")
    db = tmp_path / "m.duckdb"
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, start, end) for s in ("SPY.US", "DBC.US", "SHV.US")}
        shv = bars["SHV.US"].copy()
        vals = [100.0 * (1.0 + 0.03 * i / 252.0) for i in range(len(shv))]
        shv["open"] = vals
        shv["high"] = [v * 1.001 for v in vals]
        shv["low"] = [v * 0.999 for v in vals]
        shv["close"] = vals
        bars["SHV.US"] = shv
        store.ingest(bars, source="demo", adjust="ratio")

    hdir = tmp_path / "h"
    hdir.mkdir()
    (hdir / "G001.toml").write_text(
        'id = "G001"\ntitle = "全球动量看板测试"\nstatement = "测试"\nstrategy = "global_tsmom"\npool = "gma"\nadjust = "ratio"\n'
        '[param_grid]\ndefensive_symbol = ["SHV.US"]\nlookback_days = [60]\nvol_window = [30]\ntarget_vol = [0.14]\nmax_asset_weight = [0.25]\nrebalance_band = [0.03]\n'
        '[split]\ntrain = ["2021-06-01", "2022-06-30"]\ntest = ["2022-07-01", "2023-12-31"]\n[criteria]\nmin_trades = 0\n',
        encoding="utf-8",
    )
    ledger = hy.Ledger(tmp_path / "ledger.jsonl")
    with BarStore(db) as store:
        h = hy.find_hypothesis("G001", hdir)
        hy.register(h, ledger, pools)
        hy.train(h, store, ledger, pools_file=pools)
        assert hy.test(h, store, ledger, pools_file=pools)["passed"]

    snap = load_dashboard_snapshot(
        db_path=db, pools_file=pools, pool_name="gma",
        ledger_path=ledger.path, runs_path=tmp_path / "runs.jsonl",
    )
    (group,) = snap["signals"]
    assert group["strategy_kind"] == "global_tsmom" and group["unsupported"] is None
    assert len(group["items"]) == 3
    # 权重总和应接近 0.98 且按权重降序排列
    weights = [i["target_weight"] for i in group["items"]]
    assert weights == sorted(weights, reverse=True)
    assert sum(weights) == pytest.approx(0.98, abs=0.01)
    assert any(i["symbol"] == "SHV.US" and i["is_defensive"] for i in group["items"])
    json.dumps(snap)
