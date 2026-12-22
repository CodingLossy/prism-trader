"""Predefined monthly SPY core and a gated five-sector satellite, research only."""
from math import fsum, isclose

from prism_trader.backtest.execution_lab import compare


def allocations(schedules, benchmark):
    """Separate the effect of market timing from the satellite's sector choices."""
    if schedules["static"].keys() != schedules["dynamic"].keys():
        raise ValueError("调仓日不一致")
    books = {k: {} for k in ("core_only", "core_static", "core_dynamic", "market_matched", "buy_hold")}
    books["buy_hold"][min(schedules["dynamic"])] = {benchmark: .984}
    for day, dynamic in schedules["dynamic"].items():
        static = schedules["static"][day]
        if (benchmark in static or dynamic.keys() != static.keys()
                or not isclose(fsum(static.values()), .96, abs_tol=1e-10)
                or any(not 0 <= dynamic[k] <= v for k,v in static.items())):
            raise ValueError("需要原五行业基础配置，基准不能作为卫星标的")
        books["core_only"][day] = {benchmark: .60}
        for name, sleeve in (("core_static",static), ("core_dynamic",dynamic)):
            books[name][day] = {benchmark: .60, **{k: .40*w for k,w in sleeve.items()}}
        books["market_matched"][day] = {benchmark: fsum(books["core_dynamic"][day].values())}
    return books


def evaluate(frames, universe, benchmark, replay):
    return compare(frames, universe, benchmark, replay, variants=allocations)
