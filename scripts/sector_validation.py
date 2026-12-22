"""Offline historical evaluation. Only consume a dedicated directory of fixed ETF files."""
import argparse
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import pandas as pd

from prism_trader.backtest import reentry_lab, reversal_lab, sector_lab
from prism_trader.paper.shadow import momentum_replay


def load_history(folder, sessions, *, symbols=sector_lab.SYMBOLS):
    dates = pd.DatetimeIndex(sessions)
    if len(dates) < 420 or not dates.is_unique or not dates.is_monotonic_increasing or dates.hasnans:
        raise ValueError("交易日历无效或不足 420 日")
    bars, hashes = {}, {}
    for symbol in symbols:
        path = folder / (symbol + ".csv")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{symbol} 文件缺失或不是普通文件")
        raw = path.read_bytes()
        hashes[symbol] = sha256(raw).hexdigest()
        frame = pd.read_csv(BytesIO(raw), usecols=["trade_date", "open", "high", "low", "close", "volume"])
        if not pd.DatetimeIndex(frame.trade_date).equals(dates):
            raise ValueError(f"{symbol} 与指定交易日历不符")
        values = frame[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
        o, h, low, c, _ = values.T
        if (not np.isfinite(values).all() or (values <= 0).any()
                or (np.nextafter(h, np.inf) < np.maximum(o, c)).any() or (np.nextafter(low, 0.) > np.minimum(o, c)).any()):
            raise ValueError(f"{symbol} 开高低收或成交量异常")
        frame["trade_date"] = dates.date
        bars[symbol] = frame
    return bars, hashes


def evaluate(bars):
    runs = {}
    for label, lab in (("rotation", sector_lab), ("reversal", reversal_lab)):
        report = lab.compare(bars)
        if not report["runs"]:
            raise ValueError("未达到共同评估期要求")
        for row in report["runs"]:
            row["decisions"] = len(row.pop("orders"))
        runs[label] = report
    # Preserve the original five-sector experiment independently of the 11-sector labs.
    universe = ["XLF.US", "XLK.US", "XLV.US", "XLE.US", "XLI.US"]
    frames = {s: bars[s].set_index("trade_date") for s in [*universe, "SPY.US"]}
    runs["shadow"] = []
    for cost in (10, 20):
        replay = momentum_replay(frames, universe, "SPY.US", cost_bps=cost)
        decisions = replay["decisions"]
        grouped = [d["concentration"]["groups"] for d in decisions
                   if d["concentration"]["status"] == "evaluated"]
        runs["shadow"].append(dict(cost_bps=cost, start=replay["start"], end=replay["end"],
                                   signals=len(decisions), unknown=len(decisions)-len(grouped),
                                   caps=sum(any(g["weight"] > .5 for g in groups) for groups in grouped),
                                   results=replay["results"],
                                   reentry=reentry_lab.compare(frames, universe, "SPY.US", replay)))
        if cost == 10:
            primary = replay
    return runs, primary


def main():
    from market_review import render
    from prism_trader.walkforward import exchange_days

    parser = argparse.ArgumentParser(description="本地美股复权日线离线验证，文件须已统一复权。")
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    if args.start >= args.end or args.end >= date.today():
        parser.error("请选择已结束的历史区间")
    days = exchange_days("US", args.start, args.end)
    bars, hashes = load_history(args.folder, days)
    report, primary = evaluate(bars)
    report["input"] = dict(sessions=len(days), first=str(days[0]), last=str(days[-1]),
                           sha256=hashes, calendar="XNYS", adjustment="调用方提供，未独立核验")
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    html = render(primary)
    args.output.mkdir()
    (args.output / "report.json").write_text(content, encoding="utf8")
    (args.output / "review.html").write_text(html, encoding="utf8")


if __name__ == "__main__":
    main()
