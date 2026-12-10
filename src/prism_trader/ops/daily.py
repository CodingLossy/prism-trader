"""每日例行任务：拉数据 → 结算并生成模拟盘订单 → 对账 → 写日报。

设计给 Windows 任务计划程序每天早上自动调用（见 scripts/register-daily-task.ps1），
也可以手动运行 ``prism-trader daily``。

任何一步出问题都不会中断后面的步骤，而是记成一条提醒写进日报；
有"错误"级别的提醒时，命令以非 0 退出，方便定时任务弹出通知。
"""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from prism_trader.data.store import BarStore
from prism_trader.markets import split_symbol
from prism_trader.ops.reconcile import reconcile
from prism_trader.paper.broker import LocalPaperBroker
from prism_trader.paper.engine import execute_plan
from prism_trader.paper.risk import AuditLog, KillSwitch, RiskGuard, load_risk_config
from prism_trader.pools import DEFAULT_POOLS_FILE, load_pool
from prism_trader.research.hypothesis import Ledger

log = logging.getLogger(__name__)

HISTORY_START = date(2016, 1, 1)
# 一个市场的最新收盘超过这么多天没更新，就提醒（长假会多几天，所以留了余量）
STALE_DAYS = 4

# fetcher(symbols, start, end) -> ({复权方式: {symbol: DataFrame}}, {symbol: lot_size})
# 复权方式为 "none" 和 "forward"；两份都有时会自动计算等比前复权 "ratio"
Fetcher = Callable[[list[str], date, date], "tuple[dict[str, dict[str, pd.DataFrame]], dict[str, int]]"]


@dataclass
class Alert:
    level: str  # 错误 / 警告 / 提示
    step: str
    message: str


@dataclass
class DailyReport:
    run_at: str
    fetched: dict[str, Any] = field(default_factory=dict)
    data_freshness: dict[str, Any] = field(default_factory=dict)
    paper: list[dict[str, Any]] = field(default_factory=list)
    reconcile: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(a.level == "错误" for a in self.alerts)

    def add(self, level: str, step: str, message: str) -> None:
        self.alerts.append(Alert(level, step, message))

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "has_errors": self.has_errors}

    def text(self) -> str:
        lines = [f"prism-trader 日报 {self.run_at}", ""]
        if self.fetched:
            f = self.fetched
            lines.append(f"数据：拉取 {f.get('symbols', 0)} 只，新写入 {f.get('rows_written', 0)} 行，"
                         f"未变化 {f.get('rows_unchanged', 0)} 行，拒绝 {f.get('rows_rejected', 0)} 行")
        for m, info in self.data_freshness.items():
            lines.append(f"  {m} 最新收盘 {info['last_date']}（{info['days_since']} 天前）")
        for p in self.paper:
            lines.append(f"\n模拟盘 {p['hypothesis_id']}：结算 {len(p['fills'])} 笔，新订单 {p['submitted']} 笔，"
                         f"被风控拒绝 {p['rejected']} 笔，熔断 {'是' if p['kill_switch_active'] else '否'}")
            for f in p["fills"]:
                lines.append(f"  成交 {f['side']} {f['symbol']} {f['quantity']} 股 @ {f['price']}（{f['fill_date']} 开盘）")
            for s in p["signals"]:
                lines.append(f"  信号 {s['symbol']} {s['state']}（收盘 {s['last_close']}，{s['last_date']}）")
            for o in p["orders"]:
                lines.append(f"  订单 {o['side']} {o['symbol']} {o['quantity']} 股 → {'已提交' if o['approved'] else '拒绝: ' + o['reasons']}")
        for r in self.reconcile:
            if r.get("message"):
                lines.append(f"\n对账 {r['hypothesis_id']}：{r['message']}")
            else:
                lines.append(f"\n对账 {r['hypothesis_id']}（{r['start_date']} 起）：一致 {r['matched']} 笔，不一致 {r['mismatched']} 笔")
                for m, e in r["equity"].items():
                    lines.append(f"  {m} 权益 模拟盘 {e['paper']:,.0f} / 回测 {e['backtest']:,.0f}（差 {e['diff_pct']:+.2%}）")
        if self.alerts:
            lines.append("\n提醒：")
            lines += [f"  [{a.level}] {a.step}：{a.message}" for a in self.alerts]
        else:
            lines.append("\n没有需要处理的提醒。")
        return "\n".join(lines)


