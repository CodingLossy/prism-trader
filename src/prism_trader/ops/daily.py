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
from prism_trader.paper.engine import execute_plan, resolve_local_account_path
from prism_trader.paper.risk import AuditLog, KillSwitch, RiskGuard, load_risk_config
from prism_trader.pools import DEFAULT_POOLS_FILE, load_pool
from prism_trader.research.hypothesis import Ledger

log = logging.getLogger(__name__)

HISTORY_START = date(2016, 1, 1)
# 一个市场的最新收盘超过这么多天没更新，就提醒（长假会多几天，所以留了余量）
STALE_DAYS = 4
# 备用数据源往回补多少天（长桥断几天也能补上）
FALLBACK_DAYS = 30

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
    xcheck: dict[str, Any] = field(default_factory=dict)
    macro: dict[str, Any] = field(default_factory=dict)
    forward: dict[str, Any] = field(default_factory=dict)
    watch_review: dict[str, Any] = field(default_factory=dict)
    alerts: list[Alert] = field(default_factory=list)
    brief: dict[str, Any] = field(default_factory=dict)
    cohort: dict[str, Any] = field(default_factory=dict)

    @property
    def has_errors(self) -> bool:
        return any(a.level == "错误" for a in self.alerts)

    def add(self, level: str, step: str, message: str) -> None:
        self.alerts.append(Alert(level, step, message))

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "has_errors": self.has_errors}

    def text(self) -> str:
        lines = [f"prism-trader 日报 {self.run_at}", ""]
        if self.brief:
            from prism_trader.brief import lines as brief_lines
            lines.extend(brief_lines(self.brief))
            lines.append("")
        if self.cohort:
            lines.append(f"全量筛选样本 {sum(self.cohort['counts'].values())} 条")
            outside = self.cohort["watch_outside_screen"]
            if outside:
                lines.append("自选中未参加六因子排名的股票　" + "、".join(outside))
        if self.fetched:
            f = self.fetched
            lines.append(f"数据：拉取 {f.get('symbols', 0)} 只，新写入 {f.get('rows_written', 0)} 行，"
                         f"未变化 {f.get('rows_unchanged', 0)} 行，拒绝 {f.get('rows_rejected', 0)} 行")
        if self.fetched.get("source") == "tencent":
            lines.append("  ⚠ 今天的数据来自腾讯备用源（长桥拉取失败）")
        if self.xcheck:
            from prism_trader.data.xcheck import source_label

            x = self.xcheck
            label = source_label(x.get("source", "tencent"))
            lines.append(f"核对：{label}最近 {x['days']} 天，{x['ok']} 只一致，{x['diff']} 只有差异，{x['missing']} 只{label}无数据")
        if self.macro:
            m = self.macro
            lines.append(f"宏观：FRED {m.get('series', 0)} 条序列，新写入 {m.get('rows_written', 0)} 行，未变化跳过 {m.get('rows_skipped', 0)} 行")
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
        if self.forward:
            lines.append(f"前瞻验证共 {self.forward['signals']} 条信号")
            for item in self.forward["stats"]:
                msg = (f"  {item['kind']} 对比 {item['benchmark']} 第 {item['horizon']} 日"
                       f" 已结算 {item['n']} 条，待验证 {item['pending']} 条")
                if item["n"]:
                    msg += f" 正收益率 {item['win_rate']:.1%}，平均超额 {item['mean_excess']:+.2%}"
                lines.append(msg)
        if self.watch_review and self.watch_review.get("total_events"):
            wr = self.watch_review
            lines.append(
                f"\n短线复盘：事件账本总计 {wr['total_events']} 条，"
                f"已结算 {wr['evaluated_events']} 条，待验证 {wr['pending_events']} 条"
            )
            for kind, st in (wr.get("by_kind") or {}).items():
                parts = []
                for h in (1, 3, 5):
                    avg = st.get(f"avg_{h}d")
                    wrate = st.get(f"win_rate_{h}d")
                    n = st.get(f"n_{h}d", 0)
                    if avg is not None and n:
                        parts.append(f"+{h}日 {avg:+.2%} (胜率 {wrate:.0%}, n={n})")
                if parts:
                    lines.append(f"  {kind}（{st['events']} 条）：" + " | ".join(parts))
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


