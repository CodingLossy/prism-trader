"""Explicit, operator-selected projection of local simulated accounts. No broker access."""
import json
import math
import re
from collections import deque
from datetime import date, datetime


def require(condition):
    if not condition:
        raise ValueError("模拟账户记录无效")


def number(value, *, quantity=False):
    require(type(value) in (int, float) and 0 <= value <= 10**15 and math.isfinite(value))
    if quantity:
        require(type(value) is int and value > 0)
    return value


def symbol(value):
    require(re.fullmatch(r"[A-Z0-9.-]{1,20}\.(?:US|HK)", value))
    return value


def timestamp(value, now):
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None and stamp <= now)
    return stamp.isoformat()


def project(base, code, now):
    path = base / "accounts" / (code + ".json")
    require(not path.is_symlink())
    data = json.loads(path.read_text(encoding="utf8"))
    require(isinstance(data["pending_orders"], list) and len(data["positions"]) <= 100)
    positions = [
        {"symbol": symbol(name), "quantity": number(row["quantity"], quantity=True),
         "cost": number(row["avg_cost"])}
        for name, row in sorted(data["positions"].items())
    ]
    return {
        "id": code, "updated": timestamp(data["updated_at"], now),
        "cash": {market: number(data["cash"][market]) for market in ("US", "HK")},
        "positions": positions, "pending": len(data["pending_orders"]),
        "history": {"US": [], "HK": []},
        "last_run": None, "fill_count": 0, "fills": deque(maxlen=30),
    }


def fill_context(row, submitted, day):
    """Expose a numeric signal trace only. Never export order IDs or free text."""
    if not {"trade_date", "ref_price", "requested_quantity"} <= row.keys():
        return {}
    signal = date.fromisoformat(row["trade_date"])
    requested = number(row["requested_quantity"], quantity=True)
    price = number(row["ref_price"])
    require(signal < day and requested >= row["quantity"] and price > 0)
    trace = dict(date=signal.isoformat(), reference=price, requested=requested)
    if submitted and all(submitted.get(k) == row[k] for k in
                         ("symbol", "side", "trade_date", "ref_price")) and submitted["quantity"] == requested:
        basis = submitted["basis"]
        rule = basis["rule"]
        if rule == "ma_cross":
            fast, slow = number(basis["fast"]), number(basis["slow"])
            require(fast > 0 and slow > 0)
            trace.update(rule=rule, fast=fast, slow=slow)
        elif rule in ("global_tsmom", "low_vol_defense"):
            weight = number(basis["weight"])
            require(weight <= 1)
            trace.update(rule=rule, weight=weight)
    return {"signal": trace}


def paper_accounts(root, codes, now):
    if not 1 <= len(codes) <= 10 or len(set(codes)) != len(codes) or not all(
            re.fullmatch(r"H[0-9]{3,6}", code) for code in codes):
        raise ValueError("请指定 1 至 10 个不重复的模拟策略编号，如 H010")
    base = root / "data" / "paper"
    audit = base / "audit.jsonl"
    try:
        require(not any(p.is_symlink() for p in (base.parent, base, base / "accounts", audit)))
        accounts = {code: project(base, code, now) for code in codes}
        pending = {}
        with audit.open(encoding="utf8") as stream:
            for line in stream:
                row = json.loads(line)
                account = accounts.get(row.get("hypothesis_id"))
                if not account or row.get("broker") != "local":
                    continue
                key = (account["id"], row.get("order_id"))
                if row.get("event") == "order_submitted" and key[1] and row.get("basis"):
                    pending[key] = row
                if row.get("event") == "order_cancelled":
                    pending.pop(key, None)
                if row.get("event") == "paper_close":
                    for market, points in account["history"].items():
                        mark = row["markets"].get(market)
                        if not mark:
                            continue
                        day = date.fromisoformat(mark["date"])
                        equity = number(mark["equity"])
                        require(day <= now.date() and equity > 0)
                        if not points or day.isoformat() > points[-1]["date"]:
                            points.append({"date": day.isoformat(), "equity": equity})
                            del points[:-61]
                if row.get("event") == "paper_run":
                    account["last_run"] = timestamp(row["at"], now)
                if row.get("event") != "order_filled":
                    continue
                require(row["side"] in ("BUY", "SELL"))
                day = date.fromisoformat(row["fill_date"])
                require(day <= now.date())
                account["fills"].appendleft({
                    "date": day.isoformat(), "symbol": symbol(row["symbol"]), "side": row["side"],
                    "quantity": number(row["quantity"], quantity=True),
                    "price": number(row["price"]), "fee": number(row["fee"]),
                    **fill_context(row, pending.pop(key, None), day),
                })
                account["fill_count"] += 1
        return [dict(a, fills=list(a["fills"])) for a in accounts.values()]
    except (OSError, ValueError, AttributeError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError("无法读取本地模拟账户或审计记录，请核对策略编号和文件") from exc
