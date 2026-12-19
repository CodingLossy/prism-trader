"""第三阶段：模拟盘执行、硬风控闸门与全局熔断开关。"""

from prism_trader.paper.broker import (
    AccountSnapshot,
    LocalPaperBroker,
    LongbridgePaperBroker,
    OrderReceipt,
    PaperBroker,
    Position,
)
from prism_trader.paper.risk import (
    DEFAULT_PAPER_DIR,
    DEFAULT_RISK_FILE,
    AuditLog,
    KillSwitch,
    OrderIntent,
    RiskConfig,
    RiskDecision,
    RiskGuard,
    load_risk_config,
)


def __getattr__(name):
    # Daily node settlement does not use the desktop Nautilus execution engine.
    if name in {"ExecutionPlan", "execute_plan", "load_paper_status", "plan_orders"}:
        from prism_trader.paper import engine

        return getattr(engine, name)
    raise AttributeError(name)


__all__ = [
    "AccountSnapshot",
    "AuditLog",
    "DEFAULT_PAPER_DIR",
    "DEFAULT_RISK_FILE",
    "ExecutionPlan",
    "KillSwitch",
    "LocalPaperBroker",
    "LongbridgePaperBroker",
    "OrderIntent",
    "OrderReceipt",
    "PaperBroker",
    "Position",
    "RiskConfig",
    "RiskDecision",
    "RiskGuard",
    "execute_plan",
    "load_paper_status",
    "load_risk_config",
    "plan_orders",
]
