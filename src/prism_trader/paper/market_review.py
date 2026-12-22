"""Describe participation and recovery using only observations in a shadow decision."""
from statistics import fmean


def participation(plan, previous=None):
    if plan["status"] != "evaluated":
        return {"state": plan["status"], "message": plan["message"]}
    prior, now = plan["observations"]
    budget = plan["budget"]
    blockers = []
    if now["benchmark_return"] <= 0:
        blockers.append("基准近 20 日收益尚未转正")
    if now["breadth"] < .4:
        blockers.append("上涨占比低于 40%")
    if blockers:
        state, next_step = "空仓观察", "、".join(blockers) + "。基准转正且上涨占比至少 40% 才恢复部分预算。"
    elif budget < 1:
        state = "部分参与"
        next_step = ("今天已达标，下次收盘仍需基准为正且上涨占比至少 60%。"
                     if now["breadth"] >= .6 else "恢复全部预算需连续两次收盘基准为正且上涨占比至少 60%。")
    else:
        state, next_step = "允许参与", "基准近 20 日收益转为非正或上涨占比低于 40% 时，预算归零。"
    if plan["mode"] == "close_only":
        state = "只许减仓"
        next_step = "解除只减仓限制前，不允许新开仓或加仓。"
    spread = now["breadth"] - prior["breadth"]
    change = (f"与前一交易日相比，上涨占比变化 {spread*100:+.0f} 个百分点。"
              if spread else "上涨占比与前一交易日持平。")
    if now["benchmark_return"] > 0 and spread < 0:
        change += "基准近 20 日仍上涨，但参与上涨的标的变少了。"
    if previous is not None and previous["status"] == "evaluated":
        change += f"上次决策预算 {previous['budget']:.0%}，本次 {budget:.0%}。"
    return dict(state=state, message=change, next_step=next_step,
                breadth=now["breadth"], benchmark=now["benchmark_return"],
                prior_session=prior["session"], prior_breadth=prior["breadth"])


def timeline(run, history=()):
    """Compact report keyed by information date. Never project later outcomes backward."""
    reports = {item["as_of"]: item for item in history}
    frames = []
    previous = None
    for plan in run["decisions"]:
        day = plan["session"]
        snapshot = participation(plan, previous)
        rows = []
        for symbol, row in plan["positions"].items():
            rows.append(dict(symbol=symbol, action=row["action"], current=row["current"],
                             vote=fmean(row["votes"].values()), target=row["target"]))
        stress = plan.get("stress")
        report = reports.get(day, {})
        frames.append(dict(day=day, market=snapshot, budget=plan["budget"], cash=plan["cash"],
                           reason=plan["message"], rows=rows,
                           participation=plan.get("participation"), concentration=plan.get("concentration"),
                           lifecycle=plan.get("lifecycle"),
                           stress=stress and stress["message"], note=report.get("note"),
                           strategies={k: v["message"] for k, v in report.get("strategies", {}).items()}))
        previous = plan
    reviews = [dict(signal=r["signal"], horizon=r["horizon"], day=r["as_of"],
                    chosen=r["chosen"], unchanged=r["unchanged"], static=r["ungated"],
                    positions=[v["message"] for v in r.get("positions", {}).values()])
               for r in run["reviews"]]
    return dict(frames=frames, reviews=reviews, cost=run["cost_bps"], end=run["end"])
