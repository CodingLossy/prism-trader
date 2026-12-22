"""Experimental strategy sizing for a separate shadow book, never the paper ledger."""
from math import fsum
from statistics import fmean


class Lifecycle:
    """Consume matured trial returns chronologically, even for paused sleeves."""

    def __init__(self, names):
        self.scales = dict.fromkeys(names, 1.)
        self.last_close = None
        self.count = 0
        self.block = []
        self.assessments = {}

    def observe(self, review):
        if review["horizon"] != 20:
            return
        if self.last_close and review["signal"] < self.last_close:
            return
        self.last_close = review["as_of"]
        self.count += 1
        self.block.append(review)
        if len(self.block) < 3:
            return
        if self.count >= 12:
            self._assess()
        self.block.clear()

    def _assess(self):
        for name, old in self.scales.items():
            def mean(key, field="net"):
                return fmean(r["trials"][key][field] for r in self.block)

            key = "strategy:" + name
            net = mean(key)
            edge = net - mean("equal")
            doubled = mean(key, "double_cost") - mean("equal", "double_cost")
            if net < -1e-12 and edge < -1e-12:
                scale = max(0., old - .5)
                reason = "净亏损且落后等权"
            elif net > 1e-12 and edge > 1e-12 and doubled > 1e-12:
                scale = min(1., old + .5)
                reason = "盈利且双倍费用下仍领先等权"
            else:
                scale = old
                reason = "未满足调整条件"
            self.scales[name] = scale
            self.assessments[name] = dict(
                start=self.block[0]["signal"], end=self.last_close,
                net=net, edge=edge, double_edge=doubled, before=old, scale=scale,
                message=(f"截至 {self.last_close} 的最近一组，平均每段净收益 {net:+.2%}，"
                         f"相对等权 {edge:+.2%}，双倍费用下相对等权 {doubled:+.2%}。"
                         f"{reason}，策略份额从 {old:.0%} 到 {scale:.0%}。"))

    def allocation(self, plan):
        if plan["status"] != "evaluated":
            return dict(status=plan["status"])
        targets = {}
        for symbol, row in plan["positions"].items():
            weighted = fmean(v * self.scales[k] for k, v in row["votes"].items())
            targets[symbol] = min(row["target"], weighted * plan["budget"])
        return dict(status="evaluated", count=self.count, last_close=self.last_close,
                    remaining=12-self.count if self.count < 12 else 3-len(self.block),
                    assessments=self.assessments.copy(), scales=self.scales.copy(),
                    target=targets, cash=max(0., 1-fsum(targets.values())))
