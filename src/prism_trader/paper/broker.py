"""模拟盘券商接口：支持本地模拟盘（LocalPaperBroker）与长桥模拟盘（LongbridgePaperBroker）。

安全红线：``LongbridgePaperBroker`` 在代码中硬编码 ``enable_papertrading=True``，
长桥服务端会校验凭证是否属于模拟账户；若误填实盘凭证，服务端会直接拒绝，防止误下实盘。
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from prism_trader.markets import MARKETS, split_symbol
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


class PaperBroker(Protocol):
    mode_label: str

    def snapshot(self, latest_prices: dict[str, float]) -> AccountSnapshot: ...

    def submit_order(self, intent: OrderIntent) -> OrderReceipt: ...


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
                "orders_count": 0,
                "updated_at": None,
            }
        return json.loads(self.state_path.read_text(encoding="utf-8"))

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

        if persist_peaks:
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
        )

    def submit_order(self, intent: OrderIntent) -> OrderReceipt:
        state = self._load()
        mkt = intent.market
        fee_rate = float(self.config.fee_rate.get(mkt, 0.0))
        notional = intent.quantity * intent.ref_price
        fee = round(notional * fee_rate, 2)
        cash = float(state["cash"].get(mkt, self.config.starting_cash[mkt]))
        positions = state.setdefault("positions", {})
        cur = positions.get(intent.symbol, {"quantity": 0, "avg_cost": 0.0})
        cur_qty = int(cur["quantity"])
        cur_cost = float(cur["avg_cost"])

        if intent.side == "BUY":
            total_cost = notional + fee
            if total_cost > cash + 1e-6:
                raise RuntimeError(f"可用现金不足：需要 {total_cost:,.2f}，当前仅 {cash:,.2f} {intent.currency}")
            new_qty = cur_qty + intent.quantity
            new_cost = ((cur_qty * cur_cost) + total_cost) / new_qty
            positions[intent.symbol] = {"quantity": new_qty, "avg_cost": round(new_cost, 4)}
            state["cash"][mkt] = round(cash - total_cost, 2)
        else:
            if intent.quantity > cur_qty:
                raise RuntimeError(f"持仓不足：尝试卖出 {intent.quantity}，当前仅持有 {cur_qty}")
            proceeds = notional - fee
            rem = cur_qty - intent.quantity
            if rem == 0:
                positions.pop(intent.symbol, None)
            else:
                positions[intent.symbol] = {"quantity": rem, "avg_cost": cur_cost}
            state["cash"][mkt] = round(cash + proceeds, 2)

        now = _utc_now()
        state["orders_count"] = int(state.get("orders_count", 0)) + 1
        state["updated_at"] = now
        self._save(state)

        # 刷新峰值权益
        self.snapshot({intent.symbol: intent.ref_price}, persist_peaks=True)

        return OrderReceipt(
            order_id=f"LOCAL-{uuid.uuid4().hex[:10].upper()}",
            broker=self.mode_label,
            symbol=intent.symbol,
            market=mkt,
            currency=intent.currency,
            side=intent.side,
            quantity=intent.quantity,
            price=intent.ref_price,
            fee=fee,
            status="FILLED",
            submitted_at=now,
            remark=f"prism-trader:{intent.hypothesis_id}:{intent.trade_date}",
        )


def _resolve_longbridge_paper_creds(env_file: Path = Path(".env")) -> tuple[str, str, str]:
    """读取长桥模拟盘凭证：优先 LONGBRIDGE_PAPER_*，否则回退到 LONGBRIDGE_*。"""
    dotenv = _load_dotenv_map(env_file)

    def pick(paper_key: str, base_key: str) -> str:
        return (
            os.environ.get(paper_key)
            or dotenv.get(paper_key)
            or os.environ.get(base_key)
            or dotenv.get(base_key)
            or ""
        )

    app_key = pick("LONGBRIDGE_PAPER_APP_KEY", "LONGBRIDGE_APP_KEY")
    app_secret = pick("LONGBRIDGE_PAPER_APP_SECRET", "LONGBRIDGE_APP_SECRET")
    access_token = pick("LONGBRIDGE_PAPER_ACCESS_TOKEN", "LONGBRIDGE_ACCESS_TOKEN")
    if not (app_key and app_secret and access_token):
        raise RuntimeError(
            "缺少长桥 API 凭证。请在 .env 配置 LONGBRIDGE_PAPER_APP_KEY / "
            "LONGBRIDGE_PAPER_APP_SECRET / LONGBRIDGE_PAPER_ACCESS_TOKEN（或基础 LONGBRIDGE_* 变量）。"
        )
    return app_key, app_secret, access_token


class LongbridgePaperBroker:
    """长桥模拟盘接口（硬编码 enable_papertrading=True，服务端拒绝任何实盘凭证）。"""

    mode_label = "longbridge-paper"

    def __init__(self, peak_state_path: Path, env_file: Path = Path(".env")) -> None:
        from longbridge.openapi import Config, TradeContext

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

    def submit_order(self, intent: OrderIntent) -> OrderReceipt:
        from longbridge.openapi import OrderSide as LbSide
        from longbridge.openapi import OrderType, TimeInForceType

        side = LbSide.Buy if intent.side == "BUY" else LbSide.Sell
        mkt = MARKETS[intent.market]
        px = Decimal(f"{intent.ref_price:.{mkt.price_precision}f}")
        remark = f"prism-trader:{intent.hypothesis_id}:{intent.trade_date}"
        resp = self.ctx.submit_order(
            symbol=intent.symbol,
            order_type=OrderType.LO,
            side=side,
            submitted_quantity=Decimal(intent.quantity),
            time_in_force=TimeInForceType.Day,
            submitted_price=px,
            remark=remark,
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
            remark=remark,
        )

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
