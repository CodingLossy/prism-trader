"""Optional historical shock experiment for close-dated advisory targets."""
from math import fsum, isfinite

import numpy as np

from prism_trader.paper.decision import decide


def stress_decision(*, loss_limit, **inputs):
    """Apply a common reduction after all existing allocation and risk constraints."""
    if type(loss_limit) not in (float, int) or not isfinite(loss_limit) or not 0 < loss_limit <= 1:
        raise ValueError("情景损失预算须大于零且不超过 1")
    plan = decide(**inputs)
    if plan["status"] != "evaluated":
        return plan
    rows = plan["positions"]
    symbols = [s for s, row in rows.items() if row["target"] or row["current"]]
    prices = inputs["closes"].iloc[-65:][symbols]
    values = prices.to_numpy(dtype=float, na_value=np.nan)
    if len(prices) < 65 or not np.isfinite(values).all() or (values <= 0).any():
        return dict(session=plan["session"], market=plan["market"], mode=plan["mode"],
                    status="unknown", message="缺少连续的有效收盘记录，无法评估情景损失。")
    moves = values[5:] / values[:-5] - 1
    if not np.isfinite(moves).all():
        raise ValueError("情景收益无效")

    def worst(field):
        # All securities experience the same historical dates, including offsets.
        returns = moves @ np.array([rows[s][field] for s in symbols], dtype=float)
        i = int(returns.argmin())
        if returns[i] >= 0:
            return dict(loss=0., start=None, end=None)
        return dict(loss=float(-returns[i]), start=prices.index[i].isoformat(),
                    end=prices.index[i+5].isoformat(),
                    contributions={s: float(-moves[i, j] * rows[s][field])
                                   for j, s in enumerate(symbols)})

    current, proposed = worst("current"), worst("target")
    scale = loss_limit / proposed["loss"] if proposed["loss"] > loss_limit else 1.
    target = {s: row["target"] * scale for s, row in rows.items()}
    cash = max(0., 1 - fsum(target.values()))
    loss = proposed["loss"] * scale
    return dict(status="evaluated", session=plan["session"], mode=plan["mode"],
                market=plan["market"], current=current, proposed=proposed,
                loss_limit=loss_limit, scale=scale, loss=loss, target=target, cash=cash,
                message=(f"最近 60 个五日区间重演时，原持仓最差损失 {current['loss']:.2%}，"
                         f"基础方案最差损失 {proposed['loss']:.2%}。按 {loss_limit:.2%} 的预算"
                         f"保留基础目标的 {scale:.1%}，现金占 {cash:.1%}，情景损失 {loss:.2%}。"
                         "未计费用及隔夜跳空，实际损失可能更大。"))
