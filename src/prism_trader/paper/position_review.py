"""Per-symbol contributions from a single next-open decision, frozen to maturity."""
from math import isclose


_LABELS = {"enter": "买入", "increase": "加仓", "reduce": "减仓",
           "exit": "卖出", "hold": "持有", "skip": "放弃买入"}


def _action(old, new):
    if not old:
        return "enter" if new else "skip"
    if not new:
        return "exit"
    if isclose(old, new, abs_tol=1e-12):
        return "hold"
    return "increase" if new > old else "reduce"


def review_positions(frozen, opens, closes, base, cost_bps):
    """Compare each sleeve in initial NAV units. Cash earns zero."""
    books = {k: frozen[k][1] for k in ("chosen", "ungated", "unchanged")}
    rows = {}
    for symbol in sorted(set().union(*books.values())):
        price = float(opens[symbol])
        move = float(closes[symbol]) / price - 1
        weights = {k: float(book.get(symbol, 0.) * price / base) for k, book in books.items()}
        old = weights["unchanged"]
        action = _action(old, weights["chosen"])
        # Include the cost of selling an existing position in the cash alternative.
        weights["cash"] = 0.
        costs = {k: abs(w - old) * cost_bps / 10000 for k, w in weights.items()}
        net = {k: w * move - costs[k] for k, w in weights.items()}
        edges = {k: net["chosen"] - net[k] for k in ("unchanged", "ungated", "cash")}
        reference, label = {"skip": ("ungated", "按静态权重买入"),
                            "hold": ("cash", "卖出换现金")}.get(action, ("unchanged", "保持原仓位"))
        rows[symbol] = dict(
            action=action, opening_weights=weights, price_return=move, costs=costs,
            net_contributions=net, edges=edges, reference=reference,
            message=(f"{_LABELS[action]} {symbol}，与{label}相比，"
                     f"扣费后对组合收益的影响为 {edges[reference]*100:+.3f} 个百分点。"))
    return rows
