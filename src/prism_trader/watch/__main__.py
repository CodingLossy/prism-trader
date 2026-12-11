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

from prism_trader.watch.config import DEFAULT_WATCH_FILE, DEFAULT_WATCH_STATE, load_watch_config
from prism_trader.watch.journal import (
    DEFAULT_WATCH_JOURNAL,
    evaluate_journal_events,
    format_review_markdown,
    load_daily_closes_from_duckdb,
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
    return {k: v for k, v in snap.items() if k not in ("seen_news_ids", "last_alert_sent")}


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
            print(
                f"  {s.symbol:<8} {s.name:<10} 每手 {s.lot_size:<4} | "
                f"低吸 {bz} / 突破 {s.breakout or '--'} / 止盈 {s.take_profit or '--'} / 止损 {s.stop_loss or '--'} | "
                f"上限 {s.max_notional:,.0f} {s.currency}"
            )
            if s.thesis:
                print(f"    逻辑: {s.thesis}")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    events = load_journal_events(args.journal)
    syms = sorted({str(e.get("symbol") or "") for e in events if e.get("symbol")})
    prices = load_daily_closes_from_duckdb(syms, args.db) if syms else {}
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

    p = sub.add_parser("review", help="复盘事件账本中各类提醒与新闻触发后 +1/+3/+5 个交易日的收益与胜率")
    p.add_argument("--journal", type=Path, default=DEFAULT_WATCH_JOURNAL, help="事件账本文件路径")
    p.add_argument("--db", type=Path, default=Path("data/market.duckdb"), help="可选本地 DuckDB 行情库路径")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.add_argument("--brief", action="store_true", help="输出 Markdown 复盘报告（默认）")
    p.set_defaults(func=_cmd_review)

    return parser


def main(argv: list[str] | None = None) -> int:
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