def tencent_fetcher(symbols: list[str], start: date, end: date):
    from prism_trader.data.tencent_source import TencentSource

    source = TencentSource()
    # 腾讯只有可靠的不复权数据；复权序列在入库后按长桥的复权因子顺延（见 _ingest_fetch）
    return {"none": {s: source.daily_bars(s, start, end, "none") for s in symbols}}, {}


def tencent_reference():
    from prism_trader.data.tencent_source import TencentSource

    return TencentSource()


def yahoo_reference():
    from prism_trader.data.yahoo_source import YahooSource

    return YahooSource()


def _ingest_fetch(report: DailyReport, db_path: Path, symbols: list[str], source: str,
                  fetcher: Fetcher, today: date) -> None:
    # 主数据源每天重拉全部历史（前复权会整体变化）；备用源只补最近缺的交易日
    start = HISTORY_START if source == "longbridge" else today - timedelta(days=FALLBACK_DAYS)
    by_adjust, lots = fetcher(symbols, start, today)
    results = []
    with BarStore(db_path) as store:
        if lots:
            store.save_lot_sizes(lots)
        if set(by_adjust) == {"none"}:
            from prism_trader.data.adjust import append_new_days, extend_adjusted

            results.append(append_new_days(store, by_adjust["none"], source=source, note="daily 备用"))
            for adjust in ("forward", "ratio"):
                results.append(extend_adjusted(store, symbols, adjust, source=source, note="daily 备用顺延"))
        else:
            for adjust, bars in by_adjust.items():
                results.append(store.ingest(bars, source=source, adjust=adjust, note="daily"))
            if {"none", "forward"} <= set(by_adjust):
                from prism_trader.data.adjust import derive_ratio

                results.append(derive_ratio(store, symbols, note="daily"))
    report.fetched = {
        "source": source,
        "symbols": len(symbols),
        "rows_written": sum(r.rows_written for r in results),
        "rows_unchanged": sum(r.rows_unchanged for r in results),
        "rows_rejected": sum(r.rows_rejected for r in results),
    }
    issues = [i for r in results for i in r.issues]
    rejected = [i for i in issues if "拒绝" in i[2] or "周末" in i[2] or "没有返回" in i[2]]
    if rejected:
        report.add("警告", "拉取数据", f"{len(rejected)} 条K线被拒绝或缺失，例如 {rejected[0][0]} {rejected[0][1]} {rejected[0][2]}")


def _daily_xcheck(report: DailyReport, db_path: Path, symbols: list[str], today: date, days: int,
                  reference_factory: Callable[[], Any], now: pd.Timestamp) -> None:
    from prism_trader.data.xcheck import fetch_reference, run_xcheck, save_flags, source_label

    start = today - timedelta(days=days)
    ref = reference_factory()
    src_name = getattr(ref, "name", "tencent")
    label = source_label(src_name)
    try:
        with BarStore(db_path) as store:
            errors = fetch_reference(store, ref, symbols, start, today, note="daily xcheck")
            xr = run_xcheck(store, symbols, start=start, end=today, run_at=report.run_at,
                            now_utc=now, fetch_errors=errors, source=src_name)
            save_flags(store, xr)
    except Exception as exc:  # noqa: BLE001
        log.exception("交叉核对失败")
        report.add("提示", "交叉核对", f"{label}核对没有完成：{type(exc).__name__}: {exc}")
        return
    status = [s.status for s in xr.symbols]
    report.xcheck = {
        "days": days,
        "ok": status.count("一致"),
        "diff": status.count("有差异"),
        "missing": status.count(f"{label}无数据") + status.count(f"{label}拉取失败") + status.count(f"{label}数据不全"),
    }
    if src_name != "tencent":
        report.xcheck["source"] = src_name
    for s in xr.symbols:
        if s.status != "有差异":
            continue
        parts = []
        if s.price_mismatch_days:
            x = s.price_samples[0]
            ref_vals = x.get(src_name, x.get("tencent"))
            parts.append(f"{s.price_mismatch_days} 天价格不一致（如 {x['date']} 收盘 长桥 {x['longbridge'][3]} / {label} {ref_vals[3]}）")
        if s.adj_mismatch_days:
            x = s.adj_samples[0]
            parts.append(f"{s.adj_mismatch_days} 天复权收益不一致（如 {x['date']} 差 {x['diff_pct']:.3f}%）")
        if s.only_reference:
            parts.append(f"长桥缺 {len(s.only_reference)} 天（如 {s.only_reference[0]['date']}）")
        if s.only_primary:
            parts.append(f"{label}缺 {len(s.only_primary)} 天")
        report.add("警告", "交叉核对", f"{s.symbol}：{'；'.join(parts)}")
    if errors:
        report.add("提示", "交叉核对", f"{label}拉取失败 {len(errors)} 只，例如 {next(iter(errors.items()))}")


