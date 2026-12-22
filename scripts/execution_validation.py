"""Evaluate raw-price execution constraints using fixed, public ETF inputs only."""
import argparse
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import pandas as pd

from prism_trader.backtest.execution_lab import compare
from prism_trader.paper.shadow import momentum_replay
from prism_trader.walkforward import exchange_days

POOL = ["XLF.US", "XLK.US", "XLV.US", "XLE.US", "XLI.US"]
BENCHMARK = "SPY.US"
DISTRIBUTION = date(2016, 9, 19)


def load_market(folder, days):
    frames, hashes = {}, {}
    for symbol in [*POOL, BENCHMARK]:
        path = folder / (symbol + ".csv")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{symbol} 需要普通文件")
        raw = path.read_bytes()
        hashes[symbol] = sha256(raw).hexdigest()
        frame = pd.read_csv(BytesIO(raw), index_col="trade_date")
        if not pd.DatetimeIndex(frame.index).equals(pd.DatetimeIndex(days)):
            raise ValueError(f"{symbol} 交易日不完整")
        frame.index = days
        columns = ["open", "close", "adj_open", "adj_close", "split", "volume", "dividend"]
        frame = frame[columns].astype(float)
        values = frame.to_numpy()
        if not np.isfinite(values).all() or (values[:,:-1] <= 0).any() or (values[:,-1] < 0).any():
            raise ValueError(f"{symbol} 行情或公司行动数据异常")
        factor = frame.adj_close / frame.close
        if not np.allclose(factor, frame.adj_open/frame.open, rtol=1e-6, atol=0):
            raise ValueError(f"{symbol} 开收盘复权口径不一致")
        implied = frame.close.shift()/frame.split * (1 - factor.shift()*frame.split/factor)
        if ((implied-frame.dividend).abs().iloc[1:] > .01).any():
            raise ValueError(f"{symbol} 分派与复权变化不符")
        if symbol == "XLF.US" and DISTRIBUTION in frame.index:
            # Yahoo encodes the XLRE spin-off as a 1.231 split. Model cash in lieu.
            if frame.at[DISTRIBUTION, "split"] != 1.231 or frame.at[DISTRIBUTION, "dividend"]:
                raise ValueError("请复核 XLF 实物分派口径")
            frame.at[DISTRIBUTION, "split"] = 1.
            frame.at[DISTRIBUTION, "dividend"] = .139146 * 31.99
        if (frame.split % 1 != 0).any():
            raise ValueError("需人工核对非整数拆股事件")
        frames[symbol] = frame
    return frames, hashes


def evaluate(frames, first, *, experiment=compare):
    adjusted = {s: f[["adj_open", "adj_close"]].rename(
        columns={"adj_open":"open", "adj_close":"close"}) for s, f in frames.items()}
    results = {}
    for cost in (10, 20):
        run = momentum_replay(adjusted, POOL, BENCHMARK, cost_bps=cost, first_signal=first)
        results[str(cost)] = experiment(frames, POOL, BENCHMARK, run)
    return results


def main():
    from reentry_holdout import WINDOWS

    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    experiments = parser.add_mutually_exclusive_group()
    experiments.add_argument("--risk-balance", action="store_true", help="对照相同仓位下的风险分配")
    experiments.add_argument("--core-satellite", action="store_true", help="附加固定核心与卫星方案")
    args = parser.parse_args()
    experiment = compare
    if args.core_satellite:
        from prism_trader.backtest.core_satellite import evaluate as experiment
    elif args.risk_balance:
        from prism_trader.backtest.risk_balance import evaluate as experiment
    days = exchange_days("US", WINDOWS["early"][0], WINDOWS["late"][2])
    frames, hashes = load_market(args.folder, days)
    result = {"sha256": hashes}
    for name, (start, cutoff, end) in dict(WINDOWS, seen=(date(2019,1,1), None, date(2025,12,31))).items():
        subset = {s: f.loc[start:end] for s,f in frames.items()}
        first = next(day for day in days if day >= cutoff) if cutoff else None
        result[name] = evaluate(subset, first, experiment=experiment)
    content = json.dumps(result, ensure_ascii=False, allow_nan=False)
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(content)


if __name__ == "__main__":
    main()
