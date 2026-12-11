"""看板数据：只展示系统里真实存在、可以追溯来源的数据。

每个板块的数据来源：

- 概览、自选行情：本地行情库 ``data/market.duckdb`` 的前复权日线
- 今日信号：台账里**通过了样本外检验**的假设，用它检验时的策略和参数，
  在最新收盘数据上计算当前应持有还是空仓
- 检验表现：对通过的假设，重跑一次检验段回测（只读，不写台账），画权益曲线
- 假设台账：``research/ledger.jsonl``
- 数据质量：行情库里的入库批次、覆盖范围和数据问题记录

没有数据支撑的东西（资金流、板块、手写评分公式的买卖建议）一律不展示。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.backtest.strategies import get_strategy
from prism_trader.data.store import BarStore
from prism_trader.markets import MARKETS, split_symbol
from prism_trader.paper.engine import (
    compute_global_tsmom_signals,
    compute_low_vol_defense_signals,
    load_paper_status,
)
from prism_trader.paper.risk import DEFAULT_RISK_FILE
from prism_trader.pools import DEFAULT_POOLS_FILE, Pool, load_pool
from prism_trader.research.hypothesis import LEDGER_FILE, Ledger, PoolChangedError, check_pool, locked_pool_symbols
from prism_trader.research.hypothesis import summary as ledger_summary

log = logging.getLogger(__name__)

RUNS_FILE = Path("results/runs.jsonl")
# 最新收盘距今超过这么多天，提示数据可能没更新
STALE_AFTER_DAYS = 4

# 股票中文名与所属板块（确保港股与美股都有清晰中文名）
SYMBOL_META: dict[str, dict[str, str]] = {
    "SPY.US": {"name": "标普500 ETF", "sector": "宽基指数", "short": "SPY"},
    "QQQ.US": {"name": "纳指100 ETF", "sector": "科技宽基", "short": "QQQ"},
    "AAPL.US": {"name": "苹果", "sector": "信息技术", "short": "AAPL"},
    "MSFT.US": {"name": "微软", "sector": "信息技术", "short": "MSFT"},
    "JPM.US": {"name": "摩根大通", "sector": "金融", "short": "JPM"},
    "JNJ.US": {"name": "强生", "sector": "医疗保健", "short": "JNJ"},
    "XOM.US": {"name": "埃克森美孚", "sector": "能源", "short": "XOM"},
    "WMT.US": {"name": "沃尔玛", "sector": "必选消费", "short": "WMT"},
    "2800.HK": {"name": "盈富基金", "sector": "恒指 ETF", "short": "02800"},
    "700.HK": {"name": "腾讯控股", "sector": "资讯科技业", "short": "00700"},
    "5.HK": {"name": "汇丰控股", "sector": "金融业", "short": "00005"},
    "941.HK": {"name": "中国移动", "sector": "电讯业", "short": "00941"},
    "1299.HK": {"name": "友邦保险", "sector": "金融业", "short": "01299"},
    "388.HK": {"name": "香港交易所", "sector": "金融业", "short": "00388"},
    "EFA.US": {"name": "发达市场除美 ETF", "sector": "全球股票", "short": "EFA"},
    "EEM.US": {"name": "新兴市场 ETF", "sector": "全球股票", "short": "EEM"},
    "VNQ.US": {"name": "美国地产 REITs", "sector": "房地产", "short": "VNQ"},
    "DBC.US": {"name": "综合大宗商品 ETF", "sector": "大宗商品", "short": "DBC"},
    "GLD.US": {"name": "黄金 ETF", "sector": "贵金属", "short": "GLD"},
    "TLT.US": {"name": "20年+美债 ETF", "sector": "长期国债", "short": "TLT"},
    "SHV.US": {"name": "短期美债 ETF", "sector": "现金防守", "short": "SHV"},
    "IEF.US": {"name": "7-10年美债 ETF", "sector": "中期国债", "short": "IEF"},
    "HYG.US": {"name": "高收益公司债 ETF", "sector": "信用债", "short": "HYG"},
}


def _meta(symbol: str) -> dict[str, str]:
    ticker, market = split_symbol(symbol)
    m = SYMBOL_META.get(symbol, {"name": ticker, "sector": "", "short": ticker})
    return {**m, "display_code": m["short"] if market.code == "HK" else ticker}


def _f(x: Any, digits: int = 4) -> float | None:
    """转成 JSON 友好的浮点数，NaN / inf 变成 None。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, digits) if np.isfinite(v) else None


