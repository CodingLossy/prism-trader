"""Audit local Yahoo and Tencent raw ETF snapshots without loading private stores."""
import argparse
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import pandas as pd

from prism_trader.data.xcheck import PRICE_REL_TOL
from prism_trader.markets import split_symbol, tick_size
from prism_trader.walkforward import exchange_days

FIELDS = ["open", "high", "low", "close"]


def read_file(folder, symbol):
    path = folder / (symbol + ".csv")
    if not path.exists():
        return pd.DataFrame(columns=FIELDS, index=pd.DatetimeIndex([])), None
    if path.is_symlink() or not path.is_file():
        raise ValueError("只接受普通 CSV 文件")
    raw = path.read_bytes()
    frame = pd.read_csv(BytesIO(raw), index_col="trade_date", usecols=["trade_date", *FIELDS])
    frame.index = pd.DatetimeIndex(frame.index)
    if (frame.index.hasnans or frame.index.tz is not None or not frame.index.is_unique
            or not frame.index.is_monotonic_increasing or not frame.index.equals(frame.index.normalize())):
        raise ValueError(f"{symbol} 日期无效、重复或乱序")
    return frame[FIELDS].astype(float), sha256(raw).hexdigest()


def audit(symbol, primary, reference, sessions):
    days = pd.DatetimeIndex(sessions)
    if days.empty or not days.is_unique or not days.is_monotonic_increasing or days.hasnans:
        raise ValueError("需要完整交易日历")
    market = split_symbol(symbol)[1]
    common = days.intersection(primary.index).intersection(reference.index)
    def dates(index):
        return index.strftime("%Y-%m-%d").tolist()
    gaps = {}
    for name, frame in (("yahoo", primary), ("tencent", reference)):
        gaps[name] = dict(missing=dates(days.difference(frame.index)),
                          extra=dates(frame.index.difference(days)))
    x, y = (f.loc[common, FIELDS].to_numpy(dtype=float) for f in (primary, reference))
    valid = np.ones(len(common), dtype=bool)
    for values in (x, y):
        o, h, low, c = values.T
        valid &= (np.isfinite(values).all(axis=1) & (values > 0).all(axis=1)
                  & (np.nextafter(h, np.inf) >= np.maximum(o, c))
                  & (np.nextafter(low, 0.) <= np.minimum(o, c)))
    invalid = dates(common[~valid])
    x, y, common = x[valid], y[valid], common[valid]
    ticks = np.array([tick_size(price, market) for price in y.flat]).reshape(y.shape)
    mismatch = np.abs(x-y) > np.maximum(ticks, PRICE_REL_TOL*y) + 1e-9
    problems = {}
    for i in np.flatnonzero(mismatch.any(axis=1)):
        problems[common[i].date().isoformat()] = {
            FIELDS[j]: dict(yahoo=float(x[i,j]), tencent=float(y[i,j]))
            for j in np.flatnonzero(mismatch[i])}
    complete = len(common) == len(days) and not any(g["extra"] for g in gaps.values())
    return dict(expected=len(days), compared=len(common), gaps=gaps, invalid=invalid,
                status="matched" if complete and not problems else "review",
                matched=len(common)-len(problems), differences=problems,
                by_field=dict(zip(FIELDS, mismatch.sum(axis=0).tolist(), strict=True)))


def execution_impact(report, execution):
    """Count affected fill dates; a discrepancy does not identify the correct source."""
    flags = {}
    for symbol, audit_row in report["symbols"].items():
        if (not audit_row["sha256"]["yahoo"]
                or execution["sha256"].get(symbol) != audit_row["sha256"]["yahoo"]):
            raise ValueError("执行报告和核对行情版本不一致")
        missing = set(audit_row["gaps"]["tencent"]["missing"] + audit_row["invalid"])
        bad = {day for day, fields in audit_row["differences"].items() if "open" in fields}
        flags[symbol] = (missing, bad)
    impact = {}
    for period in ("early", "seen", "late"):
        impact[period] = {}
        for key, group in execution[period]["10"].items():
            previous = {}
            checked, unavailable, disputed = [], [], []
            for event in group["whole"]["orders"]:
                day = event["day"]
                for symbol, units in event["shares"].items():
                    if previous.get(symbol, 0) or units:
                        checked.append([day, symbol])
                        missing, bad = flags[symbol]
                        if day in missing:
                            unavailable.append([day, symbol])
                        elif day in bad:
                            disputed.append([day, symbol])
                previous = event["shares"]
            impact[period][key] = dict(positions_at_rebalance=len(checked),
                                       unavailable=unavailable, disputed=disputed)
    return impact


def main():
    from execution_validation import POOL, BENCHMARK
    parser = argparse.ArgumentParser()
    parser.add_argument("yahoo", type=Path)
    parser.add_argument("tencent", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--execution", type=Path)
    args = parser.parse_args()
    days = exchange_days("US", date(2007,1,1), date(2026,11,30))
    result = dict(adjusted_returns_checked=False, symbols={})
    for symbol in [*POOL, BENCHMARK]:
        left, first = read_file(args.yahoo, symbol)
        right, second = read_file(args.tencent, symbol)
        if first and first == second:
            raise ValueError("两份文件字节完全相同，需核实是否为独立来源")
        record = audit(symbol, left, right, days)
        result["symbols"][symbol] = dict(sha256=dict(yahoo=first, tencent=second), **record)
    if args.execution:
        result["whole_10bps"] = execution_impact(result, json.loads(args.execution.read_text(encoding="utf8")))
    content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(content)


if __name__ == "__main__":
    main()
