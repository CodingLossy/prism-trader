"""MCP 服务器的探索性回测子进程：``python -m prism_trader.mcp_backtest '<json 参数>'``。

在独立进程里跑，是因为 Nautilus 的日志会直接写到标准输出，会打乱 MCP 的 stdio 通信。
行情库只读打开；不写回测记录、不写结果文件。结果以一行 ``@@PRISM_RESULT@@{json}`` 输出。
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

RESULT_MARKER = "@@PRISM_RESULT@@"


def _run(args: dict) -> dict:
    from prism_trader.backtest.runner import BacktestParams, run_backtest
    from prism_trader.data.store import BarStore
    from prism_trader.data.xcheck import flags_summary
    from prism_trader.pools import load_pool

    root = Path(args["root"])
    pool = load_pool(args["pool"], root / "config" / "pools.toml")
    start = date.fromisoformat(args["start"]) if args.get("start") else None
    end = date.fromisoformat(args["end"]) if args.get("end") else None
    params = BacktestParams(
        pool=pool.name, start=start, end=end, adjust=args["adjust"], strategy="ma_cross",
        strategy_params={"fast_period": int(args["fast"]), "slow_period": int(args["slow"])},
    )
    with BarStore(root / "data" / "market.duckdb", read_only=True) as store:
        result = run_backtest(store, pool, params)
        try:
            flags = flags_summary(store.flags(pool.symbols, start, end))
        except Exception:  # noqa: BLE001 - 旧库没有 data_flags 表
            flags = []
    return {
        "note": "探索性回测，未经样本外检验，不能当结论",
        "summary": result.summary(),
        "range": [result.first_bar, result.last_bar],
        "data_sources": result.data_sources,
        "markets": [
            {k: getattr(m, k) for k in ("market", "currency", "starting_cash", "final_equity", "total_return",
                                         "cagr", "sharpe", "max_drawdown", "trades", "fees",
                                         "buy_and_hold_return", "bh_cagr", "bh_sharpe", "bh_max_drawdown")}
            for m in result.markets
        ],
        "suspicious_data": flags,
    }


def main() -> None:
    try:
        out = _run(json.loads(sys.argv[1]))
    except Exception as exc:  # noqa: BLE001 - 把错误带回 MCP 服务器
        out = {"error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.flush()
    print(RESULT_MARKER + json.dumps(out, ensure_ascii=False, default=float), flush=True)


if __name__ == "__main__":
    # Windows 管道可能默认使用 GBK，调用方按 UTF-8 读取。
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    main()
