"""Read-only rolling diagnostics from a single shadow replay."""
from __future__ import annotations

import json
from datetime import date
from statistics import fmean


def _block(samples, key):
    def mean(name, field="net"):
        return fmean(row["trials"][name][field] for row in samples)

    net = mean(key)
    return dict(first_signal=samples[0]["signal"], last_close=samples[-1]["as_of"],
                net=net, profitable=sum(r["trials"][key]["net"] > 0 for r in samples),
                vs_equal=net - mean("equal"), vs_static=net - mean("ungated"),
                vs_benchmark=net - mean("benchmark"), cost=mean(key, "cost"),
                double_vs_equal=mean(key, "double_cost") - mean("equal", "double_cost"))


def _diagnose(samples, key):
    recent = _block(samples[-6:], key)
    prior = _block(samples[-12:-6], key)
    change = recent["vs_equal"] - prior["vs_equal"]
    direction = "扩大" if change > 1e-12 else "缩小" if change < -1e-12 else "持平"
    message = (f"截至 {recent['last_close']}，最近 6 段中有 {recent['profitable']} 段盈利，"
               f"平均每段扣费后收益 {recent['net']:+.2%}，相对观察池等权 {recent['vs_equal']:+.2%}。"
               f"相对收益比前 6 段变动 {change*100:+.2f} 个百分点。"
               f"双倍费用下相对等权 {recent['double_vs_equal']:+.2%}。")
    return dict(recent=recent, prior=prior, change=change, direction=direction, message=message)


def monitor(replay):
    """Greedily fix non-overlapping 20-session samples in maturity order."""
    reviews = sorted((r for r in replay["reviews"] if r["horizon"] == 20),
                     key=lambda r: (r["as_of"], r["signal"]))
    samples = []
    cursor = 0
    history = []
    for day in sorted({d["session"] for d in replay["decisions"]} | {replay["end"]}):
        cutoff = date.fromisoformat(day)
        while cursor < len(reviews) and date.fromisoformat(reviews[cursor]["as_of"]) <= cutoff:
            row = reviews[cursor]
            cursor += 1
            signal = date.fromisoformat(row["signal"])
            if signal >= date.fromisoformat(row["as_of"]):
                raise ValueError("观察期日期无效")
            # A signal at the previous close enters at the next open.
            if not samples or signal >= date.fromisoformat(samples[-1]["as_of"]):
                samples.append(row)
        strategies = {}
        if len(samples) >= 12:
            for key in samples[-1]["trials"]:
                if key.startswith("strategy:"):
                    strategies[key] = _diagnose(samples, key)
        history.append(dict(as_of=day, count=len(samples), excluded=cursor-len(samples),
                            windows=[(s["signal"], s["as_of"]) for s in samples[-12:]],
                            strategies=strategies,
                            note=("区间不重叠，仍可能相关。只描述历史，不自动改变配置。"
                                  if strategies else "证据不足，需 12 个不重叠的 20 日区间。")))
    return history


if __name__ == "__main__":
    from prism_trader.paper.shadow import demo

    print(json.dumps(dict(source="合成示例，仅用于核对计算", history=monitor(demo())),
                     ensure_ascii=False, allow_nan=False))
