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


def _make_source(name: str):
    if name == "tencent":
        from prism_trader.data.tencent_source import TencentSource

        return TencentSource()
    from prism_trader.data.longbridge_source import LongbridgeSource

    return LongbridgeSource()


def cmd_fetch(args: argparse.Namespace) -> int:
    pool = load_pool(args.pool, args.pools_file)
    end = args.end or date.today()
    if args.source == "tencent":
        return _fetch_tencent_fallback(args, pool, end)

    source = _make_source(args.source)
    print(f"查询 {len(pool.symbols)} 只股票的每手股数 ...")
    lots = source.lot_sizes(pool.symbols)

    # 默认两份都拉：不复权 + 前复权，再在本地算等比前复权（港股分红的正确处理）
    adjusts = ["none", "forward"] if args.adjust == "all" else [args.adjust]
    with BarStore(args.db) as store:
        store.save_lot_sizes(lots)
        for adjust in adjusts:
            bars = {}
            for i, symbol in enumerate(pool.symbols, 1):
                print(f"[{i}/{len(pool.symbols)}] 拉取 {symbol} {args.start} ~ {end} ({adjust}) ...")
                bars[symbol] = source.daily_bars(symbol, args.start, end, adjust)
            result = store.ingest(bars, source=args.source, adjust=adjust, note=f"pool={pool.name}")
            print(f"\n[{adjust}] ", end="")
            _print_ingest(result)
        if args.adjust == "all":
            from prism_trader.data.adjust import derive_ratio

            result = derive_ratio(store, pool.symbols, note=f"pool={pool.name}")
            print("\n[ratio 等比前复权] ", end="")
            _print_ingest(result)
    return 0


def _fetch_tencent_fallback(args: argparse.Namespace, pool, end: date) -> int:
    from prism_trader.data.adjust import append_new_days, extend_adjusted

    print("使用腾讯备用数据：只补库里还没有的新交易日的不复权价格，已有历史不改动；\n"
          "前复权和等比复权按长桥最后一次的复权因子顺延。长桥恢复后重新 fetch 即可完全换回。\n")
    source = _make_source("tencent")
    bars = {}
    for i, symbol in enumerate(pool.symbols, 1):
        print(f"[{i}/{len(pool.symbols)}] 拉取 {symbol} {args.start} ~ {end} (none) ...")
        bars[symbol] = source.daily_bars(symbol, args.start, end, "none")
    with BarStore(args.db) as store:
        result = append_new_days(store, bars, source="tencent", note=f"pool={pool.name} 备用")
        print("\n[none] ", end="")
        _print_ingest(result)
        for adjust in ("forward", "ratio"):
            result = extend_adjusted(store, pool.symbols, adjust, source="tencent", note=f"pool={pool.name} 备用顺延")
            print(f"\n[{adjust} 顺延] ", end="")
            _print_ingest(result)
    return 0


def cmd_fetch_macro(args: argparse.Namespace) -> int:
    from prism_trader.data.fred_source import DEFAULT_FRED_SERIES, FRED_MACRO_CATALOG, FredSource

    series_ids = [s.strip().upper() for s in (args.series or DEFAULT_FRED_SERIES)]
    end = args.end or date.today()
    src = FredSource()
    fetched: dict[str, list[tuple[date, float]]] = {}
    for i, sid in enumerate(series_ids, 1):
        meta = FRED_MACRO_CATALOG.get(sid)
        label = f"{sid} ({meta.name})" if meta else sid
        print(f"[{i}/{len(series_ids)}] 拉取 FRED {label} {args.start} ~ {end} ...")
        pairs = src.fetch_series(sid, args.start, end)
        fetched[sid] = pairs
        if pairs:
            print(f"  收到 {len(pairs)} 条（{pairs[0][0]} ~ {pairs[-1][0]}，最新 {pairs[-1][1]}）")
        else:
            print("  警告：未返回任何有效观测值")
    with BarStore(args.db) as store:
        written, skipped = store.ingest_macro(fetched, source="fred")
    print(f"\n[FRED 宏观序列] 写入 {written} 行，未变化跳过 {skipped} 行")
    return 0


def cmd_xcheck(args: argparse.Namespace) -> int:
    from datetime import timedelta

    from prism_trader.data.xcheck import fetch_reference, run_xcheck, save_flags, save_report

    pool = load_pool(args.pool, args.pools_file)
    end = args.end or date.today()
    start = args.start if args.recent is None else end - timedelta(days=args.recent)
    errors: dict[str, str] = {}
    with BarStore(args.db) as store:
        if not args.skip_fetch:
            if args.source == "yahoo":
                from prism_trader.data.yahoo_source import YahooSource

                ref_source = YahooSource()
            else:
                from prism_trader.data.tencent_source import TencentSource

                ref_source = TencentSource()
            errors = fetch_reference(store, ref_source, pool.symbols, start, end,
                                     note=f"xcheck({args.source}) pool={pool.name}", progress=print)
        report = run_xcheck(store, pool.symbols, start=start, end=end,
                            run_at=pd.Timestamp.now(tz="Asia/Shanghai").strftime("%Y-%m-%d %H:%M 北京时间"),
                            fetch_errors=errors, source=args.source)
        n_flags = save_flags(store, report)
    print()
    print(report.text())
    print(f"\n已记录 {n_flags} 个可疑数据点（回测、假设检验时会提醒；`coverage --issues` 查看）")
    path = save_report(report, Path("results/xcheck"), date.today())
    print(f"\n报告已保存到 {path}")
    return 0


def cmd_demo_data(args: argparse.Namespace) -> int:
    from prism_trader.data.demo_source import demo_daily_bars

    pool = load_pool(args.pool, args.pools_file)
    end = args.end or date.today()
    bars = {s: demo_daily_bars(s, args.start, end) for s in pool.symbols}
    # 演示数据没有分红，三种复权口径完全相同
    adjusts = ["none", "forward", "ratio"] if args.adjust == "all" else [args.adjust]
    with BarStore(args.db) as store:
        store.save_lot_sizes({s: pool.lot_size(s) for s in pool.symbols})
        for adjust in adjusts:
            result = store.ingest(bars, source="demo", adjust=adjust, note="合成演示数据")
    print("注意：写入的是随机生成的假行情，只用于跑通流程")
    _print_ingest(result)
    return 0


def _print_ingest(result) -> None:
    print(f"批次 {result.batch_id}: 写入 {result.rows_written} 行，未变化跳过 {result.rows_unchanged} 行，拒绝 {result.rows_rejected} 行")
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
        ref = store.coverage(reference=True)
        if not ref.empty:
            print("\n核对数据（只用于 xcheck，不参与回测）:")
            print(ref.to_string(index=False))
        if args.issues:
            issues = store.issues()
            print(f"\n数据问题 {len(issues)} 条:")
            print(issues.to_string(index=False) if not issues.empty else "（无）")
            flags = store.flags()
            print(f"\n交叉核对标记的可疑数据 {len(flags)} 条（prism-trader xcheck 生成）:")
            print(flags[["symbol", "trade_date", "kind", "detail"]].to_string(index=False) if not flags.empty else "（无）")
    return 0


def _warn_flags(store: BarStore, symbols: list[str], start: date | None, end: date | None, label: str) -> None:
    """数据区间里有交叉核对标记的可疑数据时提醒（不影响结果，只是让你知道）。"""
    from prism_trader.data.xcheck import flags_summary

    flags = store.flags(symbols, start, end)
    if flags.empty:
        return
    print(f"\n注意：{label}的数据里有 {len(flags)} 个交叉核对标记的可疑数据点（长桥和腾讯不一致，或长桥缺这一天）：")
    for line in flags_summary(flags):
        print(f"  {line}")
    print("  单日差异对均线类策略影响很小；结论接近临界值时，留意这些日子。详情：prism-trader coverage --issues")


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
    with BarStore(args.db) as store:
        _warn_flags(store, pool.symbols, args.start, args.end, "本次回测")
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
    rec = hy.register(h, ledger, args.pools_file)
    print(f"已登记 {h.id}「{h.title}」，内容哈希 {rec['hash']}")
    print(f"参数组合 {len(h.grid())} 个 | 训练段 {h.train[0]} ~ {h.train[1]} | 检验段 {h.test[0]} ~ {h.test[1]}")
    print(f"股票池 {h.pool} 已锁定: {', '.join(rec['pool_symbols'])}")
    print("从现在起这个文件不能再改。建议马上提交到 Git，让登记时间有据可查：")
    print(f"  git add {h.path} {args.ledger} && git commit -m \"登记假设 {h.id}\"")
    return 0


