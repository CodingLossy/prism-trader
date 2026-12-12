"""轻量独立短线盯盘命令行入口（零 pandas/numpy/duckdb/nautilus 依赖）。

适合直接部署到 Muse 个人空间（Secure VM）或任意精简 Python 3.12+ 环境中运行：
    PYTHONPATH=src python -m prism_trader.watch doctor --json
    PYTHONPATH=src python -m prism_trader.watch scan --json
    PYTHONPATH=src python -m prism_trader.watch scan --brief
    PYTHONPATH=src python -m prism_trader.watch scan --news-only --json
    PYTHONPATH=src python -m prism_trader.watch status --json
    PYTHONPATH=src python -m prism_trader.watch brief
    PYTHONPATH=src python -m prism_trader.watch plan --json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from prism_trader.watch.config import (
    DEFAULT_WATCH_FILE,
    DEFAULT_WATCH_STATE,
    load_watch_config,
    remove_stock_plan,
    upsert_stock_plan,
)
from prism_trader.watch.journal import (
    DEFAULT_WATCH_CLOSES,
    DEFAULT_WATCH_JOURNAL,
    evaluate_journal_events,
    format_review_markdown,
    load_combined_daily_closes,
    load_journal_events,
)
from prism_trader.watch.monitor import (
    format_brief_markdown,
    load_watch_snapshot,
    run_doctor,
    scan_once,
)


def _public_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """剔除内部去重索引字段，便于 Agent 与前端空间直接消费。"""
    return {k: v for k, v in snap.items() if k not in ("seen_news_ids", "seen_news_norms", "last_alert_sent")}


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(
        config_path=args.config,
        env_file=args.env_file,
        check_network=args.check_network,
    )
    if args.json:
        _print_json(report)
    else:
        print(f"自检时间: {report['checked_at']}")
        print(f"Python: {report['python_version']} ({'OK' if report['python_ok'] else '需 >=3.12'})")
        print(f"配置文件: {report['config_path']} ({'OK' if report['config_ok'] else report.get('config_error')})")
        if report["symbols"]:
            print(f"监控标的: {', '.join(report['symbols'])}（周期 {report.get('bar_period')}）")
        print(f"Longbridge SDK: {'已安装' if report['longbridge_sdk_installed'] else '未安装（仅可使用 --news-only）'}")
        print(f"Longbridge 凭证: {'已就绪' if report['longbridge_credentials_configured'] else '未配置（仅可使用 --news-only）'}")
        if report.get("notify_channels"):
            print(f"已配置推送渠道: {', '.join(report['notify_channels'])}")
        for name, probe in (report.get("network_probes") or {}).items():
            if probe.get("skipped"):
                print(f"  [跳过] {name}: {probe['reason']}")
            elif probe.get("ok"):
                extra = f"命中 {probe['matched_items']} 条 / {probe['bytes']} B" if "bytes" in probe else f"返回 {probe.get('returned')} 条"
                print(f"  [通过] {name}: {extra} ({probe['latency_ms']} ms)")
            else:
                print(f"  [失败] {name}: {probe.get('error')} ({probe['latency_ms']} ms)")
    ok = bool(report["python_ok"] and report["config_ok"])
    return 0 if ok else 1


def _cmd_scan(args: argparse.Namespace) -> int:
    def _run_one() -> dict[str, Any]:
        snap = scan_once(
            config_path=args.config,
            state_path=args.state,
            journal_path=args.journal,
            env_file=args.env_file,
            notify=args.notify,
            skip_quotes=args.news_only,
            event_db=args.event_db,
        )
        if args.json:
            _print_json(_public_snapshot(snap))
        else:
            print(format_brief_markdown(snap, max_news=args.max_news))
        return snap

    if not args.loop:
        _run_one()
        return 0

    try:
        while True:
            try:
                _run_one()
            except Exception as exc:  # noqa: BLE001
                err = {"error": f"{type(exc).__name__}: {exc}"}
                if args.json:
                    _print_json(err)
                else:
                    print(f"本轮扫描失败: {err['error']}", file=sys.stderr)
            time.sleep(max(10, int(args.interval)))
    except KeyboardInterrupt:
        return 0


def _cmd_status(args: argparse.Namespace) -> int:
    snap = load_watch_snapshot(config_path=args.config, state_path=args.state)
    if args.json:
        _print_json(snap)
    else:
        print(format_brief_markdown(snap, max_news=args.max_news))
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    cfg = load_watch_config(args.config)
    payload = {
        "config_file": str(args.config).replace("\\", "/"),
        "monitor": asdict(cfg.settings),
        "stocks": [
            {
                **asdict(s),
                "market": s.market,
                "currency": s.currency,
            }
            for s in cfg.stocks
        ],
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"配置文件: {payload['config_file']}（周期 {cfg.settings.bar_period}，冷却 {cfg.settings.alert_cooldown_minutes} 分钟）")
        for s in cfg.stocks:
            bz = f"{s.buy_zone[0]}-{s.buy_zone[1]}" if s.buy_zone else "--"
            hold_txt = ""
            if s.holding_shares > 0:
                c_txt = f" @ {s.avg_cost:g}" if s.avg_cost is not None else ""
                hold_txt = f" | 真实持仓 {s.holding_shares} 股{c_txt} {s.currency}"
            print(
                f"  {s.symbol:<8} {s.name:<10} 每手 {s.lot_size:<4} | "
                f"低吸 {bz} / 突破 {s.breakout or '--'} / 止盈 {s.take_profit or '--'} / 止损 {s.stop_loss or '--'} | "
                f"上限 {s.max_notional:,.0f} {s.currency}{hold_txt}"
            )
            if s.thesis:
                print(f"    逻辑: {s.thesis}")
    return 0


def _parse_buy_zone(raw: str | None) -> tuple[float, float] | None:
    if raw is None:
        return None
    parts = [p.strip() for p in raw.replace("~", ",").replace("-", ",").split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"--buy-zone 格式应为 下沿,上沿（例如 190,205），收到 {raw!r}")
    lo, hi = float(parts[0]), float(parts[1])
    if lo <= 0 or hi < lo:
        raise ValueError(f"--buy-zone 区间无效：{lo}, {hi}")
    return (lo, hi)


def _parse_csv_keywords(raw: str | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    items = tuple(x.strip() for x in raw.replace("，", ",").split(",") if x.strip())
    return items or None


def _cmd_plan_set(args: argparse.Namespace) -> int:
    clear_bz = (args.buy_zone or "").strip().lower() in ("none", "clear")
    bz = None if clear_bz else _parse_buy_zone(args.buy_zone)
    cfg, updated, created = upsert_stock_plan(
        args.config,
        args.symbol,
        name=args.name,
        lot_size=args.lot_size,
        buy_zone=bz,
        clear_buy_zone=clear_bz,
        breakout=args.breakout,
        take_profit=args.take_profit,
        stop_loss=args.stop_loss,
        intraday_move_pct=args.move_pct,
        max_notional=args.max_notional,
        thesis=args.thesis,
        search_keywords=_parse_csv_keywords(args.search_keywords),
        match_keywords=_parse_csv_keywords(args.match_keywords),
        holding_shares=args.holding_shares,
        avg_cost=args.avg_cost,
        clear_holding=args.clear_holding,
    )
    payload = {
        "action": "added" if created else "updated",
        "config_file": str(args.config).replace("\\", "/"),
        "stock": {**asdict(updated), "market": updated.market, "currency": updated.currency},
        "total_stocks": len(cfg.stocks),
    }
    if args.json:
        _print_json(payload)
    else:
        verb = "已新增" if created else "已更新"
        bz_txt = f"{updated.buy_zone[0]}-{updated.buy_zone[1]}" if updated.buy_zone else "--"
        hold_txt = ""
        if updated.holding_shares > 0:
            c_txt = f" @ {updated.avg_cost:g}" if updated.avg_cost is not None else ""
            hold_txt = f" | 持仓 {updated.holding_shares} 股{c_txt}"
        print(
            f"{verb} {updated.symbol} {updated.name} | "
            f"低吸 {bz_txt} / 突破 {updated.breakout or '--'} / "
            f"止盈 {updated.take_profit or '--'} / 止损 {updated.stop_loss or '--'}{hold_txt} | "
            f"当前共 {len(cfg.stocks)} 只标的"
        )
    return 0


def _cmd_plan_rm(args: argparse.Namespace) -> int:
    cfg = remove_stock_plan(args.config, args.symbol)
    payload = {
        "action": "removed",
        "symbol": args.symbol.strip().upper(),
        "remaining_symbols": cfg.symbols,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"已移除 {payload['symbol']}，当前剩余标的：{', '.join(cfg.symbols)}")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    events = load_journal_events(args.journal)
    syms = sorted({str(e.get("symbol") or "") for e in events if e.get("symbol")})
    closes_path = args.closes if args.closes is not None else (args.journal.parent / DEFAULT_WATCH_CLOSES.name)
    prices = load_combined_daily_closes(syms, db_path=args.db, closes_path=closes_path) if syms else {}
    review = evaluate_journal_events(events, prices)
    if args.json:
        _print_json(review)
    else:
        print(format_review_markdown(review))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m prism_trader.watch",
        description="prism-trader 轻量短线盯盘与多源实时新闻 CLI（无需回测重依赖）",
    )
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p = sub.add_parser("doctor", help="检查环境、配置、长桥凭证与各新闻通道连通性")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--env-file", type=Path, default=Path(".env"))
    p.add_argument("--check-network", action="store_true", help="实测各新闻接口与长桥行情接口连通性")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p.set_defaults(func=_cmd_doctor)

    p = sub.add_parser("scan", help="执行一次（或循环）行情与多源新闻扫描并更新状态文件")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--state", type=Path, default=DEFAULT_WATCH_STATE)
    p.add_argument("--journal", type=Path, default=DEFAULT_WATCH_JOURNAL, help="事件复盘账本路径（JSONL）")
    p.add_argument("--env-file", type=Path, default=Path(".env"))
    p.add_argument("--event-db", type=Path, help="可选，按来源保存首次发现的事件样本到 SQLite")
    p.add_argument("--news-only", action="store_true", help="仅抓取多源新闻（不调用长桥行情，零凭证可运行）")
    p.add_argument("--notify", action="store_true", help="将本轮新提醒推送到已配置的外部消息渠道")
    p.add_argument("--loop", action="store_true", help="按间隔循环运行")
    p.add_argument("--interval", type=int, default=60, help="循环间隔秒数（默认 60）")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON（默认输出 Markdown 简报）")
    p.add_argument("--brief", action="store_true", help="输出 Markdown 简报（默认模式）")
    p.add_argument("--max-news", type=int, default=10, help="简报中最多展示的新闻条数")
    p.set_defaults(func=_cmd_scan)

    p = sub.add_parser("status", help="只读查看最近一次扫描快照（不发起网络请求）")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--state", type=Path, default=DEFAULT_WATCH_STATE)
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.add_argument("--brief", action="store_true", help="输出 Markdown 简报")
    p.add_argument("--max-news", type=int, default=10)
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("brief", help="只读输出最新 Markdown 盯盘简报（status --brief 快捷别名）")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--state", type=Path, default=DEFAULT_WATCH_STATE)
    p.add_argument("--max-news", type=int, default=10)
    p.set_defaults(func=_cmd_status, json=False, brief=True)

    p = sub.add_parser("plan", help="查看 config/watch.toml 中的当前短线交易计划")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(func=_cmd_plan)

    p = sub.add_parser("plan-set", help="安全更新或新增 config/watch.toml 中的个股短线计划（自动校验后原子写盘）")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--symbol", required=True, help="股票代码，例如 100.HK 或 NVDA.US")
    p.add_argument("--name", help="中文或简称名称")
    p.add_argument("--lot-size", type=int, help="每手股数（港股按真实每手，美股为 1）")
    p.add_argument("--buy-zone", help="计划低吸区间，格式 下沿,上沿（例如 190,205；传 clear 清空）")
    p.add_argument("--breakout", type=float, help="放量突破关注位")
    p.add_argument("--take-profit", type=float, help="目标止盈位")
    p.add_argument("--stop-loss", type=float, help="硬止损位")
    p.add_argument("--move-pct", type=float, help="盘中涨跌幅异动提醒阈值（百分比）")
    p.add_argument("--max-notional", type=float, help="单只计划最大仓位金额")
    p.add_argument("--thesis", help="交易逻辑说明")
    p.add_argument("--search-keywords", help="逗号分隔的新闻搜索关键词")
    p.add_argument("--match-keywords", help="逗号分隔的新闻标题匹配关键词")
    p.add_argument("--holding-shares", type=int, help="当前真实持仓股数（0 表示清空）")
    p.add_argument("--avg-cost", type=float, help="当前真实持仓平均成本价")
    p.add_argument("--clear-holding", action="store_true", help="清空真实持仓股数与成本价")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(func=_cmd_plan_set)

    p = sub.add_parser("plan-rm", help="安全移除 config/watch.toml 中的某只标的（至少保留 1 只）")
    p.add_argument("--config", type=Path, default=DEFAULT_WATCH_FILE)
    p.add_argument("--symbol", required=True, help="要移除的股票代码")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(func=_cmd_plan_rm)

    p = sub.add_parser("review", help="复盘事件账本中各类提醒与新闻触发后 +1/+3/+5 个交易日的收益与胜率")
    p.add_argument("--journal", type=Path, default=DEFAULT_WATCH_JOURNAL, help="事件账本文件路径")
    p.add_argument("--db", type=Path, default=Path("data/market.duckdb"), help="可选本地 DuckDB 行情库路径")
    p.add_argument("--closes", type=Path, default=None, help="可选轻量日线收盘缓存 JSON 路径（默认与账本同目录 watch_daily_closes.json）")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.add_argument("--brief", action="store_true", help="输出 Markdown 复盘报告（默认）")
    p.set_defaults(func=_cmd_review)

    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows 管道可能默认使用 GBK，调用方按 UTF-8 读取。
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        if getattr(args, "json", False):
            _print_json({"error": f"{type(exc).__name__}: {exc}"})
        else:
            print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
