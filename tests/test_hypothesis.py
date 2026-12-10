import json
from datetime import date
from pathlib import Path

import pytest

from prism_trader.backtest.runner import MarketResult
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
fast_period = [1, 10]
slow_period = [50]
[split]
train = ["2016-01-01", "2019-12-31"]
test = ["2020-01-01", "2022-12-31"]
[criteria]
min_trades = 1
"""


@pytest.fixture
def env(tmp_path: Path):
    pools = tmp_path / "pools.toml"
    pools.write_text(POOLS, encoding="utf-8")
    hdir = tmp_path / "hypotheses"
    hdir.mkdir()
    (hdir / "T001.toml").write_text(HYPO, encoding="utf-8")
    store = BarStore(":memory:")
    store.ingest({s: demo_daily_bars(s, date(2015, 1, 1), date(2022, 12, 31)) for s in ["SPY.US", "2800.HK"]},
                 source="demo", adjust="forward")
    return hy.find_hypothesis("T001", hdir), store, hy.Ledger(tmp_path / "ledger.jsonl"), pools, hdir


def test_full_flow(env):
    h, store, ledger, pools, _ = env
    hy.register(h, ledger, pools)
    tr = hy.train(h, store, ledger, pools_file=pools)
    assert tr["n_trials"] == 2
    rec = hy.test(h, store, ledger, pools_file=pools)
    assert rec["params"] == tr["best_params"]
    assert rec["retest"] is False
    assert {m["market"] for m in rec["markets"]} == {"US", "HK"}
    s = hy.summary(ledger)
    assert s["total_trials"] == 2 and s["tested"] == 1


def test_train_never_touches_test_period(env):
    h, store, ledger, pools, _ = env
    hy.register(h, ledger, pools)
    tr = hy.train(h, store, ledger, pools_file=pools)
    for trial in tr["trials"]:
        for m in trial["markets"]:
            # 训练段结束于 2019-12-31，权益曲线不可能延伸到检验段
            assert m["final_equity"] > 0
    # 直接检查：训练用的回测只加载到训练段结束
    from prism_trader.backtest.runner import BacktestParams, run_backtest
    from prism_trader.pools import load_pool
    res = run_backtest(store, load_pool("t", pools), BacktestParams(pool="t", start=h.train[0], end=h.train[1]))
    assert res.last_bar <= "2019-12-31"


def test_must_register_and_train_first(env):
    h, store, ledger, pools, _ = env
    with pytest.raises(hy.HypothesisError, match="还没登记"):
        hy.train(h, store, ledger, pools_file=pools)
    hy.register(h, ledger, pools)
    with pytest.raises(hy.HypothesisError, match="还没训练"):
        hy.test(h, store, ledger, pools_file=pools)


def test_test_runs_only_once_unless_forced(env):
    h, store, ledger, pools, _ = env
    hy.register(h, ledger, pools)
    hy.train(h, store, ledger, pools_file=pools)
    hy.test(h, store, ledger, pools_file=pools)
    with pytest.raises(hy.HypothesisError, match="只能用一次"):
        hy.test(h, store, ledger, pools_file=pools)
    rec = hy.test(h, store, ledger, pools_file=pools, force=True)
    assert rec["retest"] is True
    assert hy.summary(ledger)["hypotheses"][0]["retests"] == 1


def test_editing_after_registration_is_detected(env):
    h, store, ledger, pools, hdir = env
    hy.register(h, ledger, pools)
    path = hdir / "T001.toml"
    path.write_text(HYPO.replace("min_trades = 1", "min_trades = 0"), encoding="utf-8")
    edited = hy.find_hypothesis("T001", hdir)
    with pytest.raises(hy.HypothesisError, match="被修改过"):
        hy.train(edited, store, ledger, pools_file=pools)
    with pytest.raises(hy.HypothesisError, match="不能改"):
        hy.register(edited, ledger, pools)


def test_windows_line_endings_do_not_change_hash(env, tmp_path):
    h, *_ = env
    crlf = tmp_path / "crlf"
    crlf.mkdir()
    (crlf / "T001.toml").write_bytes(HYPO.replace("\n", "\r\n").encode("utf-8"))
    assert hy.find_hypothesis("T001", crlf).content_hash == h.content_hash


def test_invalid_hypotheses_rejected(tmp_path):
    bad = {
        "训练段必须完全在检验段之前": HYPO.replace('test = ["2020-01-01"', 'test = ["2019-06-01"'),
        "不认识的通过标准": HYPO.replace("min_trades = 1", "beat_market = 1"),
        "不认识这些参数": HYPO.replace("slow_period = [50]", "slow_period = [50]\nlookback = [5]"),
    }
    for i, (msg, text) in enumerate(bad.items()):
        d = tmp_path / str(i)
        d.mkdir()
        (d / "x.toml").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=msg):
            hy.load_hypothesis(d / "x.toml")


def _market(**kw):
    base = dict(market="US", currency="USD", starting_cash=100.0, final_equity=120.0, total_return=0.2,
                cagr=0.05, sharpe=0.8, max_drawdown=-0.10, trades=20, fees=1.0,
                buy_and_hold_return=0.3, bh_cagr=0.07, bh_sharpe=0.6, bh_max_drawdown=-0.30, account_cash=120.0)
    return MarketResult(**{**base, **kw})


def test_criteria_evaluation():
    checks = dict((n, ok) for n, ok, _ in hy.evaluate(_market(), {
        "min_sharpe": 0.5,                # 0.8 ✓
        "min_excess_cagr": 0.0,           # -2% ✗
        "min_return_ratio": 0.6,          # 0.2/0.3=67% ✓
        "max_drawdown_floor": -0.15,      # -10% ✓
        "min_drawdown_improvement": 0.25,  # 改善 20 个点 ✗
        "min_trades": 30,                 # 20 ✗
    }))
    assert checks == {"min_sharpe": True, "min_excess_cagr": False, "min_return_ratio": True,
                      "max_drawdown_floor": True, "min_drawdown_improvement": False, "min_trades": False}
    # 买入持有亏钱时，收益比例无法判定，按不通过处理
    (_, ok, text), = hy.evaluate(_market(buy_and_hold_return=-0.1), {"min_return_ratio": 0.6})
    assert ok is False and "无法判定" in text


def test_shipped_hypotheses_are_valid():
    for path in sorted(Path("research/hypotheses").glob("*.toml")):
        hy.load_hypothesis(path)


def test_notes_are_appended_without_touching_old_records(env):
    h, store, ledger, pools, _ = env
    with pytest.raises(hy.HypothesisError, match="还没登记"):
        hy.add_note(h.id, "提前加备注", ledger)
    hy.register(h, ledger, pools)
    hy.train(h, store, ledger, pools_file=pools)
    rec = hy.test(h, store, ledger, pools_file=pools)
    before = ledger.path.read_text(encoding="utf-8")
    hy.add_note(h.id, "检验所用数据后来发现日期错位一天，已复核结论不变", ledger)
    after = ledger.path.read_text(encoding="utf-8")
    assert after.startswith(before)  # 只追加
    assert hy.summary(ledger)["hypotheses"][0]["notes"] == 1
    assert hy.summary(ledger)["hypotheses"][0]["status"] == ("通过" if rec["passed"] else "失败")
    with pytest.raises(hy.HypothesisError, match="不能为空"):
        hy.add_note(h.id, "   ", ledger)


def test_pool_is_locked_at_registration(env):
    h, store, ledger, pools, _ = env
    rec = hy.register(h, ledger, pools)
    assert sorted(rec["pool_symbols"]) == ["2800.HK", "SPY.US"]
    hy.train(h, store, ledger, pools_file=pools)
    # 登记后往池子里加一只股票：训练和检验都必须拒绝
    pools.write_text(POOLS.replace('"SPY.US", "2800.HK"', '"SPY.US", "2800.HK", "AAPL.US"'), encoding="utf-8")
    with pytest.raises(hy.PoolChangedError, match="新增 AAPL.US"):
        hy.train(h, store, ledger, pools_file=pools)
    with pytest.raises(hy.PoolChangedError, match="被修改"):
        hy.test(h, store, ledger, pools_file=pools)
    # 改回去就恢复正常
    pools.write_text(POOLS, encoding="utf-8")
    hy.test(h, store, ledger, pools_file=pools)


def test_lock_pool_backfills_legacy_registration_once(env):
    h, store, ledger, pools, _ = env
    reg = hy.register(h, ledger, pools)
    # 模拟老版本的登记记录：没有 pool_symbols
    lines = ledger.path.read_text(encoding="utf-8").splitlines()
    legacy = json.loads(lines[0])
    legacy.pop("pool_symbols")
    ledger.path.write_text(json.dumps(legacy, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(hy.PoolChangedError, match="lock-pool"):
        hy.train(h, store, ledger, pools_file=pools)
    lock = hy.lock_pool(h.id, ledger, pools, note="pools.toml 自登记以来未修改，见 git log")
    assert lock["event"] == "pool_lock" and lock["hash"] == reg["hash"]
    hy.train(h, store, ledger, pools_file=pools)  # 补录后可以继续
    with pytest.raises(hy.HypothesisError, match="已经锁定"):
        hy.lock_pool(h.id, ledger, pools)
