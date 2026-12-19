"""Read-only decision review. Score only complete, matched paper round trips."""

import hashlib
import json
import math
import sqlite3
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

from prism_trader.paper.agent import HOLD, read_ledger


def number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("复盘数值无效")
    return value


def decision(root, code, row):
    day = date.fromisoformat(row["signal_session"]).isoformat()
    saved = row["decision"]
    raw = (root / "results/agent" / f"{code}-{day}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != saved["sha256"]:
        raise ValueError("原始研究记录摘要与账本不符")
    report = json.loads(raw)
    if (report["session"] != day or report["market"] != code or report["horizon"] != HOLD
            or report["shortlist"] != saved["picks"] or report["policy"] != saved["policy"]
            or report["schema"] != "prism.agent.v1" or report.get("preview")):
        raise ValueError("研究记录与已结算决策不一致")
    return report


def regime(report):
    rank = report.get("radar", {}).get("volatility_percentile")
    if rank is None:
        return "unknown"
    if not 0 <= number(rank) <= 1:
        raise ValueError("波动分位无效")
    return "low" if rank < 1/3 else "mid" if rank < 2/3 else "high"


def score(buy, sell, forecast, bucket, entry, exit_day):
    for order in (buy, sell):
        gross_amount = number(order["reference"]) * number(order["quantity"])
        adjusted = gross_amount + (1 if order["side"] == "BUY" else -1) * number(order["slippage"])
        if (gross_amount <= 0 or order["slippage"] < 0 or number(order["fee"]) < 0
                or not math.isclose(adjusted, number(order["amount"]), abs_tol=.011, rel_tol=0)):
            raise ValueError("参考价与成交金额无法对账")
    quantity = number(buy["quantity"])
    cost = number(buy["amount"]) + number(buy["fee"])
    ref = number(buy["reference"])
    if (quantity <= 0 or cost <= 0 or ref <= 0 or sell["quantity"] != quantity
            or sell["sha256"] != buy["sha256"] or sell["status"] != "filled"
            or not math.isclose(number(sell["amount"]) - number(sell["fee"]) - cost,
                                number(sell["realized"]), abs_tol=.005, rel_tol=0)):
        raise ValueError("模拟成交与平仓盈亏无法对账")
    gross = number(sell["reference"]) / ref - 1
    net = sell["realized"] / cost
    result = dict(symbol=buy["symbol"], signal=buy["signal"], entry=entry, exit=exit_day,
                  volatility=bucket, gross=gross, net=net, cost_flip=gross > 0 and net <= 0,
                  forecast=None)
    if all(k in forecast for k in ("p10", "p50", "p90", "baseline_p50")):
        lo, mid, hi, base = [number(forecast[k]) for k in ("p10", "p50", "p90", "baseline_p50")]
        if not lo <= mid <= hi:
            raise ValueError("原始预测分位数顺序无效")
        result["forecast"] = dict(p10=lo, p50=mid, p90=hi, baseline_p50=base,
                                  error=gross-mid, baseline_error=gross-base,
                                  outcome="below" if gross < lo else "above" if gross > hi else "inside")
    return result


def summarize(trades):
    forecasts = [t["forecast"] for t in trades if t["forecast"] is not None]
    outcomes = Counter(f["outcome"] for f in forecasts)
    wins = sum(t["net"] > 0 for t in trades)
    return dict(closed=len(trades), forecast_count=len(forecasts),
                signal_days=len({t["signal"] for t in trades}),
                net_wins=wins, net_win_rate=wins/len(trades) if trades else None,
                mean_net=fmean(t["net"] for t in trades) if trades else None,
                cost_flips=sum(t["cost_flip"] for t in trades),
                below_p10=outcomes["below"], above_p90=outcomes["above"],
                coverage80=outcomes["inside"]/len(forecasts) if forecasts else None,
                mean_error=fmean(f["error"] for f in forecasts) if forecasts else None,
                median_mae=fmean(abs(f["error"]) for f in forecasts) if forecasts else None,
                baseline_mae=fmean(abs(f["baseline_error"]) for f in forecasts) if forecasts else None)


def recurring(trades):
    days = defaultdict(set)
    for trade in trades:
        forecast = trade["forecast"]
        if trade["cost_flip"]:
            days["扣费后未能保住毛盈利"].add(trade["signal"])
        if forecast and forecast["outcome"] == "below":
            days["收益跌破预测下界"].add(trade["signal"])
        if forecast and abs(forecast["error"]) > abs(forecast["baseline_error"]):
            days["近邻预测误差大于基线"].add(trade["signal"])
    return [f"{name}的情况出现在 {len(dates)} 个不同信号日。" for name, dates in days.items()
            if len(dates) >= 2]


def findings(stats, counts, trades):
    lines = []
    if not stats["closed"]:
        lines.append("还没有完整平仓交易，暂不评价预测。")
    else:
        lines.append(f"已平仓 {stats['closed']} 笔，扣费后盈利 {stats['net_wins']} 笔。")
    if stats["cost_flips"]:
        lines.append(f"{stats['cost_flips']} 笔毛收益为正，计入费用和滑点后未盈利。")
    if stats["forecast_count"]:
        lines.append(f"有预测的 {stats['forecast_count']} 笔中，{stats['below_p10']} 笔跌破原预测下界。")
        if stats["median_mae"] >= stats["baseline_mae"]:
            lines.append("近邻中位数的平均绝对误差未低于历史基线，建议检查预测偏差。")
    if stats["closed"] != stats["forecast_count"]:
        lines.append("部分平仓记录缺少预测分位数，已从预测评分中排除。")
    if counts["missing_days"]:
        lines.append("部分日期没有决策记录，已与主动观望分开。")
    lines.extend(recurring(trades))
    lines.append("仅统计已成交并平仓的样本，持有期可能重叠，不能据此推断策略持续有效。")
    return lines


def weekly(rows, closed):
    """Use settlement dates for performance and exit dates for realized trade quality."""
    from prism_trader.research.agent_validation import trailing

    last = date.fromisoformat(rows[-1]["session"])
    monday = last - timedelta(days=last.weekday())
    periods = []
    for offset in (0, 7):
        start = monday - timedelta(days=offset)
        stop = start + timedelta(days=7)
        end = len(rows)
        while end and date.fromisoformat(rows[end-1]["session"]) >= stop:
            end -= 1
        first = end
        while first and date.fromisoformat(rows[first-1]["session"]) >= start:
            first -= 1
        if first == end:
            continue
        period = rows[first:end]
        result = trailing(rows[:end], len(period))
        exits = [t for t in closed if start <= date.fromisoformat(t["exit"]) < stop]
        quality = summarize(exits)
        cancelled = sum(o["status"] == "cancelled" for row in period for o in row["orders"])
        alerts = []
        for n, label in ((result["missing_decisions"], "个结算日缺少对应决策"),
                         (cancelled, "笔模拟订单取消"),
                         (quality["cost_flips"], "笔平仓扣费后由盈利转为不盈利"),
                         (quality["below_p10"], "笔平仓毛收益低于预测第 10 百分位")):
            if n:
                alerts.append(f"{n} {label}")
        strategy = result["strategy"]
        excess = result["excess_return"]
        attribution = result["attribution"]
        periods.append(dict(
            week_start=start.isoformat(), first=period[0]["session"], through=period[-1]["session"],
            sessions=len(period), missing=result["missing_decisions"], cancelled=cancelled,
            strategy=strategy["total_return"], benchmark=result["benchmark"]["total_return"],
            excess=excess, drawdown=strategy["max_drawdown"],
            cost_drag=attribution["fees"] + attribution["slippage"], quality=quality, alerts=alerts,
            summary=(f"截至 {period[-1]['session']}，本周已结算 {len(period)} 日，"
                     f"模拟收益 {strategy['total_return']:.2%}，相对基准 {excess*100:+.2f} 个百分点。"
                     f"平仓 {len(exits)} 笔，扣费后盈利 {quality['net_wins']} 笔。")))
    return periods


def review(code, root=Path("."), *, details=False):
    if code not in ("US", "HK"):
        raise ValueError("市场仅支持 US 或 HK")
    try:
        return _review(code, root, details)
    except (KeyError, TypeError, AttributeError, OSError, ArithmeticError, sqlite3.Error) as exc:
        raise ValueError("无法核对账本或原始决策，请检查文件是否完整") from exc


def _review(code, root, details):
    rows, last_registered = read_ledger(code, root)
    if not rows:
        return dict(status="missing", market=code)
    counts = dict(missing_days=0, wait_days=0, candidate_days=0, cancelled=0, open_trades=0)
    active, closed = {}, []
    for i, row in enumerate(rows):
        session = date.fromisoformat(row["session"]).isoformat()
        if row["signal_session"] >= session or (i and row["signal_session"] != rows[i-1]["session"]):
            raise ValueError("结算日期不连续")
        saved = row["decision"]
        candidates = {}
        if saved is None:
            counts["missing_days"] += 1
        else:
            report = decision(root, code, row)
            candidates = {d["symbol"]: d for d in report["decisions"] if d["action"] == "candidate"}
            if set(candidates) != set(saved["picks"]):
                raise ValueError("原始候选清单不匹配")
            counts["candidate_days" if candidates else "wait_days"] += 1
        for order in row["orders"]:
            symbol = order["symbol"]
            key = (order["signal"], symbol)
            if order["side"] == "BUY":
                if (symbol not in candidates or order["signal"] != row["signal_session"]
                        or order["sha256"] != saved["sha256"]):
                    raise ValueError("买单与信号不匹配")
                forecast = candidates.pop(symbol)
                if order["status"] == "cancelled":
                    counts["cancelled"] += 1
                elif order["status"] == "filled":
                    active[key] = (i, order, forecast, regime(report), session)
                else:
                    raise ValueError("未知成交状态")
            elif order["side"] == "SELL" and key in active:
                start, buy, forecast, bucket, entry = active.pop(key)
                if i-start+1 != HOLD:
                    raise ValueError("持有期与预测窗口不一致")
                closed.append(score(buy, order, forecast, bucket, entry, session))
            else:
                raise ValueError("无法匹配开仓记录")
        if candidates or len(active) != len(row["positions"]):
            raise ValueError("候选或持仓与流水不一致")
        for (signal, symbol), (start, buy, _, _, _) in active.items():
            position = row["positions"][symbol]
            if (position["signal"] != signal or position["sha256"] != buy["sha256"]
                    or position["quantity"] != buy["quantity"] or position["age"] != i-start+1
                    or i-start+1 >= HOLD):
                raise ValueError("持仓与开仓记录不一致")
    counts["open_trades"] = len(active)
    groups = defaultdict(list)
    for trade in closed:
        groups[trade["volatility"]].append(trade)
    stats = summarize(closed)
    result = dict(schema="prism.agent-review.v1", status="ok", market=code, unit="decimal",
                  through=session, sessions=len(rows), pending=last_registered == session,
                  counts=counts, quality=stats, findings=findings(stats, counts, closed),
                  weeks=weekly(rows, closed),
                  by_volatility={k: summarize(v) for k, v in groups.items()})
    if details:
        result["trades"] = closed
    return result
