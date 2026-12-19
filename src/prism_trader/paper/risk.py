"""硬风控闸门、全局熔断开关与只追加审计日志。

设计原则（与整套研究纪律保持一致）：
1. 全局熔断开关落盘在 ``data/paper/kill_switch.json``，支持 ``halt``（全面停机）
   与 ``close_only``（只允许卖出平仓、禁止新开仓）两种模式。
2. 所有风控规则在任何下单前强制逐条校验；未通过样本外检验的假设默认禁止下单。
3. 每次评估、通过、拒绝、成交与熔断操作都只追加写入 ``data/paper/audit.jsonl``，
   绝不删除失败记录。
"""

from __future__ import annotations

import json
import math
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from prism_trader.research.hypothesis import Ledger

DEFAULT_RISK_FILE = Path("config/risk.toml")
DEFAULT_PAPER_DIR = Path("data/paper")

HaltMode = Literal["halt", "close_only"]
OrderSide = Literal["BUY", "SELL"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class BudgetPolicy:
    enabled: bool = False
    risk_fraction: float = 0.005
    atr_multiple: float = 2.0
    correlation: float = 0.8
    cluster_weight: float = 0.30

    def __post_init__(self):
        values = (self.risk_fraction, self.atr_multiple, self.correlation, self.cluster_weight)
        if (type(self.enabled) is not bool or
                any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0 for x in values)
                or max(self.risk_fraction, self.correlation, self.cluster_weight) > 1):
            raise ValueError("买入风险预算参数无效")


@dataclass(frozen=True)
class RiskConfig:
    require_passed_hypothesis: bool = True
    max_data_age_days: int = 4
    max_position_weight: float = 1.0
    max_daily_orders: int = 10
    max_drawdown_halt: float = -0.15
    auto_halt_mode: HaltMode = "close_only"
    max_order_notional: dict[str, float] = field(default_factory=lambda: {"US": 60_000.0, "HK": 800_000.0})
    max_daily_notional: dict[str, float] = field(default_factory=lambda: {"US": 120_000.0, "HK": 1_600_000.0})
    starting_cash: dict[str, float] = field(default_factory=lambda: {"US": 100_000.0, "HK": 800_000.0})
    fee_rate: dict[str, float] = field(default_factory=lambda: {"US": 0.0005, "HK": 0.0013})
    # 长桥模拟盘限价单相对参考价的缓冲（买入加价、卖出减价）
    longbridge_limit_buffer: float = 0.03
    # 长桥模拟盘单市场参与跟单的资金预算上限（0 表示按实际账户净资产计算）
    longbridge_capital_cap: dict[str, float] = field(default_factory=lambda: {"US": 0.0, "HK": 0.0})
    budget: BudgetPolicy = field(default_factory=BudgetPolicy)


def load_risk_config(path: Path = DEFAULT_RISK_FILE) -> RiskConfig:
    if not path.exists():
        return RiskConfig()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    g = raw.get("guard", {})
    local = raw.get("local_broker", {})
    auto_mode = g.get("auto_halt_mode", "close_only")
    if auto_mode not in ("halt", "close_only"):
        raise ValueError(f"auto_halt_mode 只能是 'halt' 或 'close_only'，收到 {auto_mode!r}")
    lb = raw.get("longbridge_broker", {})
    return RiskConfig(
        budget=BudgetPolicy(**raw.get("budget", {})),
        require_passed_hypothesis=bool(g.get("require_passed_hypothesis", True)),
        max_data_age_days=int(g.get("max_data_age_days", 4)),
        max_position_weight=float(g.get("max_position_weight", 1.0)),
        max_daily_orders=int(g.get("max_daily_orders", 10)),
        max_drawdown_halt=float(g.get("max_drawdown_halt", -0.15)),
        auto_halt_mode=auto_mode,
        max_order_notional={k.upper(): float(v) for k, v in raw.get("max_order_notional", {"US": 60_000, "HK": 800_000}).items()},
        max_daily_notional={k.upper(): float(v) for k, v in raw.get("max_daily_notional", {"US": 120_000, "HK": 1_600_000}).items()},
        starting_cash={
            "US": float(local.get("starting_cash_us", 100_000)),
            "HK": float(local.get("starting_cash_hk", 800_000)),
        },
        fee_rate={
            "US": float(local.get("fee_rate_us", 0.0005)),
            "HK": float(local.get("fee_rate_hk", 0.0013)),
        },
        longbridge_limit_buffer=float(lb.get("limit_buffer", 0.03)),
        longbridge_capital_cap={
            "US": max(0.0, float(lb.get("capital_cap_us", 0.0))),
            "HK": max(0.0, float(lb.get("capital_cap_hk", 0.0))),
        },
    )


