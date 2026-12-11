"""模拟盘与回测对账。

用同一个假设、同一套参数，从模拟盘第一次正式运行的那天起跑一遍回测，
逐笔比较成交（日期、方向、数量、价格）和两边的权益。

两边口径本来就一样（下一交易日开盘成交、同样的开仓金额和手续费），所以：
- 完全对上：说明模拟盘在按检验过的策略执行
- 回测有、模拟盘没有：通常是某天忘了运行，或者风控拦下了订单
- 模拟盘有、回测没有：说明模拟盘逻辑和回测不一致，需要排查
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from prism_trader.backtest.runner import BacktestParams, run_backtest
from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol
from prism_trader.paper.broker import LocalPaperBroker
from prism_trader.paper.engine import resolve_local_account_path
from prism_trader.paper.risk import AuditLog, RiskConfig
from prism_trader.pools import DEFAULT_POOLS_FILE
from prism_trader.research.hypothesis import Ledger, check_pool

PRICE_TOLERANCE = 0.005  # 成交价相对误差在 0.5% 内算一致


@dataclass
class FillCompare:
    symbol: str
    side: str
    fill_date: str
    paper_qty: int | None
    backtest_qty: int | None
    paper_price: float | None
    backtest_price: float | None
    status: str  # 一致 / 数量或价格不同 / 只在模拟盘 / 只在回测

    @property
    def ok(self) -> bool:
        return self.status == "一致"


@dataclass
class ReconcileReport:
    hypothesis_id: str
    start_date: str | None
    end_date: str | None
    fills: list[FillCompare] = field(default_factory=list)
    equity: dict[str, dict[str, float]] = field(default_factory=dict)
    message: str = ""

    @property
    def matched(self) -> int:
        return sum(1 for f in self.fills if f.ok)

    @property
    def mismatched(self) -> list[FillCompare]:
        return [f for f in self.fills if not f.ok]

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "matched": self.matched, "mismatched": len(self.mismatched)}


def _paper_fills(audit: AuditLog, hypothesis_id: str) -> list[dict[str, Any]]:
    return [
        e for e in audit.entries()
        if e.get("event") == "order_filled"
        and e.get("hypothesis_id") == hypothesis_id
        and (e.get("broker") or "local") == "local"
    ]


def _backtest_fills(fills: pd.DataFrame, last_close: pd.Timestamp) -> list[dict[str, Any]]:
    out = []
    for _, f in fills.iterrows():
        ticker, venue = str(f["instrument_id"]).split(".")
        symbol = f"{ticker}.{venue}"
        _, mkt = split_symbol(symbol)
        ts = pd.Timestamp(f["ts_last"])
        if ts >= last_close:
            continue  # 回测结束时的强制平仓（发生在最后一根K线收盘时），模拟盘不会有
        local = ts.tz_convert(mkt.tz)
        out.append({
            "symbol": symbol, "side": str(f["side"]).upper(), "fill_date": local.date().isoformat(),
            "quantity": int(float(f["filled_qty"])), "price": float(f["avg_px"]),
        })
    return out


def reconcile(
    hypothesis_id: str,
    *,
    store: BarStore,
    ledger: Ledger,
    paper_dir: Path,
    config: RiskConfig,
    pools_file: Path = DEFAULT_POOLS_FILE,
) -> ReconcileReport:
    audit = AuditLog(paper_dir / "audit.jsonl")
    runs = [e for e in audit.entries()
            if e.get("event") == "paper_run"
            and e.get("hypothesis_id") == hypothesis_id
            and (e.get("broker") or "local") == "local"
            and e.get("signal_date")]
    if not runs:
        return ReconcileReport(hypothesis_id, None, None, message="模拟盘还没有正式运行过（paper run --execute），无法对账")

    entries = ledger.entries(hypothesis_id)
    reg = [e for e in entries if e["event"] == "register"][-1]
    test = [e for e in entries if e["event"] == "test"][-1]
    pool = check_pool(hypothesis_id, reg["pool"], ledger, pools_file)
    adjust = reg.get("adjust", "forward")
    data = store.load(pool.symbols, adjust=adjust)
    common_last = min(
        df.index.max().tz_convert(split_symbol(s)[1].tz).date()
        for s, df in data.items()
        if not df.empty
    )
    start = min(date.fromisoformat(runs[0]["signal_date"]), common_last)

    params = BacktestParams(
        pool=pool.name, start=start, strategy=reg["strategy"], strategy_params=test["params"],
        adjust=adjust,
        starting_cash={k: int(v) for k, v in config.starting_cash.items()},
        fee_rate={k: str(v) for k, v in config.fee_rate.items()},
        enter_on_start=True,
    )
    result = run_backtest(store, pool, params)
    end = date.fromisoformat(result.last_bar)
    last_close = max(df.index.max() for df in data.values() if not df.empty)
    bt = _backtest_fills(result.fills, last_close)
    paper = _paper_fills(audit, hypothesis_id)

    def key(f: dict) -> tuple:
        return (f["symbol"], f["side"], f["fill_date"])

    bt_map = {key(f): f for f in bt}
    paper_map = {key(f): f for f in paper}
    rows = []
    for k in sorted(set(bt_map) | set(paper_map), key=lambda k: (k[2], k[0], k[1])):
        p, b = paper_map.get(k), bt_map.get(k)
        if p and b:
            same_qty = int(p["quantity"]) == b["quantity"]
            same_px = abs(float(p["price"]) / b["price"] - 1) <= PRICE_TOLERANCE
            status = "一致" if same_qty and same_px else "数量或价格不同"
        else:
            status = "只在模拟盘" if p else "只在回测"
        rows.append(FillCompare(
            symbol=k[0], side=k[1], fill_date=k[2],
            paper_qty=int(p["quantity"]) if p else None, backtest_qty=b["quantity"] if b else None,
            paper_price=float(p["price"]) if p else None, backtest_price=b["price"] if b else None,
            status=status,
        ))

    closes = {s: float(df["close"].iloc[-1]) for s, df in data.items() if not df.empty}
    acct_path = resolve_local_account_path(paper_dir, hypothesis_id)
    paper_snap = LocalPaperBroker(acct_path, config).snapshot(closes)
    equity = {}
    for m in result.markets:
        bt_eq = float(result.equity_curves[m.market].iloc[-1])
        pe = paper_snap.equity[m.market]
        equity[m.market] = {"paper": round(pe, 2), "backtest": round(bt_eq, 2),
                            "diff_pct": round(pe / bt_eq - 1, 4) if bt_eq else 0.0}

    return ReconcileReport(hypothesis_id, start.isoformat(), end.isoformat(), rows, equity)
