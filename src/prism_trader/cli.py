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
        strategy="ma_cross",
        strategy_params={"fast_period": args.fast, "slow_period": args.slow},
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
    from prism_trader.backtest.strategies import get_strategy

    for line in lines[-args.last:]:
        r = json.loads(line)
        p = r["params"]
        try:
            spec = get_strategy(p.get("strategy", "ma_cross"))
            desc = spec.describe(spec.resolve(p.get("strategy_params")))
        except (KeyError, ValueError):
            desc = "（旧版记录）"
        markets = " | ".join(
            f"{m['market']} {m['total_return']:+.1%} (基准 {m['buy_and_hold_return']:+.1%})"
            for m in r["markets"]
        )
        demo = " [演示数据]" if "demo" in r["data_sources"] else ""
        print(f"{r['run_at'][:19]}  {p['pool']}  {desc}  "
              f"{r['data_range'][0]}~{r['data_range'][1]}  {markets}{demo}")
    return 0


def _hypo_ctx(args: argparse.Namespace):
    from prism_trader.research import hypothesis as hy

    return hy, hy.Ledger(args.ledger)


def cmd_hypo_register(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    h = hy.find_hypothesis(args.id, args.dir)
    rec = hy.register(h, ledger)
    print(f"已登记 {h.id}「{h.title}」，内容哈希 {rec['hash']}")
    print(f"参数组合 {len(h.grid())} 个 | 训练段 {h.train[0]} ~ {h.train[1]} | 检验段 {h.test[0]} ~ {h.test[1]}")
    print("从现在起这个文件不能再改。建议马上提交到 Git，让登记时间有据可查：")
    print(f"  git add {h.path} {args.ledger} && git commit -m \"登记假设 {h.id}\"")
    return 0


def cmd_hypo_train(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    h = hy.find_hypothesis(args.id, args.dir)
    print(f"训练 {h.id}：{len(h.grid())} 组参数，只用训练段 {h.train[0]} ~ {h.train[1]} ...")
    with BarStore(args.db) as store:
        rec = hy.train(h, store, ledger, as_of=args.as_of, pools_file=args.pools_file)
    print(f"\n按训练段{rec['selection_metric']}排序（第 {rec['train_number']} 次训练）:")
    for t in rec["trials"]:
        mk = " | ".join(f"{m['market']} 夏普 {m['sharpe']:.2f} 年化 {m['cagr']:+.1%}" for m in t["markets"])
        mark = "  ← 选中" if t["params"] == rec["best_params"] else ""
        print(f"  {t['params']}  得分 {t['score']:.3f}  ({mk}){mark}")
    print(f"\n检验段会使用参数 {rec['best_params']}。确认后运行 `prism-trader hypo test {h.id}`（只能跑一次）")
    return 0


def cmd_hypo_test(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    h = hy.find_hypothesis(args.id, args.dir)
    with BarStore(args.db) as store:
        rec = hy.test(h, store, ledger, as_of=args.as_of, force=args.force, pools_file=args.pools_file)
    flag = "（⚠ 重复检验）" if rec["retest"] else ""
    if "demo" in rec["data_sources"]:
        print("⚠ 使用了合成的演示数据，结论没有意义，只用于验证流程")
    print(f"{h.id}「{h.title}」样本外检验{flag}: 参数 {rec['params']} | 区间 {rec['data_range'][0]} ~ {rec['data_range'][1]}")
    for m in rec["markets"]:
        print(f"\n[{m['market']}] {'通过' if m['passed'] else '失败'}")
        for c in m["checks"]:
            print(f"  {'✓' if c['passed'] else '✗'} {c['detail']}")
    print(f"\n结论: {'通过' if rec['passed'] else '失败'}（已写入台账 {args.ledger}，无论成败都保留）")
    return 0


def cmd_hypo_list(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    s = hy.summary(ledger)
    if not s["hypotheses"]:
        print(f"台账是空的。在 {args.dir} 下写假设文件，然后 `prism-trader hypo register <编号>`")
        return 0
    for r in s["hypotheses"]:
        extra = (f"，重复检验 {r['retests']} 次" if r["retests"] else "") + ("，演示数据" if r["demo_data"] else "")
        print(f"{r['id']}  {r['status']:<8} 登记 {r['registered']}  试验 {r['trials']} 组{extra}  {r['title']}")
    print(f"\n共登记 {len(s['hypotheses'])} 个假设，已检验 {s['tested']} 个，通过 {s['passed']} 个，"
          f"累计试验 {s['total_trials']} 组参数")
    if s["total_trials"] >= 20:
        print("提醒：试验次数越多，碰巧通过一个的概率越大，看通过的结果时要把总试验数考虑进去")
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    from prism_trader.dashboard.server import run_dashboard_server

    run_dashboard_server(
        db_path=args.db,
        pools_file=args.pools_file,
        pool_name=args.pool,
        host=args.host,
        port=args.port,
        open_browser=args.open,
    )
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

    hp = sub.add_parser("hypo", help="假设登记与样本外检验")
    hp.add_argument("--dir", type=Path, default=Path("research/hypotheses"), help="假设文件目录")
    hp.add_argument("--ledger", type=Path, default=Path("research/ledger.jsonl"), help="台账文件")
    hsub = hp.add_subparsers(dest="hypo_command", required=True)
    for name, func, text in [
        ("register", cmd_hypo_register, "登记假设，锁定文件内容"),
        ("train", cmd_hypo_train, "在训练段上搜索参数"),
        ("test", cmd_hypo_test, "用选出的参数在检验段上跑一次并判定"),
    ]:
        q = hsub.add_parser(name, help=text)
        q.add_argument("id", help="假设编号，例如 H001")
        if name != "register":
            q.add_argument("--as-of", help="只用这个时刻（UTC）之前入库的数据")
        if name == "test":
            q.add_argument("--force", action="store_true", help="强制重复检验（会在台账里标记）")
        q.set_defaults(func=func)
    q = hsub.add_parser("list", help="查看台账总览")
    q.set_defaults(func=cmd_hypo_list)

    p = sub.add_parser("runs", help="查看历次回测记录")
    p.add_argument("--last", type=int, default=20)
    p.set_defaults(func=cmd_runs)

    p = sub.add_parser("dashboard", help="启动 Polaris 风格本地网页看板")
    p.add_argument("--pool", default="default", help="股票池名字（见 config/pools.toml）")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p.add_argument("--open", action="store_true", help="启动后自动打开系统浏览器")
    p.set_defaults(func=cmd_dashboard)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as e:  # noqa: BLE001
        from prism_trader.research.hypothesis import HypothesisError

        if isinstance(e, (HypothesisError, KeyError, ValueError, RuntimeError)):
            print(f"错误: {e}")
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())
