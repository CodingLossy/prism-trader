"""FRED 官方宏观数据客户端、DuckDB macro_series 存储、T+1 发布滞后与 macro_oas_defense 策略单元测试。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from nautilus_trader.model.identifiers import InstrumentId

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies.macro_oas_defense import compute_macro_oas_weights
from prism_trader.data.demo_source import demo_daily_bars
from prism_trader.data.fred_source import FredSource, parse_fred_observations
from prism_trader.data.store import BarStore
from prism_trader.pools import Pool


def test_parse_fred_observations_and_store_roundtrip(tmp_path: Path):
    raw = json.dumps({
        "observations": [
            {"date": "2026-12-03", "value": "3.48"},
            {"date": "2026-12-04", "value": "."},
            {"date": "2026-12-07", "value": "3.63"},
            {"date": "2026-12-07", "value": "3.65"},
        ]
    })
    pairs = parse_fred_observations(raw)
    assert pairs == [(date(2026, 12, 3), 3.48), (date(2026, 12, 7), 3.65)]

    src = FredSource(api_key="dummy_key", fetcher=lambda _u: raw)
    assert src.fetch_series("BAMLH0A0HYM2", date(2026, 12, 1)) == pairs

    db = tmp_path / "m.duckdb"
    with BarStore(db) as store:
        w1, s1 = store.ingest_macro({"BAMLH0A0HYM2": pairs})
        assert (w1, s1) == (2, 0)
        w2, s2 = store.ingest_macro({"BAMLH0A0HYM2": pairs})
        assert (w2, s2) == (0, 2)
        loaded = store.load_macro(["BAMLH0A0HYM2"])
        assert loaded["BAMLH0A0HYM2"] == pairs


def test_macro_oas_strict_t_plus_1_publication_lag():
    spy = InstrumentId.from_str("SPY.US")
    qqq = InstrumentId.from_str("QQQ.US")
    shv = InstrumentId.from_str("SHV.US")

    up = [100.0 + i * 0.5 for i in range(60)]
    down = [140.0 - i * 0.5 for i in range(60)]
    shv_s = [110.0] * 60

    # 过去 25 天 OAS 持续走低（利差收窄 = 风险偏好），但当日 2024-02-01 故意塞入极端值 99.0%
    base_day = date(2024, 1, 5)
    oas = [(base_day + timedelta(days=i), 5.0 - i * 0.05) for i in range(25)]
    as_of = oas[-1][0] + timedelta(days=1)
    oas_with_same_day_spike = [*oas, (as_of, 99.0)]

    # 1. T+1 严格隔离：as_of 当日的 99.0% 尚未公布，必须被忽略 -> 仍是双风险偏好满仓
    w1 = compute_macro_oas_weights(
        {spy: up, qqq: up, shv: shv_s}, shv, oas_with_same_day_spike, as_of,
        oas_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w1[spy] == pytest.approx(0.49) and w1[qqq] == pytest.approx(0.49) and shv not in w1

    # 2. 次日（as_of + 1）才可以看到 99.0% 飙升 -> 股票上涨但信用承压 -> 降为 50% 谨慎半仓
    w2 = compute_macro_oas_weights(
        {spy: up, qqq: up, shv: shv_s}, shv, oas_with_same_day_spike, as_of + timedelta(days=1),
        oas_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w2[spy] == pytest.approx(0.245) and w2[qqq] == pytest.approx(0.245) and w2[shv] == pytest.approx(0.49)

    # 3. 股票下行 + 信用飙升 -> 全仓进 SHV
    w3 = compute_macro_oas_weights(
        {spy: down, qqq: down, shv: shv_s}, shv, oas_with_same_day_spike, as_of + timedelta(days=1),
        oas_ma_days=20, trend_days=30, caution_scale=0.5, invest_ratio=0.98,
    )
    assert w3 == {shv: pytest.approx(0.98)}


def test_macro_oas_defense_end_to_end_backtest(tmp_path: Path):
    db = tmp_path / "m.duckdb"
    start, end = date(2021, 1, 1), date(2023, 12, 31)
    with BarStore(db) as store:
        bars = {s: demo_daily_bars(s, start, end) for s in ("SPY.US", "QQQ.US", "SHV.US")}
        shv_df = bars["SHV.US"].copy()
        vals = [100.0 * (1.0 + 0.04 * i / 252.0) for i in range(len(shv_df))]
        shv_df["open"] = vals
        shv_df["high"] = [v * 1.001 for v in vals]
        shv_df["low"] = [v * 0.999 for v in vals]
        shv_df["close"] = vals
        bars["SHV.US"] = shv_df
        store.ingest(bars, source="demo", adjust="ratio")

        # 构造一段先收窄后走阔再收窄的合成 OAS 序列
        oas_pairs = []
        d = start
        idx = 0
        while d <= end:
            if d.weekday() < 5:
                v = 3.5 + 2.5 * (1.0 if 300 <= idx <= 450 else 0.0)
                oas_pairs.append((d, v))
                idx += 1
            d += timedelta(days=1)
        store.ingest_macro({"BAMLH0A0HYM2": oas_pairs}, source="demo")

        pool = Pool(name="us_etf_defense", description="test", symbols=("SPY.US", "QQQ.US", "SHV.US"))
        res = run_backtest(
            store,
            pool,
            BacktestParams(
                pool="us_etf_defense",
                start=date(2022, 1, 1),
                end=end,
                adjust="ratio",
                strategy="macro_oas_defense",
                strategy_params={
                    "defensive_symbol": "SHV.US",
                    "oas_series_id": "BAMLH0A0HYM2",
                    "oas_ma_days": 30,
                    "trend_days": 60,
                    "caution_scale": 0.5,
                    "rebalance_band": 0.05,
                },
            ),
        )

    assert len(res.markets) == 1
    m = res.markets[0]
    assert m.market == "US" and m.trades > 0
    assert abs(m.final_equity - m.account_cash) / m.starting_cash < 0.005


def test_dashboard_overview_surfaces_fred_macro_series(tmp_path: Path):
    from prism_trader.dashboard.analytics import load_dashboard_snapshot

    pools = tmp_path / "pools.toml"
    pools.write_text('[pools.t]\nsymbols = ["SPY.US"]\n', encoding="utf-8")
    db = tmp_path / "m.duckdb"
    with BarStore(db) as store:
        store.ingest({"SPY.US": demo_daily_bars("SPY.US", date(2024, 1, 1), date(2024, 3, 1))}, source="demo", adjust="ratio")
        store.ingest_macro({
            "BAMLH0A0HYM2": [(date(2024, 2, 28), 3.45), (date(2024, 2, 29), 3.60)],
            "VIXCLS": [(date(2024, 2, 28), 14.2), (date(2024, 2, 29), 15.1)],
        })

    snap = load_dashboard_snapshot(
        db_path=db, pools_file=pools, pool_name="t",
        ledger_path=tmp_path / "ledger.jsonl", runs_path=tmp_path / "runs.jsonl",
    )
    macro = {m["series_id"]: m for m in snap["overview"]["macro"]}
    assert set(macro) == {"BAMLH0A0HYM2", "VIXCLS"}
    assert macro["BAMLH0A0HYM2"]["value"] == 3.6 and macro["BAMLH0A0HYM2"]["chg"] == pytest.approx(0.15)
    assert macro["VIXCLS"]["value"] == 15.1 and macro["VIXCLS"]["obs_date"] == "2024-02-29"
    json.dumps(snap)