def fred_macro_fetcher(series_ids: tuple[str, ...], start: date, end: date) -> dict[str, list[tuple[date, float]]]:
    from prism_trader.data.fred_source import FredSource

    src = FredSource()
    return {sid: src.fetch_series(sid, start, end) for sid in series_ids}


def _daily_macro(
    report: DailyReport,
    db_path: Path,
    today: date,
    macro_fetcher: Callable[[tuple[str, ...], date, date], dict[str, list[tuple[date, float]]]],
) -> None:
    import os

    from prism_trader.data.fred_source import DEFAULT_FRED_SERIES
    from prism_trader.watch.notify import load_env_file

    if macro_fetcher is fred_macro_fetcher:
        load_env_file()
        if not os.environ.get("FRED_API_KEY", "").strip():
            return
    start = today - timedelta(days=30)
    try:
        fetched = macro_fetcher(DEFAULT_FRED_SERIES, start, today)
        with BarStore(db_path) as store:
            written, skipped = store.ingest_macro(fetched, source="fred")
        report.macro = {"series": len(fetched), "rows_written": written, "rows_skipped": skipped}
    except Exception as exc:  # noqa: BLE001
        log.warning("FRED 宏观数据每日增量刷新失败: %s", exc)
        report.add("提示", "宏观数据", f"FRED 最近 30 天刷新未完成（不影响模拟盘）：{type(exc).__name__}: {exc}")