class AuditLog:
    """只追加的模拟盘与风控审计日志（JSONL）。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: str, **payload: Any) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": _utc_now(), "event": event, **payload}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

    def entries(self, limit: int | None = None) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = [line for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if limit is not None:
            lines = lines[-limit:]
        out: list[dict[str, Any]] = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out


class KillSwitch:
    """全局熔断开关（持久化 JSON 文件）。"""

    def __init__(self, path: Path, audit: AuditLog | None = None) -> None:
        self.path = path
        self.audit = audit

    def status(self) -> dict[str, Any]:
        if not self.path.exists():
            return {
                "active": False,
                "mode": "normal",
                "reason": "",
                "tripped_at": None,
                "tripped_by": None,
                "updated_at": None,
            }
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {
            "active": bool(data.get("active", False)),
            "mode": data.get("mode", "halt" if data.get("active") else "normal"),
            "reason": data.get("reason", ""),
            "tripped_at": data.get("tripped_at"),
            "tripped_by": data.get("tripped_by"),
            "updated_at": data.get("updated_at"),
        }

    def trip(self, reason: str, *, mode: HaltMode = "halt", actor: str = "manual") -> dict[str, Any]:
        if mode not in ("halt", "close_only"):
            raise ValueError(f"熔断模式只能是 'halt' 或 'close_only'，收到 {mode!r}")
        if not reason.strip():
            raise ValueError("触发全局熔断必须写明原因")
        now = _utc_now()
        state = {
            "active": True,
            "mode": mode,
            "reason": reason.strip(),
            "tripped_at": now,
            "tripped_by": actor,
            "updated_at": now,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if self.audit is not None:
            self.audit.append("kill_switch_trip", mode=mode, reason=state["reason"], actor=actor)
        return state

    def resume(self, *, actor: str = "manual", note: str = "") -> dict[str, Any]:
        prev = self.status()
        now = _utc_now()
        state = {
            "active": False,
            "mode": "normal",
            "reason": "",
            "tripped_at": None,
            "tripped_by": None,
            "updated_at": now,
            "last_resumed_at": now,
            "last_resumed_note": note,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if self.audit is not None:
            self.audit.append("kill_switch_resume", actor=actor, prev_mode=prev["mode"], note=note)
        return state


@dataclass(frozen=True)
class OrderIntent:
    hypothesis_id: str
    symbol: str
    market: str
    currency: str
    side: OrderSide
    quantity: int
    ref_price: float
    lot_size: int
    trade_date: str
    reason: str
    current_quantity: int = 0
    target_quantity: int = 0

    @property
    def notional(self) -> float:
        return round(self.quantity * self.ref_price, 2)

    @property
    def idempotency_key(self) -> str:
        return f"{self.trade_date}:{self.hypothesis_id}:{self.symbol}:{self.side}"

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "notional": self.notional, "idempotency_key": self.idempotency_key}


@dataclass
class RiskDecision:
    approved: bool
    checks: list[dict[str, Any]]
    failed_reasons: list[str]


def _hypothesis_passed_pool(ledger: Ledger, hypothesis_id: str) -> tuple[bool, str | None, str]:
    """返回 (是否通过样本外检验, 登记的股票池名, 说明)。"""
    entries = [e for e in ledger.entries() if e.get("id") == hypothesis_id]
    regs = [e for e in entries if e.get("event") == "register"]
    if not regs:
        return False, None, f"假设 {hypothesis_id} 未在台账中登记"
    pool_name = regs[-1].get("pool")
    tests = [e for e in entries if e.get("event") == "test"]
    if not tests:
        return False, pool_name, f"假设 {hypothesis_id} 尚未完成样本外检验"
    if not tests[-1].get("passed"):
        return False, pool_name, f"假设 {hypothesis_id} 最近一次样本外检验未通过"
    return True, pool_name, f"假设 {hypothesis_id} 已通过样本外检验"


class RiskGuard:
    """下单前硬风控校验器。"""

    def __init__(
        self,
        config: RiskConfig,
        kill_switch: KillSwitch,
        audit: AuditLog,
        ledger: Ledger,
    ) -> None:
        self.config = config
        self.kill_switch = kill_switch
        self.audit = audit
        self.ledger = ledger

    def check_drawdown_halt(self, market_drawdowns: dict[str, float]) -> dict[str, Any] | None:
        """若任一市场回撤触及阈值，自动触发全局熔断开关并返回熔断状态。"""
        for market, dd in market_drawdowns.items():
            if dd <= self.config.max_drawdown_halt:
                reason = f"{market} 账户回撤 {dd:.1%} 触及自动熔断线 {self.config.max_drawdown_halt:.1%}"
                current = self.kill_switch.status()
                if not current["active"]:
                    return self.kill_switch.trip(reason, mode=self.config.auto_halt_mode, actor="drawdown_guard")
                return current
        return None

    def check(
        self,
        intent: OrderIntent,
        *,
        pool_symbols: list[str],
        data_age_days: int,
        market_equity: float,
        market_cash: float,
        pending_daily_orders: int = 0,
        pending_daily_notional: float = 0.0,
        broker: str = "local",
    ) -> RiskDecision:
        checks: list[dict[str, Any]] = []

        def record(name: str, passed: bool, detail: str) -> None:
            checks.append({"name": name, "passed": passed, "detail": detail})

        # 1. 全局熔断开关
        ks = self.kill_switch.status()
        if ks["active"]:
            if ks["mode"] == "close_only" and intent.side == "SELL":
                record("kill_switch", True, f"熔断处于 close_only 模式，允许卖出平仓（原因：{ks['reason']}）")
            else:
                record("kill_switch", False, f"全局熔断已激活（{ks['mode']}）：{ks['reason']}")
        else:
            record("kill_switch", True, "全局熔断未触发")

        # 2. 假设必须通过样本外检验
        if self.config.require_passed_hypothesis:
            passed_hypo, _, detail = _hypothesis_passed_pool(self.ledger, intent.hypothesis_id)
            record("hypothesis_passed", passed_hypo, detail)

        # 3. 标的必须属于假设登记的股票池
        in_pool = intent.symbol in pool_symbols
        record(
            "symbol_in_pool",
            in_pool,
            f"{intent.symbol} 在股票池内" if in_pool else f"{intent.symbol} 不在当前假设的允许股票池内",
        )

        # 4. 行情数据新鲜度
        fresh = data_age_days <= self.config.max_data_age_days
        record(
            "data_freshness",
            fresh,
            f"行情滞后 {data_age_days} 天（上限 {self.config.max_data_age_days} 天）",
        )

        # 5. 数量与港股整手校验
        lot_ok = intent.quantity > 0 and intent.lot_size > 0 and (intent.quantity % intent.lot_size == 0)
        record(
            "lot_size",
            lot_ok,
            f"数量 {intent.quantity} 符合每手 {intent.lot_size} 股"
            if lot_ok
            else f"数量 {intent.quantity} 非法或不是每手 {intent.lot_size} 股的整数倍",
        )

        # 6. 单笔金额上限
        max_notional = self.config.max_order_notional.get(intent.market, float("inf"))
        notional_ok = intent.notional <= max_notional + 1e-6
        record(
            "max_order_notional",
            notional_ok,
            f"单笔金额 {intent.notional:,.2f} {intent.currency}（上限 {max_notional:,.0f}）",
        )

        # 7. 买入资金与单标的权重上限
        if intent.side == "BUY":
            cash_ok = intent.notional <= market_cash + 1e-6
            record(
                "available_cash",
                cash_ok,
                f"需要 {intent.notional:,.2f}，可用现金 {market_cash:,.2f} {intent.currency}",
            )
            proj_value = (intent.current_quantity + intent.quantity) * intent.ref_price
            weight = proj_value / market_equity if market_equity > 0 else 1.0
            weight_ok = weight <= self.config.max_position_weight + 1e-6
            record(
                "max_position_weight",
                weight_ok,
                f"买入后单标的占比 {weight:.1%}（上限 {self.config.max_position_weight:.0%}）",
            )
        else:
            sell_ok = intent.quantity <= intent.current_quantity
            record(
                "position_coverage",
                sell_ok,
                f"卖出 {intent.quantity} 股，当前持仓 {intent.current_quantity} 股",
            )

        # 8. 单日订单笔数、单日金额与同日幂等去重（按 broker 通道隔离，支持本地与长桥模拟盘并行对照）
        today_submitted = [
            e
            for e in self.audit.entries()
            if e.get("event") == "order_submitted"
            and e.get("trade_date") == intent.trade_date
            and (e.get("broker") or "local") == broker
        ]
        daily_orders = len(today_submitted) + pending_daily_orders + 1
        orders_ok = daily_orders <= self.config.max_daily_orders
        record(
            "max_daily_orders",
            orders_ok,
            f"当日累计第 {daily_orders} 笔（上限 {self.config.max_daily_orders} 笔）",
        )

        same_mkt_notional = sum(
            float(e.get("notional", 0.0)) for e in today_submitted if e.get("market") == intent.market
        )
        daily_notional = same_mkt_notional + pending_daily_notional + intent.notional
        daily_cap = self.config.max_daily_notional.get(intent.market, float("inf"))
        daily_notional_ok = daily_notional <= daily_cap + 1e-6
        record(
            "max_daily_notional",
            daily_notional_ok,
            f"{intent.market} 当日累计金额 {daily_notional:,.2f}（上限 {daily_cap:,.0f} {intent.currency}）",
        )

        dup = any(e.get("idempotency_key") == intent.idempotency_key for e in today_submitted)
        record(
            "idempotency",
            not dup,
            "同交易日无重复订单" if not dup else f"同交易日已提交过相同订单（{intent.idempotency_key}）",
        )

        failed = [f"{c['name']}: {c['detail']}" for c in checks if not c["passed"]]
        return RiskDecision(approved=len(failed) == 0, checks=checks, failed_reasons=failed)
