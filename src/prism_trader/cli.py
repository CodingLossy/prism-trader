"""命令行入口：``uv run prism-trader <命令>``。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

import pandas as pd

from prism_trader.data.store import BarStore
from prism_trader.pools import DEFAULT_POOLS_FILE, load_pool

DEFAULT_DB = Path("data/market.duckdb")
RUNS_FILE = Path("results/runs.jsonl")


def _date(text: str) -> date:
    return date.fromisoformat(text)


def cmd_fetch(args: argparse.Namespace) -> int:
    from prism_trader.data.longbridge_source import LongbridgeSource

    pool = load_pool(args.pool, args.pools_file)
    end = args.end or date.today()
    source = LongbridgeSource()

    print(f"查询 {len(pool.symbols)} 只股票的每手股数 ...")
    lots = source.lot_sizes(pool.symbols)

    bars = {}
    for i, symbol in enumerate(pool.symbols, 1):
        print(f"[{i}/{len(pool.symbols)}] 拉取 {symbol} {args.start} ~ {end} ({args.adjust}) ...")
        bars[symbol] = source.daily_bars(symbol, args.start, end, args.adjust)

    with BarStore(args.db) as store:
        store.save_lot_sizes(lots)
        result = store.ingest(bars, source="longbridge", adjust=args.adjust,
                              note=f"pool={pool.name}")
    _print_ingest(result)
    return 0


def cmd_demo_data(args: argparse.Namespace) -> int:
    from prism_trader.data.demo_source import demo_daily_bars

    pool = load_pool(args.pool, args.pools_file)
    end = args.end or date.today()
    bars = {s: demo_daily_bars(s, args.start, end) for s in pool.symbols}
    with BarStore(args.db) as store:
        store.save_lot_sizes({s: pool.lot_size(s) for s in pool.symbols})
        result = store.ingest(bars, source="demo", adjust=args.adjust, note="合成演示数据")
    print("⚠ 写入的是随机生成的假行情，只用于跑通流程")
    _print_ingest(result)
    return 0


def _print_ingest(result) -> None:
    print(f"批次 {result.batch_id}: 写入 {result.rows_written} 行，拒绝 {result.rows_rejected} 行")
    for symbol, d, issue in result.issues[:20]:
        print(f"  - {symbol} {d or ''} {issue}")
    if len(result.issues) > 20:
        print(f"  ... 还有 {len(result.issues) - 20} 条问题，用 `prism-trader coverage --issues` 查看")


def cmd_coverage(args: argparse.Namespace) -> int:
    with BarStore(args.db) as store:
        cov = store.coverage()
        if cov.empty:
            print("本地库是空的。先运行 `prism-trader fetch` 或 `prism-trader demo-data`。")
            return 0
        print(cov.to_string(index=False))
        if args.issues:
            issues = store.issues()
            print(f"\n数据问题 {len(issues)} 条:")
            print(issues.to_string(index=False) if not issues.empty else "（无）")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    from prism_trader.backtest.runner import BacktestParams, record_run, run_backtest

    pool = load_pool(args.pool, args.pools_file)
    params = BacktestParams(
        pool=pool.name,
        start=args.start,
        end=args.end,
        adjust=args.adjust,
        as_of=args.as_of,
        fast_period=args.fast,
        slow_period=args.slow,
    )
    with BarStore(args.db) as store:
        try:
            result = run_backtest(store, pool, params, log_level=args.log_level)
        except RuntimeError as e:
            print(f"错误: {e}")
            return 1

    print(result.summary())
    record_run(result, RUNS_FILE)

    out = Path("results")
    out.mkdir(exist_ok=True)
    stamp = pd.Timestamp.now(tz="UTC").strftime("%Y%m%d-%H%M%S")
    curves = pd.DataFrame(result.equity_curves)
    curves.to_csv(out / f"equity-{stamp}.csv")
    result.fills.to_csv(out / f"fills-{stamp}.csv")
    print(f"\n权益曲线和成交明细已保存到 results/*-{stamp}.csv，本次运行已追加到 {RUNS_FILE}")
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    if not RUNS_FILE.exists():
        print("还没有回测记录。")
        return 0
    lines = RUNS_FILE.read_text(encoding="utf-8").splitlines()
    print(f"共 {len(lines)} 次回测（包括结果不好的，全部保留）:\n")
    for line in lines[-args.last:]:
        r = json.loads(line)
        p = r["params"]
        markets = " | ".join(
            f"{m['market']} {m['total_return']:+.1%} (基准 {m['buy_and_hold_return']:+.1%})"
            for m in r["markets"]
        )
        demo = " [演示数据]" if "demo" in r["data_sources"] else ""
        print(f"{r['run_at'][:19]}  {p['pool']}  均线 {p['fast_period']}/{p['slow_period']}  "
              f"{r['data_range'][0]}~{r['data_range'][1]}  {markets}{demo}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prism-trader", description="美股和港股量化研究系统")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="本地行情库路径")
    parser.add_argument("--pools-file", type=Path, default=DEFAULT_POOLS_FILE)
    sub = parser.add_subparsers(dest="command", required=True)

    def pool_args(p: argparse.ArgumentParser, need_start: bool) -> None:
        p.add_argument("--pool", default="default", help="股票池名字（见 config/pools.toml）")
        p.add_argument("--start", type=_date, required=need_start, help="开始日期 YYYY-MM-DD")
        p.add_argument("--end", type=_date, help="结束日期，默认今天")
        p.add_argument("--adjust", choices=["forward", "none"], default="forward",
                       help="forward=前复权（默认）, none=不复权")

    p = sub.add_parser("fetch", help="从长桥拉取日线存入本地库")
    pool_args(p, need_start=True)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("demo-data", help="生成合成演示数据（不需要长桥账户）")
    pool_args(p, need_start=True)
    p.set_defaults(func=cmd_demo_data)

    p = sub.add_parser("coverage", help="查看本地库的数据覆盖范围")
    p.add_argument("--issues", action="store_true", help="同时列出数据质量问题")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("backtest", help="运行示例回测（双均线）")
    pool_args(p, need_start=False)
    p.add_argument("--fast", type=int, default=20, help="快线周期")
    p.add_argument("--slow", type=int, default=60, help="慢线周期")
    p.add_argument("--as-of", help="只用这个时刻（UTC）之前入库的数据，例如 2026-01-01T00:00")
    p.add_argument("--log-level", default="ERROR", help="Nautilus 日志级别")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("runs", help="查看历次回测记录")
    p.add_argument("--last", type=int, default=20)
    p.set_defaults(func=cmd_runs)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