def cmd_hypo_train(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    h = hy.find_hypothesis(args.id, args.dir)
    print(f"训练 {h.id}：{len(h.grid())} 组参数，只用训练段 {h.train[0]} ~ {h.train[1]} ...")
    with BarStore(args.db) as store:
        rec = hy.train(h, store, ledger, as_of=args.as_of, pools_file=args.pools_file)
        _warn_flags(store, load_pool(h.pool, args.pools_file).symbols, h.train[0], h.train[1], "训练段")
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
        _warn_flags(store, load_pool(h.pool, args.pools_file).symbols, h.test[0], h.test[1], "检验段")
    flag = "（重复检验）" if rec["retest"] else ""
    if "demo" in rec["data_sources"]:
        print("注意：使用了合成的演示数据，结论没有意义，只用于验证流程")
    print(f"{h.id}「{h.title}」样本外检验{flag}: 参数 {rec['params']} | 区间 {rec['data_range'][0]} ~ {rec['data_range'][1]}")
    for m in rec["markets"]:
        print(f"\n[{m['market']}] {'通过' if m['passed'] else '失败'}")
        for c in m["checks"]:
            print(f"  {'[OK]' if c['passed'] else '[X]'} {c['detail']}")
    print(f"\n结论: {'通过' if rec['passed'] else '失败'}（已写入台账 {args.ledger}，无论成败都保留）")
    return 0


def cmd_hypo_note(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    rec = hy.add_note(args.id, args.text, ledger)
    print(f"已给 {rec['id']} 追加备注（{rec['at']}）：{rec['text']}")
    print("记得提交到 Git：git add research && git commit")
    return 0


def cmd_hypo_lock_pool(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    rec = hy.lock_pool(args.id, ledger, args.pools_file, note=args.note)
    print(f"已为 {rec['id']} 补录股票池 {rec['pool']}: {', '.join(rec['pool_symbols'])}")
    print("记得提交到 Git：git add research && git commit")
    return 0


def cmd_hypo_list(args: argparse.Namespace) -> int:
    hy, ledger = _hypo_ctx(args)
    s = hy.summary(ledger)
    if not s["hypotheses"]:
        print(f"台账是空的。在 {args.dir} 下写假设文件，然后 `prism-trader hypo register <编号>`")
        return 0
    for r in s["hypotheses"]:
        extra = (f"，重复检验 {r['retests']} 次" if r["retests"] else "") + ("，演示数据" if r["demo_data"] else "")
        extra += f"，备注 {r['notes']} 条" if r.get("notes") else ""
        print(f"{r['id']}  {r['status']:<8} 登记 {r['registered']}  试验 {r['trials']} 组{extra}  {r['title']}")
    print(f"\n共登记 {len(s['hypotheses'])} 个假设，已检验 {s['tested']} 个，通过 {s['passed']} 个，"
          f"累计试验 {s['total_trials']} 组参数")
    if s["total_trials"] >= 20:
        print("提醒：试验次数越多，碰巧通过一个的概率越大，看通过的结果时要把总试验数考虑进去")
    return 0


def _daily(args):
    from prism_trader.data.daily import daily_source

    return daily_source(args.daily_file, args.daily_source, args.daily_adjust)


def cmd_daily_sync(args):
    from prism_trader.data.byok import sync

    info = sync(args.provider, args.symbol, args.start, args.end, args.output, args.replace)
    print(json.dumps(info, ensure_ascii=False))
    return 0


def cmd_agent_daily(args):
    import sqlite3

    from prism_trader.ops.agent_daily import poll

    try:
        report = poll(args.market, args.db, args.pools_file, args.mode)
    except sqlite3.Error as exc:
        raise ValueError("任务状态库繁忙或不可用，请稍后检查") from exc
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return int(report["status"] == "failed" or
               any(state != "sent" for state in report.get("notifications", {}).values()))


def cmd_agent_review(args):
    from prism_trader.research.agent_review import review

    report = review(args.market, details=args.details)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


def cmd_agent_performance(args):
    from prism_trader.research.agent_validation import performance

    print(json.dumps(performance(args.market), ensure_ascii=False, allow_nan=False, indent=2))
    return 0


def cmd_agent_backtest(args):
    from prism_trader.research.agent_validation import backtest
    from prism_trader.research.radar import BENCHMARKS

    pool = load_pool(args.pool or "default", args.pools_file) if args.pool or args.market == "HK" else None
    symbols = args.symbol
    if args.pool:
        symbols = [s for s in pool.symbols if s.endswith("." + args.market) and s != BENCHMARKS[args.market]]
    report = backtest(args.db, _daily(args), args.market, symbols, pool.lot_sizes if pool else {},
                      args.start, args.split, args.end, pd.Timestamp.now(tz="UTC"))
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


def cmd_agent_paper(args):
    from prism_trader.paper.agent import chart, settle, status

    if args.settle:
        lots = load_pool(args.pool, args.pools_file).lot_sizes if args.market == "HK" else {}
        report = settle(args.db, _daily(args), args.market, lots, pd.Timestamp.now(tz="UTC"))
    else:
        report = status(args.market)
        if args.chart:
            try:
                chart(report, args.chart)
            except FileExistsError:
                raise ValueError("图表文件已存在，请指定新文件名") from None
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


def cmd_daily_agent(args):
    from prism_trader.research.agent import run
    from prism_trader.research.radar import BENCHMARKS

    symbols = args.symbol
    if args.pool:
        if not args.market:
            raise ValueError("使用股票池时请指定 --market US 或 HK")
        pool = load_pool(args.pool, args.pools_file)
        symbols = [s for s in pool.symbols if s.endswith("." + args.market) and s != BENCHMARKS[args.market]]
    elif args.market:
        raise ValueError("--market 仅用于筛选股票池，指定代码时自动判断市场")
    report = run(args.db, _daily(args), symbols, None if args.preview else Path("results/agent"))
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


def cmd_daily_check(args):
    import pandas as pd

    daily = _daily(args)
    _, _, info = daily.load(args.db, list(daily.bars), as_of=pd.Timestamp.now(tz="UTC"))
    print(json.dumps(info, ensure_ascii=False))
    return int(info["available"] != info["requested"])


def cmd_event_study(args: argparse.Namespace) -> int:
    from prism_trader.research.event_study import run

    result = run(args.db, args.symbol, args.form, mapping=args.mapping, daily=_daily(args))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "available" else 1


def cmd_radar(args: argparse.Namespace) -> int:
    from prism_trader.research.radar import BENCHMARKS, run

    markets = list(BENCHMARKS) if args.market == "ALL" else [args.market]
    pool = load_pool(args.pool, args.pools_file)
    report = run(args.db, pool.symbols, markets, args.end, args.validate, daily=_daily(args))
    report["pool"] = pool.name
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return int(all(group["status"] == "unavailable" for group in report["markets"].values()))


def _read_unique_json_mapping(path: Path):
    def unique_pairs(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("输入文件含重复键名")
        return dict(pairs)

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_pairs)


def cmd_portfolio_risk(args: argparse.Namespace) -> int:
    from prism_trader.research.portfolio import run

    if args.weights:
        weights = _read_unique_json_mapping(args.weights)
    else:
        symbols = load_pool(args.pool or "global_multi_asset", args.pools_file).symbols
        if not symbols or len(symbols) != len(set(symbols)):
            raise ValueError("股票池为空或含重复代码")
        weights = {symbol: 1/len(symbols) for symbol in symbols}
    shocks = _read_unique_json_mapping(args.shocks) if args.shocks else None
    if args.shocks and shocks is None:
        raise ValueError("情景输入不能为空")
    result = run(args.db, weights, args.end, args.window, shocks, daily=_daily(args))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "ok" else 1


def cmd_portfolio_stress(args: argparse.Namespace) -> int:
    from prism_trader.research.portfolio import run_stress

    if args.weights:
        weights = _read_unique_json_mapping(args.weights)
    else:
        symbols = load_pool(args.pool or "global_multi_asset", args.pools_file).symbols
        if not symbols or len(symbols) != len(set(symbols)):
            raise ValueError("股票池为空或含重复代码")
        weights = {symbol: 1/len(symbols) for symbol in symbols}
    try:
        windows = tuple(int(part.strip()) for part in args.windows.split(",") if part.strip())
    except ValueError as exc:
        raise ValueError("windows 必须为逗号分隔的正整数") from exc
    episodes = json.loads(args.episodes.read_text(encoding="utf-8-sig")) if args.episodes else None
    result = run_stress(args.db, weights, args.end, windows=windows, episodes=episodes, daily=_daily(args))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "ok" else 1


def cmd_portfolio_compare(args: argparse.Namespace) -> int:
    from prism_trader.research.portfolio import run_compare

    portfolios = _read_unique_json_mapping(args.portfolios)
    shocks = _read_unique_json_mapping(args.shocks) if args.shocks else None
    if args.shocks and shocks is None:
        raise ValueError("情景输入不能为空")
    result = run_compare(args.db, portfolios, args.end, window=args.window, shocks=shocks, daily=_daily(args))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "ok" else 1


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


def _build_paper_broker(broker_name: str, paper_dir: Path, risk_config, *, hypothesis_id: str | None = None, isolated: bool = False):
    from prism_trader.paper.broker import LocalPaperBroker, LongbridgePaperBroker
    from prism_trader.paper.engine import resolve_local_account_path

    if broker_name == "local":
        return LocalPaperBroker(resolve_local_account_path(paper_dir, hypothesis_id, isolated=isolated), risk_config)
    if broker_name == "longbridge":
        return LongbridgePaperBroker(paper_dir / "longbridge_peaks.json", limit_buffer=risk_config.longbridge_limit_buffer)
    raise ValueError(f"不支持的模拟盘通道: {broker_name}")


def _print_plan(plan) -> None:
    ks = plan.kill_switch
    ks_label = f"已熔断（{ks['mode']}：{ks['reason']}）" if ks["active"] else "正常"
    print(f"假设: {plan.hypothesis_id} | 策略: {plan.strategy} | 股票池: {plan.pool} | 通道: {plan.broker}")
    print(f"全局熔断状态: {ks_label}")
    for m in ("US", "HK"):
        cur = "USD" if m == "US" else "HKD"
        print(
            f"  [{m}] 现金 {plan.account.cash[m]:,.2f} {cur} | "
            f"总权益 {plan.account.equity[m]:,.2f} {cur} | 回撤 {plan.account.drawdown[m]:.1%}"
        )
    if plan.fills:
        print(f"\n本次结算的待成交订单 ({len(plan.fills)} 笔，按下一交易日开盘价):")
        for f in plan.fills:
            extra = f"（申报 {f['requested_quantity']}）" if f["quantity"] != f["requested_quantity"] else ""
            print(f"  {f['status']:<16} {f['side']:<4} {f['symbol']:<8} {f['quantity']} 股{extra} "
                  f"@ {f['price']:.2f}（{f['fill_date']} 开盘）{f.get('note', '')}")
    pending = plan.account.pending_orders
    if pending:
        print(f"\n仍在等待开盘成交的订单 ({len(pending)} 笔，行情库更新到下一交易日后再运行 run --execute 结算):")
        for o in pending:
            print(f"  {o['side']:<4} {o['symbol']:<8} {o['quantity']} 股（信号日 {o['trade_date']}）")
    print(f"\n最新信号 ({len(plan.signals)} 只):")
    for s in plan.signals:
        if "slow_ma" in s:
            detail = f"慢线 {s['slow_ma']:.2f}"
        elif "target_weight" in s:
            ex = f"  超额动量 {s['excess_ret']:+.1%}" if s.get("excess_ret") is not None else ("  防守短债" if s.get("is_defensive") else "")
            vol = f"  60日波动 {s['vol_60d']:.1%}" if s.get("vol_60d") is not None else ""
            detail = f"目标权重 {s['target_weight']:.1%}{ex}{vol}"
        else:
            detail = ""
        print(f"  {s['symbol']:<8} {s['state']}  收盘 {s['last_close']:.2f} ({s['last_date']})  {detail}".rstrip())
    if not plan.orders:
        print("\n当前持仓与信号一致（或订单仍在等待成交），无需下单。")
        return
    print(f"\n调仓计划 ({len(plan.orders)} 笔):")
    for item in plan.orders:
        o = item.intent
        verdict = "通过" if item.decision.approved else "拒绝"
        print(
            f"  [{verdict}] {o.side:<4} {o.symbol:<8} {o.quantity} 股 @ {o.ref_price:.2f} "
            f"({o.notional:,.2f} {o.currency}) | {o.reason}"
        )
        for check in item.decision.checks:
            if check["name"] == "risk_budget" and check["passed"]:
                print(f"         {check['detail']}")
        for reason in item.decision.failed_reasons:
            print(f"         未通过：{reason}")
    if plan.executed:
        print(f"\n已提交 {len(plan.receipts)} 笔模拟订单（参考价为信号日收盘，实际在下一交易日开盘成交）:")
        for r in plan.receipts:
            print(f"  {r.order_id}  {r.side} {r.symbol} {r.quantity} 参考价 {r.price:.2f}  状态 {r.status}")
    else:
        print("\n当前为预演模式（未下单）。确认无误后可加 --execute 执行。")


def cmd_paper_status(args: argparse.Namespace) -> int:
    from prism_trader.paper.broker import LongbridgePaperBroker
    from prism_trader.paper.engine import load_paper_status
    from prism_trader.paper.risk import load_risk_config

    if args.broker == "longbridge":
        cfg = load_risk_config(args.risk_file)
        try:
            broker = _build_paper_broker("longbridge", args.paper_dir, cfg)
            snap = broker.snapshot({})
        except Exception as exc:  # noqa: BLE001
            print(f"连接长桥模拟盘失败:\n{LongbridgePaperBroker.diagnose_error(exc)}")
            return 1
        print("长桥模拟盘连接正常（enable_papertrading=True）:")
        for m in ("US", "HK"):
            cur = "USD" if m == "US" else "HKD"
            print(f"  [{m}] 现金 {snap.cash[m]:,.2f} {cur} | 净资产 {snap.equity[m]:,.2f} {cur}")
        print(f"  持仓数: {len(snap.positions)}")
        for p in snap.positions.values():
            print(f"    {p.symbol:<8} {p.quantity} 股  成本 {p.avg_cost:.2f} {p.currency}")
        return 0

    status = load_paper_status(paper_dir=args.paper_dir, risk_file=args.risk_file)
    ks = status["kill_switch"]
    print("全局熔断开关:", f"已激活 ({ks['mode']}) — {ks['reason']}" if ks["active"] else "正常（未触发）")
    acc = status["local_account"]
    for m in ("US", "HK"):
        cur = "USD" if m == "US" else "HKD"
        print(f"  [{m}] 现金 {acc['cash'][m]:,.2f} {cur} | 权益 {acc['equity'][m]:,.2f} {cur} | 回撤 {acc['drawdown'][m]:.1%}")
    if acc.get("pending_orders"):
        print("等待开盘成交:")
        for o in acc["pending_orders"]:
            print(f"  {o['side']:<4} {o['symbol']:<8} {o['quantity']} 股（信号日 {o['trade_date']}）")
    if acc["positions"]:
        print("当前持仓:")
        for p in acc["positions"]:
            print(f"  {p['symbol']:<8} {p['quantity']} 股  均价 {p['avg_cost']:.2f} {p['currency']}")
    else:
        print("当前持仓: 空仓")
    for hid, sub in (status.get("hypothesis_accounts") or {}).items():
        print(f"\n独立模拟账本 [{hid}]:")
        for m in ("US", "HK"):
            cur = "USD" if m == "US" else "HKD"
            print(f"  [{m}] 现金 {sub['cash'][m]:,.2f} {cur} | 权益 {sub['equity'][m]:,.2f} {cur} | 回撤 {sub['drawdown'][m]:.1%}")
        if sub.get("positions"):
            for p in sub["positions"]:
                print(f"    {p['symbol']:<8} {p['quantity']} 股  均价 {p['avg_cost']:.2f} {p['currency']}")
    print(f"审计日志记录数（最近）: {len(status['recent_audit'])}")
    return 0


def cmd_paper_run(args: argparse.Namespace) -> int:
    from prism_trader.ops.daily import _passed_hypotheses
    from prism_trader.paper.broker import LongbridgePaperBroker
    from prism_trader.paper.engine import execute_plan
    from prism_trader.paper.risk import AuditLog, KillSwitch, RiskGuard, load_risk_config
    from prism_trader.research.hypothesis import Ledger

    cfg = load_risk_config(args.risk_file)
    audit = AuditLog(args.paper_dir / "audit.jsonl")
    ks = KillSwitch(args.paper_dir / "kill_switch.json", audit=audit)
    ledger = Ledger(args.ledger)
    guard = RiskGuard(cfg, ks, audit, ledger)
    isolate = len(_passed_hypotheses(ledger)) > 1
    try:
        broker = _build_paper_broker(args.broker, args.paper_dir, cfg, hypothesis_id=args.hypo, isolated=isolate)
        with BarStore(args.db) as store:
            plan = execute_plan(
                args.hypo,
                store=store,
                ledger=ledger,
                broker=broker,
                risk_guard=guard,
                pools_file=args.pools_file,
                execute=getattr(args, "execute", False),
            )
    except Exception as exc:  # noqa: BLE001
        if args.broker == "longbridge":
            print(f"长桥模拟盘执行失败:\n{LongbridgePaperBroker.diagnose_error(exc)}")
            return 1
        raise
    _print_plan(plan)
    return 0


def cmd_paper_halt(args: argparse.Namespace) -> int:
    from prism_trader.paper.risk import AuditLog, KillSwitch

    audit = AuditLog(args.paper_dir / "audit.jsonl")
    ks = KillSwitch(args.paper_dir / "kill_switch.json", audit=audit)
    mode = "close_only" if args.close_only else "halt"
    state = ks.trip(args.reason, mode=mode, actor="cli")
    print(f"全局熔断已激活（模式: {state['mode']}）| 原因: {state['reason']} | 时间: {state['tripped_at']}")
    return 0


def cmd_paper_resume(args: argparse.Namespace) -> int:
    from prism_trader.paper.risk import AuditLog, KillSwitch

    if not args.confirm:
        print("解除全局熔断必须显式传入 --confirm 参数，避免误操作恢复下单。")
        return 1
    audit = AuditLog(args.paper_dir / "audit.jsonl")
    ks = KillSwitch(args.paper_dir / "kill_switch.json", audit=audit)
    state = ks.resume(actor="cli", note=args.note)
    print(f"全局熔断已解除（状态: {state['mode']}）| 时间: {state['updated_at']}")
    return 0


def cmd_paper_check_longbridge(args: argparse.Namespace) -> int:
    args.broker = "longbridge"
    return cmd_paper_status(args)


def cmd_daily(args: argparse.Namespace) -> int:
    from prism_trader.ops.daily import longbridge_fetcher, run_daily, tencent_fetcher, tencent_reference, yahoo_reference

    if args.verify_screen_moves and not args.screen_pool:
        raise ValueError("--verify-screen-moves 需要 --screen-pool")
    if args.skip_fetch and args.screen_pool:
        raise ValueError("--skip-fetch 不能与 --screen-pool 同时使用")
    report = run_daily(
        db_path=args.db,
        ledger_path=args.ledger,
        paper_dir=args.paper_dir,
        risk_file=args.risk_file,
        pools_file=args.pools_file,
        extra_pools=tuple(args.pool),
        hypotheses=args.hypo or None,
        fetcher=None if args.skip_fetch else longbridge_fetcher,
        fallback_fetcher=None if args.skip_fetch or args.no_fallback else tencent_fetcher,
        xcheck_days=0 if args.skip_fetch else args.xcheck_days,
        reference_factory=yahoo_reference if args.xcheck_source == "yahoo" else tencent_reference,
        watch_config=args.watch_config,
        watch_journal=args.watch_journal,
        replay_path=args.replay,
        screen_pool=args.screen_pool,
        verify_screen_moves=args.verify_screen_moves,
    )
    print(report.text())
    print("\n日报已保存到 results/daily/")
    return 1 if report.has_errors else 0


def cmd_paper_reconcile(args: argparse.Namespace) -> int:
    from prism_trader.ops.reconcile import reconcile
    from prism_trader.paper.risk import load_risk_config
    from prism_trader.research.hypothesis import Ledger

    with BarStore(args.db) as store:
        r = reconcile(args.hypo, store=store, ledger=Ledger(args.ledger), paper_dir=args.paper_dir,
                      config=load_risk_config(args.risk_file), pools_file=args.pools_file)
    if r.message:
        print(r.message)
        return 0
    print(f"{r.hypothesis_id} 模拟盘与回测对账（{r.start_date} ~ {r.end_date}）：一致 {r.matched} 笔，不一致 {len(r.mismatched)} 笔")
    for f in r.fills:
        mark = "[OK]" if f.ok else "[X]"
        print(f"  {mark} {f.fill_date} {f.side:<4} {f.symbol:<8} 模拟盘 {f.paper_qty}@{f.paper_price} | "
              f"回测 {f.backtest_qty}@{f.backtest_price}  {f.status}")
    for m, e in r.equity.items():
        print(f"  [{m}] 权益 模拟盘 {e['paper']:,.2f} / 回测 {e['backtest']:,.2f}（差 {e['diff_pct']:+.2%}）")
    if r.mismatched:
        print("\n不一致的常见原因：某天没运行（只在回测）、风控拒单、或模拟盘逻辑和回测有差异（只在模拟盘）")
    return 0


def cmd_analog(args: argparse.Namespace) -> int:
    from prism_trader.research.analog import run

    result = run(args.db, args.symbol, args.end, args.take, args.stop, daily=_daily(args))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "ok" else 1


def cmd_analog_pool(args: argparse.Namespace) -> int:
    from prism_trader.research.analog_pool import run

    pool = load_pool(args.pool, args.pools_file)
    weights = _read_unique_json_mapping(args.weights) if args.weights else None
    result = run(
        args.db,
        args.symbol,
        pool.symbols,
        args.end,
        weights=weights,
        take=args.take,
        stop=args.stop,
        k=args.k,
        n_sims=args.sims,
        dd_limit=args.dd_limit,
        daily=_daily(args),
    )
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result["status"] == "ok" else 1


def cmd_journal_review(args: argparse.Namespace) -> int:
    from prism_trader.research.journal_review import run

    print(json.dumps(
        run(args.db, args.backup, args.details, behavior=args.behavior, daily=_daily(args)),
        ensure_ascii=False, allow_nan=False,
    ))
    return 0


def cmd_dossier(args: argparse.Namespace) -> int:
    from prism_trader.research.dossier import build_dossier, render_markdown

    markets = ("US", "HK") if args.market == "ALL" else (args.market,)
    data = build_dossier(
        args.db,
        args.pools_file,
        args.ledger,
        radar_pool=args.radar_pool,
        portfolio_pool=args.portfolio_pool,
        markets=markets,
        end=args.end,
        daily=_daily(args),
    )
    output = json.dumps(data, ensure_ascii=False, allow_nan=False) if args.json else render_markdown(data)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf-8")
        print(f"已导出只读研究简报: {args.out}")
    else:
        print(output)
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from prism_trader.mcp_server import main as mcp_main

    mcp_main()
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """只读输出全系统一键状态总览：FRED 宏观 + 通过策略信号与独立模拟盘 + 短线盯盘与事件复盘。"""
    from prism_trader.dashboard.analytics import _macro_overview, _passed_hypotheses, _signals
    from prism_trader.paper.engine import load_paper_status
    from prism_trader.research.hypothesis import Ledger
    from prism_trader.watch.journal import (
        evaluate_journal_events,
        load_combined_daily_closes,
        load_journal_events,
    )
    from prism_trader.watch.monitor import load_watch_snapshot

    ledger = Ledger(args.ledger)
    passed = _passed_hypotheses(ledger)
    with BarStore(args.db, read_only=True) as store:
        macro = _macro_overview(store)
        sig_groups = _signals(passed, store, args.pools_file, ledger)

    latest_prices: dict[str, float] = {}
    for g in sig_groups:
        for item in g.get("items") or []:
            if item.get("last_close") is not None:
                latest_prices[item["symbol"]] = float(item["last_close"])

    paper = load_paper_status(paper_dir=args.paper_dir, risk_file=args.risk_file, latest_prices=latest_prices)
    watch_snap = load_watch_snapshot(config_path=args.watch_config, state_path=args.watch_state)
    events = load_journal_events(args.watch_journal)
    ev_syms = sorted({str(e.get("symbol") or "") for e in events if e.get("symbol")})
    ev_closes = args.watch_journal.parent / "watch_daily_closes.json"
    ev_prices = load_combined_daily_closes(ev_syms, db_path=args.db, closes_path=ev_closes) if ev_syms else {}
    watch_rev = evaluate_journal_events(events, ev_prices)

    payload = {
        "macro": macro,
        "signals": sig_groups,
        "paper": {
            "kill_switch": paper["kill_switch"],
            "local_account": paper["local_account"],
            "hypothesis_accounts": paper.get("hypothesis_accounts") or {},
        },
        "watch": {
            "scan_at": watch_snap.get("scan_at"),
            "stocks": [
                {
                    "symbol": s["symbol"], "name": s["name"], "currency": s.get("currency"),
                    "last_price": s.get("last_price"),
                    "chg_pct": s.get("chg_pct"), "zone_status": s.get("zone_status"),
                    "trend": (s.get("technicals") or {}).get("trend"),
                    "net_inflow": s.get("net_inflow"),
                    "holding": s.get("holding"),
                }
                for s in (watch_snap.get("stocks") or [])
            ],
            "active_alerts": len(watch_snap.get("active_alerts") or []),
            "review": {
                "total_events": watch_rev["total_events"],
                "evaluated_events": watch_rev["evaluated_events"],
                "pending_events": watch_rev["pending_events"],
                "by_kind": watch_rev["by_kind"],
            },
        },
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print("=== prism-trader 全局状态总览 ===")
    print("\n[1] 美联储 FRED 官方宏观状态:")
    if macro:
        for m in macro:
            unit = "%" if m["unit"] == "%" else f" {m['unit']}"
            chg = f" ({m['chg']:+.2f})" if m.get("chg") is not None else ""
            print(f"  {m['series_id']:<13} {m['name']}: {m['value']:.2f}{unit}{chg}  [{m['obs_date']}]")
    else:
        print("  尚未拉取宏观数据（运行 `prism-trader fetch-macro`）")

    print(f"\n[2] 通过检验的策略信号与前瞻模拟盘（熔断：{'已激活' if paper['kill_switch']['active'] else '正常'}）:")
    for g in sig_groups:
        active_items = [
            f"{i['symbol']}({i['target_weight']:.1%})" if i.get("target_weight") is not None else i["symbol"]
            for i in g.get("items") or []
            if i.get("state") == "持有"
        ]
        summary_txt = ", ".join(active_items) if active_items else "全空仓防守"
        print(f"  {g['id']} ({g['strategy_kind']}): 持仓信号 -> {summary_txt}")
        sub = (paper.get("hypothesis_accounts") or {}).get(g["id"])
        if sub:
            pend = len(sub.get("pending_orders") or [])
            pos = len(sub.get("positions") or [])
            mkts = sorted({i.get("market") for i in (g.get("items") or []) if i.get("market")}) or ["US", "HK"]
            eq_parts = []
            for m_code in mkts:
                prefix = "HK$" if m_code == "HK" else "$"
                eq_parts.append(f"{m_code} 权益 {prefix}{sub['equity'][m_code]:,.0f} (回撤 {sub['drawdown'][m_code]:.1%})")
            print(f"    独立账本: {' / '.join(eq_parts)} | 持仓 {pos} 只 | 待成交 {pend} 笔")

    print(f"\n[3] 短线个股盯盘与事件复盘（最近扫描：{watch_snap.get('scan_at') or '尚未扫描'}）:")
    for s in payload["watch"]["stocks"]:
        px = f"{s['last_price']:.2f} ({s['chg_pct']:+.2f}%)" if (s["last_price"] is not None and s["chg_pct"] is not None) else "无行情"
        hold = s.get("holding")
        hold_txt = ""
        if hold and hold.get("shares"):
            ccy = s.get("currency") or ""
            cost_s = f"成本 {hold['avg_cost']:g}" if hold.get("avg_cost") is not None else "成本 --"
            pnl_s = (
                f" 浮盈亏 {hold['unrealized_pnl']:+,.2f} {ccy} ({hold['unrealized_pnl_pct']:+.1%})"
                if (hold.get("unrealized_pnl") is not None and hold.get("unrealized_pnl_pct") is not None)
                else ""
            )
            hold_txt = f"  | 持仓 {hold['shares']} 股 {cost_s}{pnl_s}"
        print(f"  {s['symbol']:<8} {s['name']:<10} {px:<20} [{s['zone_status']}]  {s['trend'] or '--'}{hold_txt}")
    print(
        f"  事件复盘账本: 总记录 {watch_rev['total_events']} 条 | "
        f"已结算 {watch_rev['evaluated_events']} 条 | 待验证 {watch_rev['pending_events']} 条"
    )
    return 0


def _print_watch_snapshot(snap: dict) -> None:
    print(f"=== 短线盯盘扫描 {snap['scan_at']}（分钟周期 {snap['bar_period']}）===")
    for s in snap.get("stocks", []):
        px = s.get("last_price")
        chg = s.get("chg_pct")
        px_txt = f"{px:.2f} {s['currency']}" if px is not None else "无行情"
        chg_txt = f"{chg:+.2f}%" if chg is not None else "--"
        tech = s.get("technicals") or {}
        rsi = f"RSI {tech['rsi14']}" if tech.get("rsi14") is not None else "RSI --"
        vr = f"量比 {tech['vol_ratio']}x" if tech.get("vol_ratio") is not None else ""
        flow = s.get("net_inflow")
        flow_txt = f"净流入 {flow / 1e4:+,.0f}万" if flow is not None else "净流入 --"
        print(
            f"  {s['symbol']:<8} {s['name']:<10} {px_txt:<14} {chg_txt:<8} "
            f"[{s['zone_status']}]  {tech.get('trend', '--')}  {rsi}  {vr}  {flow_txt}"
        )
        hold = s.get("holding")
        if hold and hold.get("shares"):
            cost_s = f"{hold['avg_cost']:g}" if hold.get("avg_cost") is not None else "--"
            mv_s = f"{hold['market_value']:,.2f}" if hold.get("market_value") is not None else "--"
            pnl_s = (
                f"{hold['unrealized_pnl']:+,.2f} {s['currency']} ({hold['unrealized_pnl_pct']:+.2%})"
                if (hold.get("unrealized_pnl") is not None and hold.get("unrealized_pnl_pct") is not None)
                else "--"
            )
            print(f"    真实持仓: {hold['shares']} 股 | 成本 {cost_s} | 市值 {mv_s} {s['currency']} | 浮盈亏 {pnl_s}")
        for a in s.get("alerts") or []:
            print(f"    ! [{a['level']}] {a['message']}")
    new_alerts = snap.get("new_alerts") or []
    if new_alerts:
        print(f"\n本轮新触发提醒 {len(new_alerts)} 条：")
        for a in new_alerts[:12]:
            print(f"  - [{a['level']}] {a['symbol']} {a['message']}")
    else:
        print("\n本轮无新增触价或突发新闻提醒。")
    news = snap.get("news") or []
    if news:
        print(f"\n最新新闻与公告（展示前 8 条，共 {len(news)} 条）：")
        for n in news[:8]:
            tags = (" ".join(f"#{t}" for t in n.get("tags") or []))
            print(f"  [{n['published_at']}] {n['symbol']} ({n['sentiment']}|{n['source']}) {n['title']} {tags}")
    for nr in snap.get("notify_results") or []:
        mark = "[OK]" if nr["ok"] else "[X]"
        print(f"  微信推送 [{nr['channel']}] {mark} {nr['detail']}")


def cmd_watch(args: argparse.Namespace) -> int:
    import time as _time
    from datetime import datetime as _dt

    from prism_trader.watch.monitor import SHANGHAI, format_brief_markdown, scan_once
    from prism_trader.watch.notify import configured_channels, send_wechat

    if args.test_notify:
        channels = configured_channels()
        if not channels:
            print("未检测到微信推送配置。请在 .env 中任选配置 PRISM_WECOM_WEBHOOK / PRISM_SERVERCHAN_KEY / PRISM_PUSHPLUS_TOKEN。")
            return 1
        res = send_wechat(
            "prism-trader 微信推送测试",
            "收到这条消息说明短线盯盘与新闻推送通道已打通。\n\n测试时间："
            + _dt.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S 北京时间"),
        )
        ok_all = True
        for r in res:
            mark = "[OK]" if r.ok else "[X]"
            print(f"[{r.channel}] {mark} {r.detail}")
            ok_all = ok_all and r.ok
        return 0 if ok_all else 1

    if args.notify and not configured_channels():
        print("提示：已开启 --notify，但 .env 尚未配置微信推送密钥（PRISM_WECOM_WEBHOOK / PRISM_SERVERCHAN_KEY / PRISM_PUSHPLUS_TOKEN），本次仅写看板不推送。")

    def _render(snap: dict) -> None:
        if args.json:
            pub = {k: v for k, v in snap.items() if k not in ("seen_news_ids", "last_alert_sent")}
            print(json.dumps(pub, ensure_ascii=False, indent=2))
        elif args.brief:
            print(format_brief_markdown(snap))
        else:
            _print_watch_snapshot(snap)

    if not args.loop:
        snap = scan_once(
            config_path=args.config,
            state_path=args.state,
            notify=args.notify,
            skip_quotes=args.news_only,
            event_db=args.event_db,
        )
        _render(snap)
        if not args.json and not args.brief:
            print(f"\n状态已写入 {args.state}，打开 `uv run prism-trader dashboard` 即可在网页查看。")
        return 0

    print(f"启动短线盘中循环盯盘（间隔 {args.interval} 秒，微信推送={'开' if args.notify else '关'}），按 Ctrl+C 停止 ...")
    try:
        while True:
            try:
                snap = scan_once(
                    config_path=args.config,
                    state_path=args.state,
                    notify=args.notify,
                    skip_quotes=args.news_only,
                    event_db=args.event_db,
                )
                _render(snap)
                print()
            except Exception as exc:  # noqa: BLE001
                print(f"本轮扫描出错：{type(exc).__name__}: {exc}")
            _time.sleep(max(10, int(args.interval)))
    except KeyboardInterrupt:
        print("\n盯盘循环已停止。")
    return 0


def cmd_watch_order(args: argparse.Namespace) -> int:
    from prism_trader.watch.monitor import plan_manual_order

    res = plan_manual_order(
        args.symbol,
        args.side,
        notional=args.notional,
        quantity=args.qty,
        broker_name=args.broker,
        execute=args.execute,
        config_path=args.config,
        state_path=args.state,
        risk_file=args.risk_file,
        paper_dir=args.paper_dir,
    )
    mode = "正式提交" if res["executed"] else "预演（未下单）"
    print(
        f"[{mode}] {res['side']} {res['symbol']} {res['name']}  "
        f"{res['quantity']} 股（每手 {res['lot_size']}）@ 参考价 {res['ref_price']:.2f} "
        f"≈ {res['notional']:,.2f} {res['currency']} | 通道: {res['broker']}"
    )
    if res["approved"]:
        print("风控检查: 通过")
        if res["executed"] and res["receipt"]:
            print(f"已提交订单: {res['receipt']['order_id']}（状态 {res['receipt']['status']}）")
        else:
            print("确认无误后，追加 `--execute` 参数即可提交模拟盘订单。")
    else:
        print("风控检查: 拒绝")
        for r in res["reasons"]:
            print(f"  - {r}")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prism-trader", description="美股和港股量化研究系统")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="本地行情库路径")
    parser.add_argument("--pools-file", type=Path, default=DEFAULT_POOLS_FILE)
    sub = parser.add_subparsers(dest="command", required=True)

    def daily_args(p, required=False):
        p.add_argument("--daily-file", type=Path, required=required, help="只读导入本地 CSV / Parquet 日线")
        p.add_argument("--daily-source", help="指定行情库来源，默认 derived")
        p.add_argument("--daily-adjust", choices=["ratio", "forward"], help="行情库复权口径，默认 ratio")

    p = sub.add_parser("daily-sync", help="用个人行情凭据同步已收盘等比复权日线")
    p.add_argument("--provider", choices=["api", "longbridge"], required=True)
    p.add_argument("--symbol", action="append", required=True, help="可重复，自动加入同市场基准")
    p.add_argument("--start", type=_date, required=True)
    p.add_argument("--end", type=_date, default=date.today())
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--replace", action="store_true", help="刷新同源且覆盖原历史的已有文件")
    p.set_defaults(func=cmd_daily_sync)

    p = sub.add_parser("agent-daily", help="检查收盘任务，默认只预览配置")
    p.add_argument("--market", choices=["US", "HK"], required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--execute", dest="mode", action="store_const", const="execute", help="执行一次收盘任务")
    mode.add_argument("--status", dest="mode", action="store_const", const="status", help="只读查看最近一次记录")
    mode.add_argument("--retry-notifications", dest="mode", action="store_const", const="retry",
                      help="手动重试窗口内未确认的消息，可能重复送达")
    p.set_defaults(func=cmd_agent_daily, mode="preview")

    p = sub.add_parser("agent-review", help="核对正式预测并自动复盘已平仓的模拟交易")
    p.add_argument("--market", required=True, choices=["US", "HK"])
    p.add_argument("--details", action="store_true", help="在本机显示逐笔代码、日期和预测偏差")
    p.set_defaults(func=cmd_agent_review)

    p = sub.add_parser("agent-performance", help="只读评估已结算的研究代理模拟账本")
    p.add_argument("--market", required=True, choices=["US", "HK"])
    p.set_defaults(func=cmd_agent_performance)

    p = sub.add_parser("agent-backtest", help="只读回放研究代理策略，独立结算留出期")
    p.add_argument("--market", required=True, choices=["US", "HK"])
    select = p.add_mutually_exclusive_group(required=True)
    select.add_argument("--symbol", action="append", help="可重复，同一市场的研究标的")
    select.add_argument("--pool", help="按市场筛选股票池并剔除基准")
    p.add_argument("--start", required=True, type=_date, help="首个信号日")
    p.add_argument("--split", required=True, type=_date, help="留出期首个信号日")
    p.add_argument("--end", required=True, type=_date, help="最后一个结算日")
    daily_args(p)
    p.set_defaults(func=cmd_agent_backtest)

    p = sub.add_parser("agent-paper", help="查看本地研究代理模拟账户，默认只读")
    p.add_argument("--market", required=True, choices=["US", "HK"])
    p.add_argument("--pool", default="default", help="港股每手股数所在股票池")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--settle", action="store_true", help="按已收盘日线结算，写入独立模拟账本")
    action.add_argument("--chart", type=Path, help="将累计收益对照图导出到新的 .svg 文件")
    daily_args(p)
    p.set_defaults(func=cmd_agent_paper)

    p = sub.add_parser("daily-agent", help="生成收盘后研究候选或观望记录，不下单")
    daily_args(p)
    selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--symbol", action="append", help="可重复，同一市场的研究标的")
    selection.add_argument("--pool", help="从已有股票池中筛选一个市场")
    p.add_argument("--market", choices=["US", "HK"], help="股票池市场")
    p.add_argument("--preview", action="store_true", help="只预览，不写入每日决策")
    p.set_defaults(func=cmd_daily_agent)

    p = sub.add_parser("daily-check", help="校验本地复权日线并显示可用覆盖范围")
    daily_args(p, required=True)
    p.set_defaults(func=cmd_daily_check)

    def pool_args(p: argparse.ArgumentParser, need_start: bool, adjusts=("ratio", "forward", "none"),
                  default_adjust: str = "ratio") -> None:
        p.add_argument("--pool", default="default", help="股票池名字（见 config/pools.toml）")
        p.add_argument("--start", type=_date, required=need_start, help="开始日期 YYYY-MM-DD")
        p.add_argument("--end", type=_date, help="结束日期，默认今天")
        p.add_argument("--adjust", choices=list(adjusts), default=default_adjust,
                       help=f"复权方式（默认 {default_adjust}）：ratio=等比前复权（推荐）, forward=长桥前复权, "
                            "none=不复权, all=拉 none 和 forward 并计算 ratio")

    p = sub.add_parser("fetch", help="拉取日线存入本地库（默认长桥）")
    pool_args(p, need_start=True, adjusts=("all", "forward", "none"), default_adjust="all")
    p.add_argument("--source", choices=["longbridge", "tencent"], default="longbridge",
                   help="数据源：longbridge（默认）/ tencent（备用，长桥不可用时；只补不复权价格，复权按长桥因子顺延）")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("fetch-macro", help="从美联储 FRED 官方 API 拉取日度宏观指标并存入本地库（需 .env 配置 FRED_API_KEY）")
    p.add_argument("--series", action="append", help="指定 FRED 序列代码（可重复，默认拉取 5 条核心日度宏观序列）")
    p.add_argument("--start", type=_date, default=date(2015, 1, 1), help="开始日期 YYYY-MM-DD（默认 2015-01-01）")
    p.add_argument("--end", type=_date, help="结束日期，默认今天")
    p.set_defaults(func=cmd_fetch_macro)

    p = sub.add_parser("xcheck", help="用第二数据源（Yahoo / 腾讯）交叉核对长桥数据（核对数据单独存放，不影响回测）")
    p.add_argument("--pool", default="default", help="股票池名字（见 config/pools.toml）")
    p.add_argument("--source", choices=["yahoo", "tencent"], default="yahoo",
                   help="核对数据源：yahoo（默认，单请求拿全区间并核对复权）/ tencent")
    p.add_argument("--start", type=_date, default=date(2016, 1, 1), help="开始日期，默认 2016-01-01")
    p.add_argument("--end", type=_date, help="结束日期，默认今天")
    p.add_argument("--recent", type=int, metavar="天数",
                   help="只核对最近 N 天（快）")
    p.add_argument("--skip-fetch", action="store_true", help="不联网，只比较库里已有的核对数据")
    p.set_defaults(func=cmd_xcheck)

    p = sub.add_parser("demo-data", help="生成合成演示数据（不需要长桥账户）")
    pool_args(p, need_start=True, adjusts=("all", "forward", "ratio", "none"), default_adjust="all")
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
    q = hsub.add_parser("note", help="给已登记的假设追加备注（例如事后发现的数据问题）")
    q.add_argument("id", help="假设编号，例如 H001")
    q.add_argument("text", help="备注内容，含空格时用引号括起来")
    q.set_defaults(func=cmd_hypo_note)
    q = hsub.add_parser("lock-pool", help="给登记时没记录股票清单的老假设补录一次（只能一次）")
    q.add_argument("id", help="假设编号，例如 H002")
    q.add_argument("--note", default="", help="补录说明，例如为什么能确认池子没改过")
    q.set_defaults(func=cmd_hypo_lock_pool)
    q = hsub.add_parser("list", help="查看台账总览")
    q.set_defaults(func=cmd_hypo_list)

    p = sub.add_parser("runs", help="查看历次回测记录")
    p.add_argument("--last", type=int, default=20)
    p.set_defaults(func=cmd_runs)

    p = sub.add_parser("event-study", help="按首次发现或 SEC 接受时间复盘日线异常收益")
    p.add_argument("symbol")
    p.add_argument("--form", choices=["10-Q", "10-K", "8-K"], help="仅使用指定 SEC 表单做历史重建")
    p.add_argument("--mapping", type=Path, default=Path("config/research_us.json"))
    daily_args(p)
    p.set_defaults(func=cmd_event_study)

    p = sub.add_parser("radar", help="只读市场趋势、广度与波动状态")
    p.add_argument("--pool", default="broad")
    p.add_argument("--market", type=str.upper, choices=["US", "HK", "ALL"], default="ALL")
    p.add_argument("--end", type=_date)
    p.add_argument("--validate", action="store_true", help="按 20 日滚动比较波动率估计误差")
    daily_args(p)
    p.set_defaults(func=cmd_radar)

    p = sub.add_parser("portfolio-risk", help="只读组合风险贡献、历史尾部损失和压力情景")
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument("--pool", help="等权池，默认 global_multi_asset")
    inputs.add_argument("--weights", type=Path, help="股票代码到权重的本地 JSON 文件")
    p.add_argument("--shocks", type=Path, help="所有股票代码到假设收益率的 JSON 文件")
    p.add_argument("--window", type=int, default=252)
    p.add_argument("--end", type=_date)
    daily_args(p)
    p.set_defaults(func=cmd_portfolio_risk)

    p = sub.add_parser("portfolio-stress", help="只读历史极端窗口压力测试与自定义历史情景复盘")
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument("--pool", help="等权池，默认 global_multi_asset")
    inputs.add_argument("--weights", type=Path, help="股票代码到权重的本地 JSON 文件")
    p.add_argument("--windows", default="5,20,60", help="逗号分隔的滚动窗口交易日数，默认 5,20,60")
    p.add_argument("--episodes", type=Path, help="自定义历史情景列表 JSON（name/start/end）")
    p.add_argument("--end", type=_date)
    daily_args(p)
    p.set_defaults(func=cmd_portfolio_stress)

    p = sub.add_parser("portfolio-compare", help="只读多组合风险对比、组合相关性与压力差额")
    p.add_argument("--portfolios", type=Path, required=True, help="命名组合到权重映射的本地 JSON 文件")
    p.add_argument("--shocks", type=Path, help="覆盖全部组合标的的压力冲击 JSON 文件")
    p.add_argument("--window", type=int, default=252)
    p.add_argument("--end", type=_date)
    daily_args(p)
    p.set_defaults(func=cmd_portfolio_compare)

    p = sub.add_parser("dashboard", help="启动 Prism Trader 本地网页看板")
    p.add_argument("--pool", default="default", help="股票池名字（见 config/pools.toml）")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p.add_argument("--open", action="store_true", help="启动后自动打开系统浏览器")
    p.set_defaults(func=cmd_dashboard)

    pp = sub.add_parser("paper", help="模拟盘调仓、硬风控检查与全局熔断开关")
    pp.add_argument("--risk-file", type=Path, default=Path("config/risk.toml"), help="风控配置文件")
    pp.add_argument("--paper-dir", type=Path, default=Path("data/paper"), help="模拟盘状态与审计日志目录")
    pp.add_argument("--ledger", type=Path, default=Path("research/ledger.jsonl"), help="假设台账文件")
    psub = pp.add_subparsers(dest="paper_command", required=True)

    q = psub.add_parser("status", help="查看熔断开关、模拟盘现金/持仓与风控审计状态")
    q.add_argument("--broker", choices=["local", "longbridge"], default="local")
    q.set_defaults(func=cmd_paper_status)

    q = psub.add_parser("plan", help="按最新收盘计算目标仓位并过风控（仅预演，不下单）")
    q.add_argument("--hypo", required=True, help="通过样本外检验的假设编号，例如 H002")
    q.add_argument("--broker", choices=["local", "longbridge"], default="local")
    q.set_defaults(func=cmd_paper_run, execute=False)

    q = psub.add_parser("run", help="运行模拟盘调仓（默认预演，加 --execute 才实际提交）")
    q.add_argument("--hypo", required=True, help="通过样本外检验的假设编号，例如 H002")
    q.add_argument("--broker", choices=["local", "longbridge"], default="local")
    q.add_argument("--execute", action="store_true", help="实际提交风控通过的模拟订单")
    q.set_defaults(func=cmd_paper_run)

    q = psub.add_parser("halt", help="立即触发全局熔断开关，阻止模拟盘下单")
    q.add_argument("--reason", required=True, help="触发熔断的原因（写入审计日志）")
    q.add_argument("--close-only", action="store_true", help="仅禁止新开仓买入，允许卖出平仓")
    q.set_defaults(func=cmd_paper_halt)

    q = psub.add_parser("resume", help="解除全局熔断开关（需显式 --confirm）")
    q.add_argument("--confirm", action="store_true", help="显式确认解除熔断")
    q.add_argument("--note", default="", help="解除备注")
    q.set_defaults(func=cmd_paper_resume)

    q = psub.add_parser("reconcile", help="模拟盘与回测逐笔对账")
    q.add_argument("--hypo", required=True, help="假设编号，例如 H002")
    q.set_defaults(func=cmd_paper_reconcile)

    q = psub.add_parser("check-longbridge", help="只读检测长桥模拟盘凭证（强制 enable_papertrading=True）")
    q.set_defaults(func=cmd_paper_check_longbridge)
    p = sub.add_parser("analog", help="只读历史分布、相似片段与滚动验证")
    p.add_argument("symbol")
    p.add_argument("--end", type=_date, help="行情截止日 YYYY-MM-DD，使用当前库的最新修订版")
    p.add_argument("--take", type=float, default=.05, help="上界幅度，0.05 表示 5%%")
    p.add_argument("--stop", type=float, default=.05, help="下界幅度，0.05 表示 5%%")
    daily_args(p)
    p.set_defaults(func=cmd_analog)

    p = sub.add_parser("analog-pool", help="只读多维特征跨股相似走势检索与区块自助情景模拟")
    p.add_argument("symbol")
    p.add_argument("--pool", default="default", help="同市场跨股检索池名称（见 config/pools.toml）")
    p.add_argument("--weights", type=Path, help="可选自定义因子权重 JSON（shape/volatility/trend/drawdown/relative）")
    p.add_argument("--end", type=_date, help="行情截止日 YYYY-MM-DD")
    p.add_argument("--take", type=float, default=.05, help="上界幅度，0.05 表示 5%%")
    p.add_argument("--stop", type=float, default=.05, help="下界幅度，0.05 表示 5%%")
    p.add_argument("--k", type=int, default=15, help="选取的相似片段数量（默认 15）")
    p.add_argument("--sims", type=int, default=1000, help="区块自助情景模拟次数（默认 1000）")
    p.add_argument("--dd-limit", type=float, default=.10, help="情景模拟关注的最大回撤阈值（默认 0.10）")
    daily_args(p)
    p.set_defaults(func=cmd_analog_pool)

    p = sub.add_parser("journal-review", help="仅在本地核对手机日记与后续行情，不写回备份")
    p.add_argument("backup", type=Path, help="手机导出的 prism.journal.backup.v1 JSON 文件")
    p.add_argument("--details", action="store_true", help="额外显示股票代码、日期和各期行情")
    p.add_argument("--behavior", action="store_true", help="附加自动复盘纪律、自评校准度与追涨/逆势行为分析")
    daily_args(p)
    p.set_defaults(func=cmd_journal_review)

    p = sub.add_parser("dossier", help="只读导出综合研究简报（市场状态模型、组合压力测试与通过假设汇总）")
    p.add_argument("--radar-pool", default="broad", help="市场雷达股票池名称（默认 broad）")
    p.add_argument("--portfolio-pool", default="global_multi_asset", help="组合风险与压力测试股票池（默认 global_multi_asset）")
    p.add_argument("--market", type=str.upper, choices=["US", "HK", "ALL"], default="ALL")
    p.add_argument("--ledger", type=Path, default=Path("research/ledger.jsonl"))
    p.add_argument("--end", type=_date)
    p.add_argument("--json", action="store_true", help="输出 JSON 而非 Markdown")
    p.add_argument("--out", type=Path, help="可选，将简报写入指定文件路径")
    daily_args(p)
    p.set_defaults(func=cmd_dossier)

    p = sub.add_parser("mcp", help="启动只读 MCP 服务器（stdio），供 AI 客户端查询；不能下单或改数据")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("report", help="只读输出全系统一键总览（FRED 宏观 + H002/H010 模拟盘 + 短线盯盘与事件复盘）")
    p.add_argument("--ledger", type=Path, default=Path("research/ledger.jsonl"))
    p.add_argument("--paper-dir", type=Path, default=Path("data/paper"))
    p.add_argument("--risk-file", type=Path, default=Path("config/risk.toml"))
    p.add_argument("--watch-config", type=Path, default=Path("config/watch.toml"))
    p.add_argument("--watch-state", type=Path, default=Path("data/watch_state.json"))
    p.add_argument("--watch-journal", type=Path, default=Path("data/watch_events.jsonl"))
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("watch", help="个股短线计划监控、实时新闻与港交所公告聚合、微信提醒推送")
    p.add_argument("--config", type=Path, default=Path("config/watch.toml"), help="短线盯盘配置文件")
    p.add_argument("--state", type=Path, default=Path("data/watch_state.json"), help="盯盘状态与看板数据文件")
    p.add_argument("--once", action="store_true", help="扫描一次即退出（默认）")
    p.add_argument("--loop", action="store_true", help="按间隔循环盯盘（盘中使用）")
    p.add_argument("--interval", type=int, default=60, help="循环盯盘间隔秒数（默认 60）")
    p.add_argument("--event-db", type=Path, help="可选，按来源保存首次发现的事件样本到 SQLite")
    p.add_argument("--news-only", action="store_true", help="仅抓取多源新闻，不调用长桥行情")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.add_argument("--brief", action="store_true", help="输出精简 Markdown 简报")
    p.add_argument("--notify", action="store_true", help="触发新提醒或突发新闻时推送到微信")
    p.add_argument("--test-notify", action="store_true", help="立即发一条测试消息验证微信推送是否配置成功")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("watch-order", help="针对短线盯盘标的生成人工确认订单（默认仅预演，加 --execute 提交模拟盘）")
    p.add_argument("--symbol", required=True, help="股票代码，例如 100.HK")
    p.add_argument("--side", choices=["BUY", "SELL", "buy", "sell"], required=True, help="买卖方向")
    p.add_argument("--notional", type=float, help="计划买入金额（不填按 watch.toml 的 max_notional）")
    p.add_argument("--qty", type=int, help="直接指定股数（自动按整手向下取整）")
    p.add_argument("--broker", choices=["local", "longbridge"], default="local", help="模拟盘通道（默认 local）")
    p.add_argument("--execute", action="store_true", help="人工确认后实际提交模拟盘订单")
    p.add_argument("--config", type=Path, default=Path("config/watch.toml"))
    p.add_argument("--state", type=Path, default=Path("data/watch_state.json"))
    p.add_argument("--risk-file", type=Path, default=Path("config/risk.toml"))
    p.add_argument("--paper-dir", type=Path, default=Path("data/paper"))
    p.set_defaults(func=cmd_watch_order)

    p = sub.add_parser("daily", help="每日例行：拉数据、结算并生成模拟盘订单、对账、写日报")
    p.add_argument("--pool", action="append", default=["default"],
                   help="除假设股票池外，额外更新数据的股票池（可重复）")
    p.add_argument("--hypo", action="append", help="只跑这些假设（默认所有通过检验的）")
    p.add_argument("--skip-fetch", action="store_true", help="不拉数据，只用本地已有数据")
    p.add_argument("--no-fallback", action="store_true", help="长桥失败时不改用腾讯备用数据")
    p.add_argument("--xcheck-days", type=int, default=30,
                   help="核对最近多少天的日线（0 = 不核对，默认 30）")
    p.add_argument("--xcheck-source", choices=["yahoo", "tencent"], default="yahoo",
                   help="每日核对数据源：yahoo（默认）/ tencent")
    p.add_argument("--ledger", type=Path, default=Path("research/ledger.jsonl"))
    p.add_argument("--paper-dir", type=Path, default=Path("data/paper"))
    p.add_argument("--risk-file", type=Path, default=Path("config/risk.toml"))
    p.add_argument("--watch-config", type=Path, default=Path("config/watch.toml"))
    p.add_argument("--watch-journal", type=Path, default=Path("data/watch_events.jsonl"))
    p.add_argument("--replay", type=Path, help="只读 shadow 回放 JSON")
    p.add_argument("--screen-pool", type=Path, help="按指定股票池刷新盘后简报")
    p.add_argument("--verify-screen-moves", action="store_true", help="仅为异常波动的简报标的查询 Yahoo 复权收益")
    p.set_defaults(func=cmd_daily)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (KeyError, ValueError, RuntimeError) as e:
        print(f"错误: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