def _iso_date(value: Any) -> str:
    return pd.Timestamp(value).date().isoformat()


def _ret(close: pd.Series, n: int) -> float | None:
    if len(close) <= n:
        return None
    return _f(close.iloc[-1] / close.iloc[-1 - n] - 1)


# ---------------------------------------------------------------------- 自选行情


def _quote_row(symbol: str, df: pd.DataFrame, today: pd.Timestamp) -> dict[str, Any] | None:
    if len(df) < 2:
        return None
    _, market = split_symbol(symbol)
    close = df["close"]
    last_date = df.index[-1].tz_convert(market.tz).date()
    high_250 = float(df["high"].tail(250).max())
    return {
        "symbol": symbol,
        **_meta(symbol),
        "market": market.code,
        "currency": market.currency,
        "last_date": last_date.isoformat(),
        "days_since": int((today.tz_convert(market.tz).date() - last_date).days),
        "last_close": _f(close.iloc[-1]),
        "chg_1d": _ret(close, 1),
        "ret_20d": _ret(close, 20),
        "ret_60d": _ret(close, 60),
        "ret_250d": _ret(close, 250),
        "from_high_250d": _f(close.iloc[-1] / high_250 - 1) if high_250 > 0 else None,
        "sparkline": [_f(v, 3) for v in close.tail(60)],
    }


def _macro_overview(store: BarStore) -> list[dict[str, Any]]:
    """读取本地 DuckDB 中最新的官方 FRED 宏观指标，无数据时返回空列表。"""
    from prism_trader.data.fred_source import DEFAULT_FRED_SERIES, FRED_MACRO_CATALOG

    loaded = store.load_macro(DEFAULT_FRED_SERIES)
    out: list[dict[str, Any]] = []
    for sid in DEFAULT_FRED_SERIES:
        pairs = loaded.get(sid) or []
        if not pairs:
            continue
        meta = FRED_MACRO_CATALOG[sid]
        d_last, v_last = pairs[-1]
        chg = round(v_last - pairs[-2][1], 4) if len(pairs) >= 2 else None
        out.append({
            "series_id": sid,
            "name": meta.name,
            "unit": meta.unit,
            "value": _f(v_last, 2),
            "chg": _f(chg, 2),
            "obs_date": d_last.isoformat(),
        })
    return out


