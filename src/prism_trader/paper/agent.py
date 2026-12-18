"""Isolated end-of-day simulation for published research decisions. No broker I/O."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pandas as pd

from prism_trader.markets import MARKETS, close_timestamp, open_timestamp
from prism_trader.minutes import market_zone
from prism_trader.paper.risk import KillSwitch
from prism_trader.research.agent import session_window
from prism_trader.research.radar import BENCHMARKS

CAPITAL = 1_000_000
SLOTS = 5
HOLD = 20
SLIP = Decimal("0.0005")
FEES = {"US": Decimal("0.0005"), "HK": Decimal("0.0013")}


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def decisions(folder, market, daily, now):
    records = {}
    for path in sorted(folder.glob(f"{market.code}-????-??-??.json")):
        raw = path.read_bytes()
        r = json.loads(raw)
        if not isinstance(r, dict) or not isinstance(r.get("daily"), dict):
            raise ValueError(f"{path.name} 决策结构无效")
        day = date.fromisoformat(r["session"])
        start, finish = pd.Timestamp(r["as_of"]), pd.Timestamp(r["decided_at"])
        picks = r["shortlist"]
        if (r["schema"] != "prism.agent.v1" or r["policy"] != "knn20-v1"
                or r.get("preview") or r["fresh"] is not True or r["horizon"] != HOLD
                or r["market"] != market.code or path.stem != f"{market.code}-{day}"
                or not start.tzinfo or not finish.tzinfo
                or not close_timestamp(day, market) <= start <= finish <= now
                or session_window(finish, market) != day
                or any(r["daily"][k] != v for k, v in daily.describe().items())
                or not isinstance(picks, list) or len(set(picks)) != len(picks)
                or set(picks) != {d["symbol"] for d in r["decisions"] if d["action"] == "candidate"}
                or r["verdict"] != ("review" if picks else "wait")):
            raise ValueError(f"{path.name} 决策格式、市场、时间或行情口径不符")
        for symbol in picks:
            market_zone(symbol)
            if not symbol.endswith("." + market.code) or symbol == BENCHMARKS[market.code]:
                raise ValueError("候选市场或代码错误")
        records[day] = dict(sha256=hashlib.sha256(raw).hexdigest(), picks=picks,
                            decided_at=r["decided_at"], basis=daily.describe(), policy=r["policy"])
    if not records:
        raise ValueError("未找到该市场 daily-agent 正式记录")
    return records


def simulate(market, records, frames, flags, lots):
    """Yield one snapshot per completed benchmark session after the first signal."""
    bench = BENCHMARKS[market.code]
    rate = FEES[market.code]
    for symbol, frame in frames.items():
        frame.index = frame.index.tz_convert(market.tz).date
        marked = flags.loc[flags.symbol == symbol, "trade_date"]
        frame.drop(index=pd.to_datetime(marked).dt.date, errors="ignore", inplace=True)
    calendar = frames[bench].index
    first = min(records)
    if not set(records).issubset(calendar) or any(
        day >= first and day not in calendar for frame in frames.values() for day in frame.index
    ) or any(s == bench and pd.Timestamp(d).date() >= first
             for s, d in zip(flags.symbol, flags.trade_date)):
        raise ValueError("基准交易日缺失或存在质量标记，暂停结算")
    sessions = sorted(d for d in calendar if d >= first)
    cash = Decimal(CAPITAL)
    holdings = {}
    initial = None
    for previous, day in zip(sessions, sessions[1:]):
        signal = records.get(previous)
        if signal and pd.Timestamp(signal["decided_at"]) >= open_timestamp(day, market):
            raise ValueError("不能使用开盘后产生的决策")
        orders = []
        opening_cash = cash
        picks = signal["picks"] if signal else ()
        for symbol in picks:
            order = dict(symbol=symbol, side="BUY", signal=str(previous), sha256=signal["sha256"],
                         status="cancelled", quantity=0)
            orders.append(order)
            frame = frames[symbol]
            lot = lots.get(symbol) if market.code == "HK" else 1
            if symbol in holdings or len(holdings) >= SLOTS:
                order["reason"] = "已持有或仓位已满"
            elif type(lot) is not int or lot <= 0:
                order["reason"] = "缺少有效每手股数"
            elif day not in frame.index or previous not in frame.index:
                order["reason"] = "信号日或成交日行情缺失或被标记"
            else:
                ref = Decimal(str(frame.at[day, "open"]))
                price = ref * (1 + SLIP)
                budget = min(cash, Decimal(CAPITAL) / SLOTS)
                qty = int(budget / (price * (1 + rate) * lot)) * lot
                if not qty:
                    order["reason"] = "预算不足一手"
                    continue
                gross = money(price * qty)
                fee = money(gross * rate)
                if gross + fee > budget:
                    order["reason"] = "费用取整后超过预算"
                    continue
                cash -= gross + fee
                order.update(status="filled", quantity=qty, reference=float(ref), price=float(price),
                             fee=float(fee), slippage=float(money((price-ref)*qty)), amount=float(gross))
                holdings[symbol] = dict(quantity=qty, cost=gross + fee, age=0, entry=str(day),
                                        signal=str(previous), sha256=signal["sha256"])

        positions = {}
        market_value = Decimal(0)
        for symbol, holding in list(holdings.items()):
            if day not in frames[symbol].index:
                raise ValueError(f"{day} {symbol} 持仓行情缺失或被标记，暂停结算")
            close = Decimal(str(frames[symbol].at[day, "close"]))
            qty = holding["quantity"]
            holding["age"] += 1
            if holding["age"] == HOLD:
                price = close * (1 - SLIP)
                gross = money(price * qty)
                fee = money(gross * rate)
                cash += gross - fee
                orders.append(dict(symbol=symbol, side="SELL", status="filled", quantity=qty,
                                   signal=holding["signal"], sha256=holding["sha256"],
                                   reference=float(close), price=float(price), amount=float(gross),
                                   slippage=float(money((close-price)*qty)), fee=float(fee),
                                   realized=float(gross-fee-holding["cost"])))
                del holdings[symbol]
            else:
                value = money(close * qty)
                market_value += value
                positions[symbol] = dict(holding, cost=float(holding["cost"]), close=float(close),
                                         value=float(value), unrealized=float(value-holding["cost"]))
        equity = cash + market_value
        if initial is None:
            initial = Decimal(str(frames[bench].at[day, "open"]))
        index_close = Decimal(str(frames[bench].at[day, "close"]))
        yield dict(session=str(day), signal_session=str(previous), decision=signal,
                   opening_cash=float(opening_cash), cash=float(cash), positions=positions,
                   orders=orders, equity=float(equity), total_return=float(equity/CAPITAL-1),
                   benchmark_close=float(index_close), benchmark_entry=float(initial),
                   benchmark_return=float(index_close/initial-1),
                   excess_return=float(equity/CAPITAL-index_close/initial))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)


def settle(db, daily, code, lots, now, root=Path(".")):
    if KillSwitch(root / "data/paper/kill_switch.json").status()["active"]:
        raise ValueError("全局熔断开启，暂停模拟结算")
    market = MARKETS[code]
    try:
        records = decisions(root / "results/agent", market, daily, now)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("正式决策损坏或缺少字段") from exc
    symbols = {BENCHMARKS[code]}
    for signal in records.values():
        symbols.update(signal["picks"])
    frames, flags, info = daily.load(db, sorted(symbols), as_of=now)
    rows = list(simulate(market, records, frames, flags, lots))
    folder = root / "data/agent-paper"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{code}.sqlite"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS signals (day TEXT PRIMARY KEY, digest TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS ledger (day TEXT PRIMARY KEY, snapshot TEXT)")
        saved = dict(conn.execute("SELECT day, digest FROM signals"))
        current = {str(day): r["sha256"] for day, r in records.items()}
        if not saved.items() <= current.items():
            raise ValueError("原始决策已变更或丢失，拒绝改写账本")
        old = list(conn.execute("SELECT day, snapshot FROM ledger ORDER BY day"))
        new = [(r["session"], encode(r)) for r in rows]
        if new[:len(old)] != old:
            raise ValueError("历史行情、决策或结算结果发生变化，拒绝改写账本")
        conn.executemany("INSERT INTO signals VALUES (?,?)", current.items() - saved.items())
        conn.executemany("INSERT INTO ledger VALUES (?,?)", new[len(old):])
    return dict(added=len(new)-len(old), daily=info, account=status(code, root))


def read_ledger(code, root=Path(".")):
    path = root / "data/agent-paper" / f"{code}.sqlite"
    rows = []
    last_signal = None
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
            rows = [json.loads(r[0]) for r in conn.execute("SELECT snapshot FROM ledger ORDER BY day")]
            last_signal = conn.execute("SELECT max(day) FROM signals").fetchone()[0]
    return rows, last_signal


def status(code, root=Path(".")):
    rows, last_signal = read_ledger(code, root)
    orders = [dict(o, session=r["session"]) for r in rows for o in r["orders"]]
    latest = rows[-1] if rows else None
    pending = last_signal if not latest or last_signal == latest["session"] else None
    return dict(schema="prism.agent-paper.v1", market=code, currency=MARKETS[code].currency,
                capital=CAPITAL, fee_rate=float(FEES[code]), slippage_rate=float(SLIP),
                slots=SLOTS, holding_sessions=HOLD,
                cash=latest["cash"] if latest else CAPITAL, equity=latest["equity"] if latest else CAPITAL,
                basis=rows[0]["decision"]["basis"] if rows else None,
                benchmark=BENCHMARKS[code], latest=latest, pending_session=pending,
                total_fees=round(sum(o.get("fee", 0) for o in orders), 2),
                total_slippage=round(sum(o.get("slippage", 0) for o in orders), 2),
                curve=[{k: r[k] for k in ("session", "equity", "total_return", "benchmark_return",
                                          "excess_return")} for r in rows],
                orders=orders)


def chart(account, path):
    """Standalone indexed growth chart. Only dates, returns and the benchmark leave the ledger."""
    rows = account["curve"]
    if not rows or path.suffix.lower() != ".svg":
        raise ValueError("需有已结算净值并指定新的 .svg 文件")
    series = [[0.] + [r[k] for r in rows] for k in ("total_return", "benchmark_return")]
    low = min(-.001, *map(min, series))
    high = max(.001, *map(max, series))
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 400">',
        '<rect width="820" height="400" fill="#fafbf8"/>',
        '<g font-family="sans-serif" fill="#193631" font-size="14">',
        '<text x="80" y="35" font-size="20" font-weight="bold">Prism · 模拟累计收益</text>',
        f'<text x="80" y="375">{date.fromisoformat(rows[0]["session"])} 开盘</text>',
        f'<text x="790" y="375" text-anchor="end">{date.fromisoformat(rows[-1]["session"])} 收盘</text>',
    ]
    for i in range(5):
        y = 80 + 65*i
        value = high - (high-low)*i/4
        parts.append(f'<path d="M80 {y}H790" stroke="#d4e0dc"/>')
        parts.append(f'<text x="70" y="{y+5}" text-anchor="end">{value:.2%}</text>')
    for i, (values, color, label) in enumerate(zip(series, ["#007563", "#a85517"],
                                                 ["模拟账户", account["benchmark"]])):
        points = " ".join(f"{80+j*710/len(rows):.2f},{80+260*(high-v)/(high-low):.2f}"
                          for j, v in enumerate(values))
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{points}"/>')
        parts.append(f'<text x="{405+i*195}" y="35" fill="{color}">{label} {values[-1]:+.2%}</text>')
    with path.open("x", encoding="utf-8") as out:
        out.write("".join(parts) + "</g></svg>")