def _passed_hypotheses(ledger: Ledger) -> list[str]:
    out = []
    entries = ledger.entries()
    for hid in sorted({e["id"] for e in entries if e["event"] == "register"}):
        tests = [e for e in entries if e["id"] == hid and e["event"] == "test"]
        if tests and tests[-1]["passed"]:
            out.append(hid)
    return out


def longbridge_fetcher(symbols: list[str], start: date, end: date):
    from prism_trader.data.longbridge_source import LongbridgeSource

    source = LongbridgeSource()
    lots = source.lot_sizes(symbols)
    bars = {adj: {s: source.daily_bars(s, start, end, adj) for s in symbols} for adj in ("none", "forward")}
    return bars, lots


def run_daily(
    *,
    db_path: Path,
    ledger_path: Path,
    paper_dir: Path,
    risk_file: Path,
    pools_file: Path = DEFAULT_POOLS_FILE,
    extra_pools: tuple[str, ...] = ("default",),
    hypotheses: list[str] | None = None,
    fetcher: Fetcher | None = longbridge_fetcher,
    today: date | None = None,
    now_utc: pd.Timestamp | None = None,
    report_dir: Path = Path("results/daily"),
) -> DailyReport:
    now = now_utc or pd.Timestamp.now(tz="UTC")
    today = today or now.tz_convert("Asia/Shanghai").date()
    report = DailyReport(run_at=now.tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M 北京时间"))
    ledger = Ledger(ledger_path)
    hypo_ids = hypotheses if hypotheses is not None else _passed_hypotheses(ledger)
    if not hypo_ids:
        report.add("提示", "模拟盘", "台账里没有通过检验的假设，今天只更新数据")

    # 1. 需要更新的股票：额外股票池 + 每个假设登记的股票池
    symbols: list[str] = []
    for name in extra_pools:
        try:
            symbols += load_pool(name, pools_file).symbols
        except KeyError as exc:
            report.add("警告", "拉取数据", str(exc))
    for hid in hypo_ids:
        regs = [e for e in ledger.entries(hid) if e["event"] == "register"]
        if regs:
            symbols += load_pool(regs[-1]["pool"], pools_file).symbols
    symbols = list(dict.fromkeys(symbols))

    # 2. 拉数据（前复权要重拉全部历史；没变化的行不会重复写入）
    if fetcher is not None and symbols:
        try:
            by_adjust, lots = fetcher(symbols, HISTORY_START, today)
            results = []
            with BarStore(db_path) as store:
                store.save_lot_sizes(lots)
                for adjust, bars in by_adjust.items():
                    results.append(store.ingest(bars, source="longbridge", adjust=adjust, note="daily"))
                if {"none", "forward"} <= set(by_adjust):
                    from prism_trader.data.adjust import derive_ratio

                    results.append(derive_ratio(store, symbols, note="daily"))
            report.fetched = {
                "symbols": len(symbols),
                "rows_written": sum(r.rows_written for r in results),
                "rows_unchanged": sum(r.rows_unchanged for r in results),
                "rows_rejected": sum(r.rows_rejected for r in results),
            }
            issues = [i for r in results for i in r.issues]
            rejected = [i for i in issues if "拒绝" in i[2] or "周末" in i[2] or "没有返回" in i[2]]
            if rejected:
                report.add("警告", "拉取数据", f"{len(rejected)} 条K线被拒绝或缺失，例如 {rejected[0][0]} {rejected[0][1]} {rejected[0][2]}")
        except Exception as exc:  # noqa: BLE001
            log.exception("拉取数据失败")
            report.add("错误", "拉取数据", f"{type(exc).__name__}: {exc}（继续用本地已有数据）")

    # 3. 数据新鲜度
    with BarStore(db_path) as store:
        data = store.load(symbols) if symbols else {}
    for code in ("US", "HK"):
        dates = [df.index.max().tz_convert(split_symbol(s)[1].tz).date()
                 for s, df in data.items() if not df.empty and split_symbol(s)[1].code == code]
        if not dates:
            continue
        last = max(dates)
        days = (today - last).days
        report.data_freshness[code] = {"last_date": last.isoformat(), "days_since": days}
        if days > STALE_DAYS:
            report.add("警告", "数据新鲜度", f"{code} 最新收盘是 {last}，已经 {days} 天没更新，模拟盘风控会拒绝下单")

    # 4. 模拟盘：结算昨天的订单，按今天的信号生成新订单
    config = load_risk_config(risk_file)
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    guard = RiskGuard(config, ks, audit, ledger)
    broker = LocalPaperBroker(paper_dir / "local_account.json", config)
    for hid in hypo_ids:
        try:
            with BarStore(db_path) as store:
                plan = execute_plan(hid, store=store, ledger=ledger, broker=broker, risk_guard=guard,
                                    pools_file=pools_file, execute=True, now_utc=now)
            rejected = [o for o in plan.orders if not o.decision.approved]
            report.paper.append({
                "hypothesis_id": hid,
                "kill_switch_active": plan.kill_switch["active"],
                "fills": plan.fills,
                "signals": [{k: s[k] for k in ("symbol", "state", "last_close", "last_date", "changed")} for s in plan.signals],
                "orders": [{"side": o.intent.side, "symbol": o.intent.symbol, "quantity": o.intent.quantity,
                            "approved": o.decision.approved, "reasons": "；".join(o.decision.failed_reasons)}
                           for o in plan.orders],
                "submitted": len(plan.receipts),
                "rejected": len(rejected),
            })
            if plan.kill_switch["active"]:
                report.add("错误", "模拟盘", f"全局熔断已激活（{plan.kill_switch['mode']}）：{plan.kill_switch['reason']}")
            for o in rejected:
                report.add("警告", "模拟盘", f"{hid} {o.intent.side} {o.intent.symbol} 被风控拒绝：{'；'.join(o.decision.failed_reasons)}")
            for f in plan.fills:
                if f["status"] != "FILLED":
                    report.add("警告", "模拟盘", f"{f['side']} {f['symbol']} {f['status']}：{f.get('note', '')}")
        except Exception as exc:  # noqa: BLE001
            log.exception("模拟盘运行失败")
            report.add("错误", "模拟盘", f"{hid}: {type(exc).__name__}: {exc}")

    # 5. 对账
    for hid in hypo_ids:
        try:
            with BarStore(db_path) as store:
                r = reconcile(hid, store=store, ledger=ledger, paper_dir=paper_dir, config=config, pools_file=pools_file)
            report.reconcile.append({"hypothesis_id": hid, **r.to_dict()})
            for f in r.mismatched:
                report.add("警告", "对账", f"{hid} {f.symbol} {f.side} {f.fill_date}：{f.status}"
                           f"（模拟盘 {f.paper_qty}@{f.paper_price}，回测 {f.backtest_qty}@{f.backtest_price}）")
        except Exception as exc:  # noqa: BLE001
            log.exception("对账失败")
            report.add("警告", "对账", f"{hid}: {type(exc).__name__}: {exc}")

    # 6. 写日报
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / today.isoformat()
    stem.with_suffix(".json").write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    stem.with_suffix(".txt").write_text(report.text(), encoding="utf-8")
    return report