def _overview(quotes: list[dict[str, Any]], data_sources: list[str], macro: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    by_symbol = {q["symbol"]: q for q in quotes}
    markets = []
    for code in ("US", "HK"):
        qs = [q for q in quotes if q["market"] == code]
        if not qs:
            continue
        up = sum(1 for q in qs if (q["chg_1d"] or 0) > 0)
        latest = max(q["last_date"] for q in qs)
        days = min(q["days_since"] for q in qs)
        markets.append({
            "market": code,
            "up": up,
            "total": len(qs),
            "avg_chg": _f(np.mean([q["chg_1d"] or 0 for q in qs])),
            "last_date": latest,
            "days_since": days,
            "stale": days > STALE_AFTER_DAYS,
        })

    index_moves = [
        {"symbol": s, "name": by_symbol[s]["name"], "chg_1d": by_symbol[s]["chg_1d"],
         "last_close": by_symbol[s]["last_close"], "currency": by_symbol[s]["currency"]}
        for s in ("SPY.US", "QQQ.US", "2800.HK") if s in by_symbol
    ]
    return {
        "markets": markets,
        "index_moves": index_moves,
        "demo_data": "demo" in data_sources,
        "data_sources": data_sources,
        "macro": macro or [],
    }


# ---------------------------------------------------------------------- 今日信号


def _passed_hypotheses(ledger: Ledger) -> list[dict[str, Any]]:
    """台账里最近一次检验结果为"通过"的假设，连同登记信息和检验参数。"""
    out = []
    entries = ledger.entries()
    for hid in sorted({e["id"] for e in entries if e["event"] == "register"}):
        es = [e for e in entries if e["id"] == hid]
        reg = [e for e in es if e["event"] == "register"][-1]
        tests = [e for e in es if e["event"] == "test"]
        if tests and tests[-1]["passed"]:
            out.append({"register": reg, "test": tests[-1]})
    return out


def _ma_cross_signal(close: pd.Series, fast: int, slow: int) -> dict[str, Any] | None:
    """按 ma_cross 策略的规则，判断最新收盘后应持有还是空仓。

    策略只在交叉时动作：快线上穿慢线买入，下穿卖出。所以"应持有"等价于
    当前快线在慢线上方（前提是之前出现过交叉，这里按长期运行的状态看）。
    """
    if len(close) < slow + 1:
        return None
    fast_ma = close.rolling(fast).mean()
    slow_ma = close.rolling(slow).mean()
    above_now = bool(fast_ma.iloc[-1] > slow_ma.iloc[-1])
    above_prev = bool(fast_ma.iloc[-2] > slow_ma.iloc[-2])
    # 距离上一次交叉过了多少个交易日
    above = (fast_ma > slow_ma).dropna()
    flips = above.ne(above.shift()).cumsum()
    days_in_state = int((flips == flips.iloc[-1]).sum())
    return {
        "state": "持有" if above_now else "空仓",
        "changed": above_now != above_prev,
        "next_action": ("下一交易日开盘买入" if above_now else "下一交易日开盘卖出") if above_now != above_prev else None,
        "days_in_state": days_in_state,
        "fast_ma": _f(fast_ma.iloc[-1]),
        "slow_ma": _f(slow_ma.iloc[-1]),
        "gap_to_slow": _f(close.iloc[-1] / slow_ma.iloc[-1] - 1),
    }


def _signals(
    passed: list[dict[str, Any]], store: BarStore, pools_file: Path, ledger: Ledger
) -> list[dict[str, Any]]:
    groups = []
    for h in passed:
        reg, test = h["register"], h["test"]
        spec = get_strategy(reg["strategy"])
        params = spec.resolve(test["params"])
        group = {
            "id": reg["id"],
            "title": reg["title"],
            "strategy_kind": reg["strategy"],
            "strategy": spec.describe(params),
            "params": params,
            "tested_range": test["data_range"],
            "demo_data": "demo" in test.get("data_sources", []),
            "items": [],
            "unsupported": None,
        }
        if reg["strategy"] not in ("ma_cross", "global_tsmom", "low_vol_defense"):
            group["unsupported"] = f"策略 {reg['strategy']} 暂不支持在看板上计算信号"
            groups.append(group)
            continue
        try:
            pool = check_pool(reg["id"], reg["pool"], ledger, pools_file)
        except PoolChangedError as exc:
            group["unsupported"] = str(exc)
            groups.append(group)
            continue
        data = store.load(pool.symbols, adjust=reg.get("adjust", "forward"))
        if reg["strategy"] == "ma_cross":
            for symbol in pool.symbols:
                df = data.get(symbol)
                if df is None or df.empty:
                    continue
                _, market = split_symbol(symbol)
                sig = _ma_cross_signal(df["close"], int(params["fast_period"]), int(params["slow_period"]))
                if sig is None:
                    continue
                group["items"].append({
                    "symbol": symbol,
                    **_meta(symbol),
                    "market": market.code,
                    "currency": market.currency,
                    "last_close": _f(df["close"].iloc[-1]),
                    "last_date": df.index[-1].tz_convert(market.tz).date().isoformat(),
                    **sig,
                })
        elif reg["strategy"] == "global_tsmom":
            raw_sigs = compute_global_tsmom_signals(data, pool.symbols, params)
            raw_sigs.sort(key=lambda x: (-x["target_weight"], x["symbol"]))
            for s in raw_sigs:
                group["items"].append({
                    **s,
                    **_meta(s["symbol"]),
                    "last_close": _f(s["last_close"]),
                    "target_weight": _f(s["target_weight"]),
                    "prev_weight": _f(s["prev_weight"]),
                    "excess_ret": _f(s["excess_ret"]),
                    "vol_60d": _f(s["vol_60d"]),
                })
        else:
            raw_sigs = compute_low_vol_defense_signals(data, pool.symbols, params)
            for s in raw_sigs:
                group["items"].append({
                    **s,
                    **_meta(s["symbol"]),
                    "last_close": _f(s["last_close"]),
                    "target_weight": _f(s["target_weight"]),
                    "prev_weight": _f(s["prev_weight"]),
                    "realized_vol": _f(s["realized_vol"]),
                    "trend_ma": _f(s["trend_ma"]),
                    "gap_to_trend": _f(s["gap_to_trend"]),
                })
        groups.append(group)
    return groups


# ---------------------------------------------------------------------- 检验表现


def _weekly(series: pd.Series) -> list[list]:
    """按周取样，减少传给前端的点数。"""
    s = series.dropna()
    if s.empty:
        return []
    s = s / s.iloc[0]
    weekly = s.resample("W-FRI").last().dropna()
    # 首尾两个点按真实日期保留：曲线必须从 1 开始、在最后一天结束
    weekly = weekly[(weekly.index > s.index[0]) & (weekly.index < s.index[-1])]
    weekly = pd.concat([s.iloc[:1], weekly, s.iloc[-1:]])
    return [[ts.date().isoformat(), _f(v)] for ts, v in weekly.items()]


def _performance(
    passed: list[dict[str, Any]], store: BarStore, pools_file: Path, ledger: Ledger
) -> list[dict[str, Any]]:
    """对通过的假设重跑检验段（只读，不写台账），给出权益曲线和指标。"""
    out = []
    for h in passed:
        reg, test = h["register"], h["test"]
        start, end = (pd.Timestamp(d).date() for d in reg["test"])
        try:
            pool = check_pool(reg["id"], reg["pool"], ledger, pools_file)
            result = run_backtest(store, pool, BacktestParams(
                pool=reg["pool"], start=start, end=end, adjust=reg.get("adjust", "forward"),
                strategy=reg["strategy"], strategy_params=test["params"], as_of=test.get("as_of"),
            ))
        except Exception as exc:  # noqa: BLE001
            log.warning("重跑 %s 检验段失败: %s", reg["id"], exc)
            out.append({"id": reg["id"], "title": reg["title"], "error": str(exc), "markets": []})
            continue
        markets = []
        for m in sorted(result.markets, key=lambda m: ("US", "HK").index(m.market)):
            markets.append({
                "market": m.market,
                "currency": m.currency,
                "strategy_curve": _weekly(result.equity_curves[m.market]),
                "bh_curve": _weekly(result.bh_curves[m.market]),
                "metrics": {
                    "total_return": _f(m.total_return), "cagr": _f(m.cagr), "sharpe": _f(m.sharpe, 2),
                    "max_drawdown": _f(m.max_drawdown), "trades": m.trades,
                    "bh_total_return": _f(m.buy_and_hold_return), "bh_cagr": _f(m.bh_cagr),
                    "bh_sharpe": _f(m.bh_sharpe, 2), "bh_max_drawdown": _f(m.bh_max_drawdown),
                },
            })
        out.append({
            "id": reg["id"],
            "title": reg["title"],
            "strategy": get_strategy(reg["strategy"]).describe(get_strategy(reg["strategy"]).resolve(test["params"])),
            "range": [result.first_bar, result.last_bar],
            "demo_data": "demo" in result.data_sources,
            "markets": markets,
        })
    return out


# ---------------------------------------------------------------------- 假设台账


def _ledger_view(ledger: Ledger) -> dict[str, Any]:
    s = ledger_summary(ledger)
    entries = ledger.entries()
    details = {}
    for row in s["hypotheses"]:
        es = [e for e in entries if e["id"] == row["id"]]
        reg = [e for e in es if e["event"] == "register"][-1]
        trains = [e for e in es if e["event"] == "train"]
        tests = [e for e in es if e["event"] == "test"]
        notes = [e for e in es if e["event"] in ("note", "pool_lock")]
        details[row["id"]] = {
            "notes": [
                {"at": n["at"][:10],
                 "text": n["text"] if n["event"] == "note" else f"补录股票清单（{', '.join(n['pool_symbols'])}）：{n['text']}"}
                for n in notes
            ],
            "pool_symbols": locked_pool_symbols(row["id"], ledger),
            "statement": reg["statement"].strip(),
            "prior_exposure": (reg.get("prior_exposure") or "").strip(),
            "pool": reg["pool"],
            "train": reg["train"],
            "test": reg["test"],
            "criteria": reg["criteria"],
            "chosen_params": trains[-1]["best_params"] if trains else None,
            "trials": [
                {"params": t["params"], "score": _f(t["score"], 3)}
                for t in (trains[-1]["trials"] if trains else [])
            ],
            "last_test": None if not tests else {
                "at": tests[-1]["at"],
                "passed": tests[-1]["passed"],
                "retest": tests[-1]["retest"],
                "markets": [
                    {"market": m["market"], "passed": m["passed"], "checks": m["checks"]}
                    for m in tests[-1]["markets"]
                ],
            },
        }
    return {**s, "details": details}


# ---------------------------------------------------------------------- 数据质量


def _data_quality(store: BarStore, pool: Pool) -> dict[str, Any]:
    cov = store.coverage()
    cov = cov[cov["symbol"].isin(pool.symbols)]
    coverage = [
        {
            "symbol": r.symbol, "name": _meta(r.symbol)["name"], "adjust": r.adjust, "bars": int(r.bars),
            "first_date": _iso_date(r.first_date), "last_date": _iso_date(r.last_date), "batches": int(r.batches),
        }
        for r in cov.itertuples()
    ]
    batches = store.con.execute(
        """
        SELECT batch_id, source, adjust, ingested_at_ns, rows_written, rows_rejected, note
        FROM ingest_batches ORDER BY ingested_at_ns DESC LIMIT 8
        """
    ).df()
    issues = store.issues()
    fixed = issues["issue"].str.contains("已修正", na=False)
    recent = issues.merge(
        batches[["batch_id", "ingested_at_ns"]], on="batch_id", how="left"
    ).sort_values(["ingested_at_ns", "symbol", "trade_date"], ascending=[False, True, True]).head(40)
    flags = store.flags(pool.symbols)
    recent_flags = flags.sort_values("trade_date", ascending=False).head(40) if not flags.empty else flags
    return {
        "coverage": coverage,
        "flag_count": len(flags),
        "flags": [
            {"symbol": r.symbol, "trade_date": _iso_date(r.trade_date), "kind": r.kind, "detail": r.detail}
            for r in recent_flags.itertuples()
        ],
        "batches": [
            {
                "batch_id": r.batch_id, "source": r.source, "adjust": r.adjust,
                "ingested_at": pd.Timestamp(r.ingested_at_ns, unit="ns", tz="UTC")
                .tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M"),
                "rows_written": int(r.rows_written), "rows_rejected": int(r.rows_rejected), "note": r.note,
            }
            for r in batches.itertuples()
        ],
        "issue_counts": {"total": len(issues), "fixed": int(fixed.sum()), "rejected": int((~fixed).sum())},
        "recent_issues": [
            {"batch_id": r.batch_id, "symbol": r.symbol,
             "trade_date": None if pd.isna(r.trade_date) else _iso_date(r.trade_date), "issue": r.issue}
            for r in recent.itertuples()
        ],
    }


def _latest_daily(report_dir: Path = Path("results/daily")) -> dict[str, Any] | None:
    """最近一次 prism-trader daily 写的日报（只读）。"""
    if not report_dir.exists():
        return None
    files = sorted(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _recent_runs(path: Path, limit: int = 10) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            r = json.loads(line)
            p = r["params"]
            spec = get_strategy(p.get("strategy", "ma_cross"))
            desc = spec.describe(spec.resolve(p.get("strategy_params")))
        except (KeyError, ValueError, json.JSONDecodeError):
            continue
        rows.append({
            "run_at": pd.Timestamp(r["run_at"]).tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M"),
            "pool": p["pool"],
            "strategy": desc,
            "range": r["data_range"],
            "demo_data": "demo" in r.get("data_sources", []),
            "markets": [
                {"market": m["market"], "total_return": _f(m["total_return"]),
                 "bh_return": _f(m["buy_and_hold_return"]), "max_drawdown": _f(m["max_drawdown"])}
                for m in r["markets"]
            ],
        })
    return list(reversed(rows))


# ---------------------------------------------------------------------- 汇总


def load_dashboard_snapshot(
    db_path: str | Path = Path("data/market.duckdb"),
    pools_file: Path = DEFAULT_POOLS_FILE,
    pool_name: str = "default",
    ledger_path: Path = LEDGER_FILE,
    runs_path: Path = RUNS_FILE,
    paper_dir: Path | None = None,
    risk_file: Path = DEFAULT_RISK_FILE,
) -> dict[str, Any]:
    pool = load_pool(pool_name, pools_file)
    ledger = Ledger(ledger_path)
    now = pd.Timestamp.now(tz="UTC")
    resolved_paper_dir = (
        paper_dir
        if paper_dir is not None
        else (Path(db_path).parent / "paper" if str(db_path) != ":memory:" else Path("data/paper"))
    )

    with BarStore(db_path) as store:
        # 行情展示优先用等比前复权；某只股票还没有时退回长桥前复权
        bars = store.load(pool.symbols, adjust="ratio")
        fallback = [s for s, df in bars.items() if df.empty]
        if fallback:
            bars.update(store.load(fallback, adjust="forward"))
        sources = [s for (s,) in store.con.execute(
            "SELECT DISTINCT source FROM daily_bars WHERE symbol IN (SELECT unnest(?::VARCHAR[]))",
            [pool.symbols],
        ).fetchall()]
        quotes = [q for s in pool.symbols if (q := _quote_row(s, bars.get(s, pd.DataFrame()), now))]
        passed = _passed_hypotheses(ledger)
        signals = _signals(passed, store, pools_file, ledger)
        performance = _performance(passed, store, pools_file, ledger)
        quality = _data_quality(store, pool)
        macro = _macro_overview(store)

    latest_prices = {q["symbol"]: q["last_close"] for q in quotes if q["last_close"] is not None}
    for group in signals:
        for item in group.get("items") or []:
            if item.get("last_close") is not None:
                latest_prices.setdefault(item["symbol"], item["last_close"])
    paper = load_paper_status(paper_dir=resolved_paper_dir, risk_file=risk_file, latest_prices=latest_prices)

    return {
        "meta": {
            "title": "Polaris Market Desk",
            "subtitle": "美港股量化研究看板",
            "generated_at": now.tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M:%S"),
            "pool": pool.name,
            "symbol_count": len(quotes),
            "latest_close": max((q["last_date"] for q in quotes), default=None),
            "markets": {c: MARKETS[c].currency for c in ("US", "HK")},
        },
        "overview": _overview(quotes, sources, macro=macro),
        "signals": signals,
        "performance": performance,
        "ledger": _ledger_view(ledger),
        "watchlist": quotes,
        "runs": _recent_runs(runs_path),
        "data_quality": quality,
        "paper": paper,
        "daily": _latest_daily(Path(db_path).parent.parent / "results" / "daily"
                               if str(db_path) != ":memory:" else Path("results/daily")),
    }