def _daily_watch_review(report: DailyReport, db_path: Path, watch_journal: Path) -> None:
    if not watch_journal.exists():
        return
    try:
        from prism_trader.watch.journal import (
            evaluate_journal_events,
            load_combined_daily_closes,
            load_journal_events,
        )

        events = load_journal_events(watch_journal)
        if not events:
            return
        syms = sorted({str(e.get("symbol") or "") for e in events if e.get("symbol")})
        closes_path = watch_journal.parent / "watch_daily_closes.json"
        prices = load_combined_daily_closes(syms, db_path=db_path, closes_path=closes_path) if syms else {}
        rev = evaluate_journal_events(events, prices)
        report.watch_review = {
            "total_events": rev["total_events"],
            "evaluated_events": rev["evaluated_events"],
            "pending_events": rev["pending_events"],
            "by_kind": rev["by_kind"],
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("短线事件账本每日复盘失败: %s", exc)
        report.add("提示", "短线复盘", f"短线事件账本复盘未完成（不影响模拟盘）：{type(exc).__name__}: {exc}")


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
    fallback_fetcher: Fetcher | None = None,
    xcheck_days: int = 0,
    reference_factory: Callable[[], Any] = tencent_reference,
    macro_fetcher: Callable[[tuple[str, ...], date, date], dict[str, list[tuple[date, float]]]] | None = fred_macro_fetcher,
    watch_config: Path | None = None,
    watch_journal: Path | None = None,
    today: date | None = None,
    now_utc: pd.Timestamp | None = None,
    report_dir: Path = Path("results/daily"),
    replay_path: Path | None = None,
    screen_pool: Path | None = None,
    verify_screen_moves: bool = False,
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
    watched = []
    if watch_config is not None and watch_config.exists():
        try:
            from prism_trader.watch.config import load_watch_config

            watched = load_watch_config(watch_config).symbols
            symbols += watched
        except Exception as exc:  # noqa: BLE001
            report.add("提示", "短线复盘", f"读取 {watch_config} 失败，跳过短线标的日线同步：{exc}")
    symbols = list(dict.fromkeys(symbols))

    # 2. 拉数据（前复权要重拉全部历史；没变化的行不会重复写入）。长桥失败时改用腾讯备用数据
    fetched_from = None
    if fetcher is not None and symbols:
        attempts = [("longbridge", fetcher)] + ([("tencent", fallback_fetcher)] if fallback_fetcher else [])
        for name, fn in attempts:
            try:
                _ingest_fetch(report, db_path, symbols, name, fn, today)
                fetched_from = name
                if name != "longbridge":
                    report.add("警告", "拉取数据", "今天改用腾讯备用数据：新的不复权价格来自腾讯，复权价格按长桥最后的"
                               "复权因子顺延。期间如有除权除息，要等长桥恢复后才会体现；长桥恢复后自动换回")
                break
            except Exception as exc:  # noqa: BLE001
                log.exception("拉取数据失败（%s）", name)
                more = "，改用腾讯备用数据" if name == "longbridge" and fallback_fetcher else "（继续用本地已有数据）"
                level = "警告" if name == "longbridge" and fallback_fetcher else "错误"
                report.add(level, "拉取数据", f"{name}: {type(exc).__name__}: {exc}{more}")

    # 2b. 用第二数据源核对最近的不复权价格（只做提示，核对源本身出错不算错误）
    if xcheck_days > 0 and fetched_from == "longbridge" and symbols:
        _daily_xcheck(report, db_path, symbols, today, xcheck_days, reference_factory, now)

    # 2c. 若配置了 FRED_API_KEY 且未跳过联网拉取，增量更新最近 30 天官方宏观序列（失败仅提示）
    if fetcher is not None and macro_fetcher is not None:
        _daily_macro(report, db_path, today, macro_fetcher)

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

    # 4. 模拟盘：结算昨天的订单，按今天的信号生成新订单（多假设并行时各用独立本地账本，避免仓位互相覆盖）
    config = load_risk_config(risk_file)
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    guard = RiskGuard(config, ks, audit, ledger)
    isolate_accounts = len(hypo_ids) > 1
    for hid in hypo_ids:
        acct_path = resolve_local_account_path(paper_dir, hid, isolated=isolate_accounts)
        broker = LocalPaperBroker(acct_path, config)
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
                            "risk_budget": next((c for c in o.decision.checks if c["name"] == "risk_budget"), None),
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

    # 5b. 短线事件账本每日收盘自动复盘（只读，不干涉策略模拟盘）
    if watch_journal is not None:
        _daily_watch_review(report, db_path, watch_journal)
        forward_path = watch_journal.with_name("forward.sqlite")
        if forward_path.is_file():
            from prism_trader.forward import review

            try:
                report.forward = review(forward_path, sync=fetcher is longbridge_fetcher)
                if report.forward["issues"]:
                    report.add("警告", "前瞻验证", "部分交易日历或日线不完整，保留待验证状态")
            except Exception as exc:
                report.add("警告", "前瞻验证", f"本次未完成（{type(exc).__name__}）")

    # 6. 写日报
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / today.isoformat()
    from prism_trader import brief, screen

    snapshot = None
    try:
        folder = report_dir.parent / "screens"
        if screen_pool is not None:
            if fetcher is None:
                raise ValueError("offline")
            snapshot, _ = screen.refresh(screen_pool, {"HK": db_path.with_name("hk.sqlite"),
                                                      "US": db_path.with_name("sec.sqlite")}, folder,
                                         verify_moves=verify_screen_moves)
        else:
            snapshot = brief.latest(folder)
    except Exception as exc:
        report.add("警告", "研究简报", f"无法生成排名（{type(exc).__name__}）")
    # Screening and risk status have independent failure modes.
    try:
        halted = ks.status()["active"]
    except Exception as exc:
        halted = None
        report.add("警告", "研究简报", f"无法读取模拟盘熔断状态（{type(exc).__name__}）")
    as_of = now.to_pydatetime() if now_utc is not None else pd.Timestamp.now(tz="UTC").to_pydatetime()
    try:
        report.brief = brief.build(snapshot, as_of, report.forward, halted, db_path.parent)
    except Exception as exc:
        report.add("警告", "研究简报", f"无法复核排名（{type(exc).__name__}）")
        report.brief = brief.build(None, as_of, report.forward, halted)
    brief.attach_replay(report.brief, replay_path)
    if report.brief.get("markets") and snapshot is not None:
        from prism_trader.cohorts import archive
        try:
            report.cohort = archive(db_path.with_name("cohorts.sqlite"), snapshot, report.brief, watched)
        except Exception as exc:
            report.add("警告", "全量筛选归档", f"未写入样本（{type(exc).__name__}）")
    try:
        stem.with_suffix(".html").write_text(brief.page(report.brief), encoding="utf-8")
    except OSError as exc:
        report.add("警告", "研究简报", f"网页写入失败（{type(exc).__name__}）")
    stem.with_suffix(".json").write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    stem.with_suffix(".txt").write_text(report.text(), encoding="utf-8")
    return report
