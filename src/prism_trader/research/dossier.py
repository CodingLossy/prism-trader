"""Read-only Markdown research dossier combining radar regimes, portfolio stress, and ledger status."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from prism_trader.data.daily import DailySource
from prism_trader.pools import load_pool
from prism_trader.research import portfolio as portfolio_mod
from prism_trader.research import radar as radar_mod
from prism_trader.research.hypothesis import Ledger


def build_dossier(
    db: Path,
    pools_file: Path,
    ledger_path: Path,
    *,
    radar_pool: str = "broad",
    portfolio_pool: str = "global_multi_asset",
    markets: tuple[str, ...] = ("US", "HK"),
    end: date | None = None,
    daily: DailySource = DailySource(),
) -> dict[str, Any]:
    """Assemble a strictly read-only research snapshot without personal diary text or credentials."""
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # 1. Market radar + regime model
    radar_report: dict[str, Any]
    try:
        r_symbols = load_pool(radar_pool, pools_file).symbols
        radar_report = radar_mod.run(db, r_symbols, list(markets), end=end, validate=True, daily=daily)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        radar_report = {"status": "unavailable", "error": str(exc)}

    # 2. Portfolio risk + historical stress
    portfolio_risk: dict[str, Any]
    portfolio_stress: dict[str, Any]
    try:
        p_symbols = load_pool(portfolio_pool, pools_file).symbols
        weights = {s: 1.0 / len(p_symbols) for s in p_symbols}
        portfolio_risk = portfolio_mod.run(db, weights, end=end, daily=daily)
        portfolio_stress = portfolio_mod.run_stress(db, weights, end=end, daily=daily)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        portfolio_risk = {"status": "unavailable", "error": str(exc)}
        portfolio_stress = {"status": "unavailable", "error": str(exc)}

    # 3. Hypothesis ledger summary
    passed_hypotheses: list[dict[str, Any]] = []
    total_hypotheses = 0
    if ledger_path.exists():
        ledger = Ledger(ledger_path)
        summary = ledger.summary()
        total_hypotheses = len(summary)
        for hid, info in sorted(summary.items()):
            if info.get("status") == "通过":
                passed_hypotheses.append(dict(
                    id=hid,
                    strategy=info.get("strategy"),
                    pool=info.get("pool"),
                    tested_at=info.get("tested_at"),
                ))

    return dict(
        schema="prism.dossier.v1",
        generated_at=generated_at,
        end=end.isoformat() if end else None,
        radar=radar_report,
        portfolio_risk=portfolio_risk,
        portfolio_stress=portfolio_stress,
        ledger=dict(total=total_hypotheses, passed=passed_hypotheses),
        disclaimer="仅供研究与复盘记录，不构成投资建议，不涉及实盘交易。",
    )


def render_markdown(dossier: dict[str, Any]) -> str:
    """Render a dossier dictionary into clean, self-contained Markdown."""
    lines = [
        "# Prism Trader 研究简报",
        "",
        f"- 生成时间 (UTC): {dossier.get('generated_at', '-')}",
        f"- 截止日期: {dossier.get('end') or '最新收盘'}",
        f"- 免责声明: {dossier.get('disclaimer', '')}",
        "",
        "## 1. 市场环境雷达与状态模型",
        "",
    ]
    radar = dossier.get("radar", {})
    markets = radar.get("markets") if isinstance(radar, dict) else None
    if markets:
        lines.append("| 市场 | 状态 | 趋势 | 20日收益 | 60日回撤 | 波动分位 | 状态模型 |")
        lines.append("| --- | --- | --- | ---: | ---: | ---: | --- |")
        for mkt, info in markets.items():
            if info.get("status") == "unavailable":
                lines.append(f"| {mkt} | unavailable | - | - | - | - | {info.get('reason', '-')} |")
                continue
            r20 = f"{info['return20']:+.2%}" if info.get("return20") is not None else "-"
            dd60 = f"{info['drawdown60']:+.2%}" if info.get("drawdown60") is not None else "-"
            vp = f"{info['volatility_percentile']:.0%}" if info.get("volatility_percentile") is not None else "-"
            rm = (info.get("regime_model") or {}).get("label", "-")
            lines.append(f"| {mkt} | {info.get('status')} | {info.get('trend') or '-'} | {r20} | {dd60} | {vp} | {rm} |")
    else:
        lines.append(f"市场雷达暂不可用: {radar.get('error', '无数据')}")

    lines.extend(["", "## 2. 组合风险与历史压力测试", ""])
    pr = dossier.get("portfolio_risk", {})
    if pr.get("status") == "ok":
        vol = pr["shrinkage"]["annual_volatility"]
        tail = pr["daily_loss"]
        lines.append(
            f"- 收缩估计年化波动率: {vol:.2%} | 95% 日 VaR: {tail['var95']:.2%} | "
            f"95% 日 CVaR: {tail['cvar95']:.2%} | 最差单日: {tail['worst']:.2%}"
        )
    else:
        lines.append(f"- 组合风险暂不可用: {pr.get('error') or pr.get('reason', '数据不足')}")

    ps = dossier.get("portfolio_stress", {})
    if ps.get("status") == "ok":
        lines.append("")
        lines.append("| 滚动窗口 | 区间 | 累计收益 | 最大回撤 | 回本交易日数 |")
        lines.append("| --- | --- | ---: | ---: | ---: |")
        for w, item in ps.get("rolling_worst", {}).items():
            if item.get("status") != "ok":
                lines.append(f"| {w} 日 | - | - | - | unavailable |")
            else:
                rec = str(item["recovery_sessions"]) if item["recovery_sessions"] is not None else "未回本"
                lines.append(
                    f"| {w} 日 | {item['start']} ~ {item['end']} | "
                    f"{item['cumulative_return']:+.2%} | {item['max_drawdown']:+.2%} | {rec} |"
                )

    lines.extend(["", "## 3. 样本外检验通过的假设台账", ""])
    led = dossier.get("ledger", {})
    passed = led.get("passed", [])
    lines.append(f"- 已登记假设总数: {led.get('total', 0)}，通过样本外检验: {len(passed)}")
    for item in passed:
        lines.append(f"  - `{item['id']}` (策略: {item.get('strategy')}, 股票池: {item.get('pool')})")
    lines.append("")
    return "\n".join(lines)
