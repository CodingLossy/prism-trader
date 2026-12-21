"""模拟盘券商接口：支持本地模拟盘（LocalPaperBroker）与长桥模拟盘（LongbridgePaperBroker）。

安全红线（两道防线）：
1. ``LongbridgePaperBroker`` 只读取 ``LONGBRIDGE_PAPER_*`` 专用凭证，**绝不回退**到
   实盘用的 ``LONGBRIDGE_*`` 凭证；没配就拒绝运行。
2. 代码中硬编码 ``enable_papertrading=True``，长桥服务端会校验凭证是否属于模拟账户。

成交价口径与回测一致：信号在收盘后产生，订单在**下一个交易日开盘**成交。
本地模拟盘提交订单后先进入待成交队列，等行情库里有了下一交易日的开盘价再结算。
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from collections.abc import Callable
from datetime import date
from typing import Any, Protocol

from prism_trader.markets import MARKETS, round_to_tick, split_symbol
from prism_trader.paper.risk import OrderIntent, RiskConfig


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_dotenv_map(path: Path = Path(".env")) -> dict[str, str]:
    """轻量读取 .env（仅补足进程环境变量中未设置的键）。"""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@dataclass
class Position:
    symbol: str
    market: str
    currency: str
    quantity: int
    avg_cost: float
    market_price: float | None = None

    @property
    def market_value(self) -> float:
        px = self.market_price if self.market_price is not None else self.avg_cost
        return round(self.quantity * px, 2)


@dataclass
class AccountSnapshot:
    broker: str
    cash: dict[str, float]        # {"US": 100000.0, "HK": 800000.0}
    equity: dict[str, float]      # 各市场现金 + 持仓市值
    peak_equity: dict[str, float]
    drawdown: dict[str, float]    # (equity / peak_equity) - 1
    positions: dict[str, Position]
    updated_at: str | None = None
    pending_orders: list[dict[str, Any]] = field(default_factory=list)  # 等待下一开盘成交的订单


@dataclass
class OrderReceipt:
    order_id: str
    broker: str
    symbol: str
    market: str
    currency: str
    side: str
    quantity: int
    price: float
    fee: float
    status: str
    submitted_at: str
    remark: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# 给定 (股票代码, 订单所在交易日)，返回该交易日之后第一个交易日的 (日期, 开盘价)；还没有数据时返回 None
NextOpenLookup = Callable[[str, str], "tuple[date, float] | None"]


class PaperBroker(Protocol):
    mode_label: str

    def snapshot(self, latest_prices: dict[str, float], *, persist_peaks: bool = False) -> AccountSnapshot: ...

    def submit_order(self, intent: OrderIntent) -> OrderReceipt: ...

    def settle(self, next_open: NextOpenLookup) -> list[dict[str, Any]]: ...


class LocalPaperBroker:
    """本地持久化模拟盘（独立记账 USD/HKD，扣减与回测一致的双边费率）。"""

    mode_label = "local"

    def __init__(self, state_path: Path, config: RiskConfig) -> None:
        self.state_path = state_path
        self.config = config

    def _load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "cash": {k: float(v) for k, v in self.config.starting_cash.items()},
                "peak_equity": {k: float(v) for k, v in self.config.starting_cash.items()},
                "positions": {},
                "pending_orders": [],
                "orders_count": 0,
                "updated_at": None,
            }
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        state.setdefault("pending_orders", [])
        return state

    def _save(self, state: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def snapshot(self, latest_prices: dict[str, float], *, persist_peaks: bool = False) -> AccountSnapshot:
        state = self._load()
        cash = {m: round(float(state["cash"].get(m, self.config.starting_cash[m])), 2) for m in ("US", "HK")}
        positions: dict[str, Position] = {}
        mv_by_market = {"US": 0.0, "HK": 0.0}

        for sym, p in state.get("positions", {}).items():
            qty = int(p["quantity"])
            if qty <= 0:
                continue
            _, mkt = split_symbol(sym)
            avg_cost = float(p["avg_cost"])
            px = float(latest_prices.get(sym, avg_cost))
            pos = Position(
                symbol=sym,
                market=mkt.code,
                currency=mkt.currency,
                quantity=qty,
                avg_cost=round(avg_cost, 4),
                market_price=round(px, 4),
            )
            positions[sym] = pos
            mv_by_market[mkt.code] += pos.market_value

        equity = {m: round(cash[m] + mv_by_market[m], 2) for m in ("US", "HK")}
        peak = {
            m: round(max(float(state.get("peak_equity", {}).get(m, equity[m])), equity[m]), 2)
            for m in ("US", "HK")
        }
        drawdown = {
            m: round((equity[m] / peak[m] - 1.0), 4) if peak[m] > 0 else 0.0
            for m in ("US", "HK")
        }

        # 每次估值都记住最高权益，否则两次下单之间的上涨不会抬高峰值，回撤熔断就会失灵
        if persist_peaks and peak != state.get("peak_equity"):
            state["peak_equity"] = peak
            state["updated_at"] = _utc_now()
            self._save(state)

        return AccountSnapshot(
            broker=self.mode_label,
            cash=cash,
            equity=equity,
            peak_equity=peak,
            drawdown=drawdown,
            positions=positions,
            updated_at=state.get("updated_at"),
            pending_orders=list(state.get("pending_orders", [])),
        )

    def submit_order(self, intent: OrderIntent) -> OrderReceipt:
        """登记订单，等下一交易日开盘价出来后由 ``settle`` 结算。现金和持仓此时都不变。"""
        state = self._load()
        now = _utc_now()
        order_id = f"LOCAL-{uuid.uuid4().hex[:10].upper()}"
        state["pending_orders"].append({"order_id": order_id, "submitted_at": now, **intent.to_dict()})
        state["orders_count"] = int(state.get("orders_count", 0)) + 1
        state["updated_at"] = now
        self._save(state)
        return OrderReceipt(
            order_id=order_id,
            broker=self.mode_label,
            symbol=intent.symbol,
            market=intent.market,
            currency=intent.currency,
            side=intent.side,
            quantity=intent.quantity,
            price=intent.ref_price,  # 参考价（信号日收盘），实际按下一开盘价成交
            fee=0.0,
            status="PENDING_NEXT_OPEN",
            submitted_at=now,
            remark=f"prism-trader:{intent.hypothesis_id}:{intent.trade_date}",
        )

    def settle(self, next_open: NextOpenLookup, *, halt_mode: str = "normal") -> list[dict[str, Any]]:
        """按下一交易日开盘价结算待成交订单。先卖后买，买入时现金不够就按整手减量。"""
        state = self._load()
        pending = state.get("pending_orders", [])
        if not pending:
            return []
        results: list[dict[str, Any]] = []
        still_pending: list[dict[str, Any]] = []
        positions = state.setdefault("positions", {})

        for order in sorted(pending, key=lambda o: 0 if o["side"] == "SELL" else 1):
            found = next_open(order["symbol"], order["trade_date"])
            if found is None:
                still_pending.append(order)
                continue
            fill_date, px = found
            mkt = order["market"]
            fee_rate = float(self.config.fee_rate.get(mkt, 0.0))
            cash = float(state["cash"].get(mkt, self.config.starting_cash[mkt]))
            cur = positions.get(order["symbol"], {"quantity": 0, "avg_cost": 0.0})
            cur_qty, cur_cost = int(cur["quantity"]), float(cur["avg_cost"])
            lot = max(int(order.get("lot_size", 1)), 1)

            restricted = halt_mode != "normal" and not (halt_mode == "close_only" and order["side"] == "SELL")
            if restricted:
                qty = 0
            elif order["side"] == "SELL":
                qty = min(int(order["quantity"]), cur_qty)
            else:
                affordable = int(cash / (px * (1 + fee_rate)) // lot) * lot
                qty = min(int(order["quantity"]), affordable)

            result = {
                "order_id": order["order_id"], "symbol": order["symbol"], "market": mkt,
                "currency": order["currency"], "side": order["side"], "hypothesis_id": order["hypothesis_id"],
                "trade_date": order["trade_date"], "fill_date": fill_date.isoformat(),
                "requested_quantity": int(order["quantity"]), "ref_price": order["ref_price"],
            }
            if qty <= 0:
                results.append({**result, "status": "CANCELLED", "quantity": 0, "price": px, "fee": 0.0,
                                "note": "结算时熔断" if restricted else "持仓不足" if order["side"] == "SELL" else "开盘价下现金不够买一手"})
                continue

            notional = qty * px
            fee = round(notional * fee_rate, 2)
            if order["side"] == "BUY":
                new_qty = cur_qty + qty
                positions[order["symbol"]] = {
                    "quantity": new_qty, "avg_cost": round((cur_qty * cur_cost + notional + fee) / new_qty, 4),
                }
                state["cash"][mkt] = round(cash - notional - fee, 2)
            else:
                rem = cur_qty - qty
                if rem == 0:
                    positions.pop(order["symbol"], None)
                else:
                    positions[order["symbol"]] = {"quantity": rem, "avg_cost": cur_cost}
                state["cash"][mkt] = round(cash + notional - fee, 2)
            status = "FILLED" if qty == int(order["quantity"]) else "PARTIALLY_FILLED"
            results.append({**result, "status": status, "quantity": qty, "price": round(px, 4), "fee": fee})

        state["pending_orders"] = still_pending
        state["updated_at"] = _utc_now()
        self._save(state)
        return results


PAPER_CRED_KEYS = ("LONGBRIDGE_PAPER_APP_KEY", "LONGBRIDGE_PAPER_APP_SECRET", "LONGBRIDGE_PAPER_ACCESS_TOKEN")


def _resolve_longbridge_paper_creds(env_file: Path = Path(".env")) -> tuple[str, str, str]:
    """只读取长桥模拟盘专用凭证 ``LONGBRIDGE_PAPER_*``。

    故意不回退到 ``LONGBRIDGE_*``：那组凭证是实盘账户的，
    不能只靠长桥服务端的校验来防止误下实盘单。
    """
    dotenv = _load_dotenv_map(env_file)
    values = [os.environ.get(k) or dotenv.get(k) or "" for k in PAPER_CRED_KEYS]
    missing = [k for k, v in zip(PAPER_CRED_KEYS, values) if not v]
    if missing:
        raise RuntimeError(
            f"缺少长桥模拟盘专用凭证: {', '.join(missing)}。\n"
            "请在长桥开发者中心为模拟账户生成凭证，写入 .env 的 LONGBRIDGE_PAPER_* 变量。\n"
            "出于安全考虑，不会使用 LONGBRIDGE_APP_KEY 等实盘凭证代替。"
        )
    return values[0], values[1], values[2]


class LongbridgePaperBroker:
    """长桥模拟盘接口（硬编码 enable_papertrading=True，服务端拒绝任何实盘凭证）。"""

    mode_label = "longbridge-paper"

    def __init__(self, peak_state_path: Path, env_file: Path = Path(".env"), limit_buffer: float = 0.03) -> None:
        from longbridge.openapi import Config, TradeContext

        if not 0 < limit_buffer <= 0.10:
            raise ValueError(f"limit_buffer 应在 0~10% 之间，收到 {limit_buffer}")
        self.limit_buffer = limit_buffer

        app_key, app_secret, access_token = _resolve_longbridge_paper_creds(env_file)
        # 硬编码 enable_papertrading=True，确保 SDK 发出 x-papertrading: true 请求头
        self.config = Config.from_apikey(
            app_key=app_key,
            app_secret=app_secret,
            access_token=access_token,
            enable_papertrading=True,
        )
        self.ctx = TradeContext(self.config)
        self.peak_state_path = peak_state_path

    def _load_peaks(self) -> dict[str, float]:
        if not self.peak_state_path.exists():
            return {}
        return json.loads(self.peak_state_path.read_text(encoding="utf-8")).get("peak_equity", {})

    def _save_peaks(self, peaks: dict[str, float]) -> None:
        self.peak_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.peak_state_path.write_text(
            json.dumps({"peak_equity": peaks, "updated_at": _utc_now()}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def snapshot(self, latest_prices: dict[str, float], *, persist_peaks: bool = False) -> AccountSnapshot:
        balances = self.ctx.account_balance()
        cash = {"US": 0.0, "HK": 0.0}
        equity = {"US": 0.0, "HK": 0.0}
        cur_to_mkt = {"USD": "US", "HKD": "HK"}
        for b in balances:
            mkt = cur_to_mkt.get(str(b.currency).upper())
            if mkt:
                cash[mkt] = round(float(b.total_cash), 2)
                equity[mkt] = round(float(b.net_assets), 2)

        resp = self.ctx.stock_positions()
        positions: dict[str, Position] = {}
        for ch in getattr(resp, "channels", []):
            for p in getattr(ch, "positions", []):
                qty = int(Decimal(str(p.quantity)))
                if qty <= 0:
                    continue
                _, mkt = split_symbol(p.symbol)
                avg_cost = float(p.cost_price)
                px = float(latest_prices.get(p.symbol, avg_cost))
                positions[p.symbol] = Position(
                    symbol=p.symbol,
                    market=mkt.code,
                    currency=mkt.currency,
                    quantity=qty,
                    avg_cost=round(avg_cost, 4),
                    market_price=round(px, 4),
                )

        prev_peaks = self._load_peaks()
        peak = {m: round(max(float(prev_peaks.get(m, equity[m])), equity[m]), 2) for m in ("US", "HK")}
        drawdown = {m: round((equity[m] / peak[m] - 1.0), 4) if peak[m] > 0 else 0.0 for m in ("US", "HK")}
        if persist_peaks:
            self._save_peaks(peak)

        return AccountSnapshot(
            broker=self.mode_label,
            cash=cash,
            equity=equity,
            peak_equity=peak,
            drawdown=drawdown,
            positions=positions,
            updated_at=_utc_now(),
        )

    def limit_price(self, intent: OrderIntent) -> Decimal:
        """可成交限价：买入比参考价高 limit_buffer，卖出低 limit_buffer，并对齐价位表。

        订单在收盘后提交、下一交易日开盘才进入撮合，所以按开盘价附近成交；
        只有开盘跳空超过缓冲幅度时才不成交，这时限价起到保护作用。
        """
        mkt = MARKETS[intent.market]
        if intent.side == "BUY":
            raw = intent.ref_price * (1 + self.limit_buffer)
            px = round_to_tick(raw, mkt, up=False)
        else:
            raw = intent.ref_price * (1 - self.limit_buffer)
            px = round_to_tick(raw, mkt, up=True)
        return Decimal(str(px))

    def submit_order(self, intent: OrderIntent) -> OrderReceipt:
        import hashlib

        from longbridge.openapi import OrderSide as LbSide
        from longbridge.openapi import OrderType, TimeInForceType

        side = LbSide.Buy if intent.side == "BUY" else LbSide.Sell
        px = self.limit_price(intent)
        remark = f"prism-trader:{intent.hypothesis_id}:{intent.trade_date}"
        resp = self.ctx.submit_order(
            symbol=intent.symbol,
            order_type=OrderType.LO,
            side=side,
            submitted_quantity=Decimal(intent.quantity),
            time_in_force=TimeInForceType.Day,
            submitted_price=px,
            remark=remark,
            # 同一笔意图重复提交时，券商端也会去重
            client_request_id=hashlib.sha1(intent.idempotency_key.encode()).hexdigest()[:32],
        )
        return OrderReceipt(
            order_id=str(resp.order_id),
            broker=self.mode_label,
            symbol=intent.symbol,
            market=intent.market,
            currency=intent.currency,
            side=intent.side,
            quantity=intent.quantity,
            price=float(px),
            fee=0.0,
            status="SUBMITTED",
            submitted_at=_utc_now(),
            remark=f"{remark}:限价{px}（参考价 {intent.ref_price}，缓冲 {self.limit_buffer:.0%}）",
        )

    def settle(self, next_open: NextOpenLookup) -> list[dict[str, Any]]:
        """长桥模拟盘由券商撮合，这里不做本地结算。"""
        return []

    @staticmethod
    def diagnose_error(exc: Exception) -> str:
        text = str(exc)
        if "202201" in text or "获取用户信息失败" in text:
            return (
                f"{text}\n"
                "提示：错误码 202201 通常表示当前凭证不是长桥香港/新加坡模拟账户凭证，或尚未在长桥 App 开通模拟盘权限。\n"
                "请先在长桥开发者中心为模拟账户生成专用 Token 并写入 .env 的 LONGBRIDGE_PAPER_* 变量，"
                "或先使用 --broker local 跑通本地模拟盘与风控闭环。"
            )
        return text
