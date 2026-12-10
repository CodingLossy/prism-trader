"""长桥（主数据）与腾讯（核对数据）逐日交叉核对。

两项检查：

1. **不复权价格**：同一交易日的开高低收应该一致（交易所的原始成交价，与数据商无关）。
   差距超过一个最小价位且超过 0.05% 记为不一致。同时列出一边有、另一边没有的交易日。
2. **等比前复权的日收益率**（需要全部历史）：两边各自用不复权 + 前复权算出等比前复权，
   比较每日收益率。差距超过 0.3% 通常是某一边漏了或算错了一次分红/拆股。
   长桥前复权（港股减法）和腾讯前复权口径可能不同，所以不直接比前复权价格，
   而是比都能还原出来的总收益率。

成交量各家统计口径不同（是否含盘前盘后、碎股），只做提示，不算不一致。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from prism_trader.markets import split_symbol, tick_size

PRICE_REL_TOL = 0.0005
RETURN_TOL = 0.003
VOLUME_REL_TOL = 0.05
MAX_SAMPLES = 5


@dataclass
class SymbolCheck:
    symbol: str
    status: str  # 一致 / 有差异 / 腾讯无数据 / 长桥无数据 / 腾讯拉取失败
    window: list[str | None] = field(default_factory=lambda: [None, None])
    days_compared: int = 0
    price_mismatch_days: int = 0
    only_primary: list[str] = field(default_factory=list)
    only_reference: list[dict[str, Any]] = field(default_factory=list)
    price_samples: list[dict[str, Any]] = field(default_factory=list)
    volume_note: str | None = None
    error: str | None = None
    returns_compared: int = 0
    return_mismatch_days: int = 0
    return_samples: list[dict[str, Any]] = field(default_factory=list)
    total_return: dict[str, float] | None = None

    @property
    def problems(self) -> int:
        return (self.price_mismatch_days + self.return_mismatch_days
                + len(self.only_primary) + len(self.only_reference))


def _by_date(df: pd.DataFrame | None, symbol: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    tz = split_symbol(symbol)[1].tz
    out = df.copy()
    out.index = [ts.tz_convert(tz).date() for ts in out.index]
    return out


def compare_symbol(
    symbol: str,
    primary: pd.DataFrame | None,
    reference: pd.DataFrame | None,
    *,
    primary_ratio: pd.DataFrame | None = None,
    reference_ratio: pd.DataFrame | None = None,
    primary_issues: dict[date, str] | None = None,
) -> SymbolCheck:
    """比较一只股票。输入是 ``BarStore.load`` 返回的 DataFrame（index 为收盘时刻 UTC）。"""
    market = split_symbol(symbol)[1]
    p, r = _by_date(primary, symbol), _by_date(reference, symbol)
    if r.empty:
        return SymbolCheck(symbol, "腾讯无数据")
    if p.empty:
        return SymbolCheck(symbol, "长桥无数据")

    lo, hi = max(min(p.index), min(r.index)), min(max(p.index), max(r.index))
    p, r = p[(p.index >= lo) & (p.index <= hi)], r[(r.index >= lo) & (r.index <= hi)]
    res = SymbolCheck(symbol, "一致", window=[lo.isoformat(), hi.isoformat()])
    issues = primary_issues or {}

    res.only_primary = [d.isoformat() for d in sorted(set(p.index) - set(r.index))]
    for d in sorted(set(r.index) - set(p.index)):
        row = r.loc[d]
        note = issues.get(d) or ("腾讯成交量为 0，可能是停牌日" if row.get("volume") == 0 else "")
        res.only_reference.append({"date": d.isoformat(), "close": float(row["close"]), "note": note})

    common = sorted(set(p.index) & set(r.index))
    res.days_compared = len(common)
    if common:
        pc, rc = p.loc[common], r.loc[common]
        bad = pd.Series(False, index=common)
        worst = pd.Series(0.0, index=common)
        for col in ("open", "high", "low", "close"):
            a, b = pc[col].astype(float), rc[col].astype(float)
            tol = pd.Series([max(tick_size(x, market), PRICE_REL_TOL * x) for x in b], index=common)
            diff = (a - b).abs()
            bad |= diff > tol + 1e-9
            worst = pd.concat([worst, diff / b], axis=1).max(axis=1)
        res.price_mismatch_days = int(bad.sum())
        for d in worst[bad].sort_values(ascending=False).index[:MAX_SAMPLES]:
            res.price_samples.append({
                "date": d.isoformat(),
                "longbridge": [float(pc.at[d, c]) for c in ("open", "high", "low", "close")],
                "tencent": [float(rc.at[d, c]) for c in ("open", "high", "low", "close")],
                "max_diff_pct": round(float(worst[d]) * 100, 3),
            })

        va, vb = pd.to_numeric(pc["volume"], errors="coerce"), pd.to_numeric(rc["volume"], errors="coerce")
        both = (va > 0) & (vb > 0)
        if both.sum() >= 5:
            ratio = (va[both] / vb[both]).median()
            if abs(ratio - 1) > 0.02:
                res.volume_note = f"成交量口径不同（长桥/腾讯 中位比例 {ratio:.3g}），不参与比对"
            else:
                n = int(((va[both] - vb[both]).abs() / vb[both] > VOLUME_REL_TOL).sum())
                if n:
                    res.volume_note = f"{n} 天成交量相差超过 {VOLUME_REL_TOL:.0%}（只做提示）"

    if primary_ratio is not None and reference_ratio is not None:
        _compare_returns(res, _by_date(primary_ratio, symbol), _by_date(reference_ratio, symbol), lo, hi)

    if res.problems:
        res.status = "有差异"
    return res


def _compare_returns(res: SymbolCheck, p: pd.DataFrame, r: pd.DataFrame, lo: date, hi: date) -> None:
    if p.empty or r.empty:
        return
    common = sorted(set(p.index) & set(r.index))
    common = [d for d in common if lo <= d <= hi]
    if len(common) < 2:
        return
    pc, rc = p.loc[common, "close"].astype(float), r.loc[common, "close"].astype(float)
    rp, rr = pc.pct_change().iloc[1:], rc.pct_change().iloc[1:]
    diff = (rp - rr).abs()
    bad = diff > RETURN_TOL
    res.returns_compared = len(diff)
    res.return_mismatch_days = int(bad.sum())
    for d in diff[bad].sort_values(ascending=False).index[:MAX_SAMPLES]:
        res.return_samples.append({
            "date": d.isoformat(),
            "longbridge_pct": round(float(rp[d]) * 100, 3),
            "tencent_pct": round(float(rr[d]) * 100, 3),
        })
    res.total_return = {
        "longbridge": round(float(pc.iloc[-1] / pc.iloc[0]), 4),
        "tencent": round(float(rc.iloc[-1] / rc.iloc[0]), 4),
    }


@dataclass
class XcheckReport:
    run_at: str
    start: str
    end: str
    with_returns: bool
    symbols: list[SymbolCheck] = field(default_factory=list)
    fetch_errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["summary"] = self.summary()
        return d

    def summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in self.symbols:
            out[s.status] = out.get(s.status, 0) + 1
        return out

    def text(self) -> str:
        lines = [f"交叉核对 长桥 vs 腾讯（{self.start} ~ {self.end}）",
                 "  ".join(f"{k} {v} 只" for k, v in self.summary().items()) or "没有股票", ""]
        for s in self.symbols:
            head = f"{s.symbol:<9} {s.status}"
            if s.days_compared:
                head += f"  比对 {s.days_compared} 天，价格不一致 {s.price_mismatch_days} 天"
                if s.returns_compared:
                    head += f"，收益率不一致 {s.return_mismatch_days} 天"
            lines.append(head)
            if s.error:
                lines.append(f"    {s.error}")
            if s.only_primary:
                lines.append(f"    只有长桥有 {len(s.only_primary)} 天：{', '.join(s.only_primary[:MAX_SAMPLES])}")
            if s.only_reference:
                eg = "；".join(f"{x['date']}{('（' + x['note'] + '）') if x['note'] else ''}"
                              for x in s.only_reference[:MAX_SAMPLES])
                lines.append(f"    只有腾讯有 {len(s.only_reference)} 天：{eg}")
            for x in s.price_samples:
                lines.append(f"    {x['date']} 开高低收 长桥 {x['longbridge']} / 腾讯 {x['tencent']}（最大差 {x['max_diff_pct']}%）")
            for x in s.return_samples:
                lines.append(f"    {x['date']} 等比复权日收益 长桥 {x['longbridge_pct']}% / 腾讯 {x['tencent_pct']}%")
            if s.total_return and s.return_mismatch_days:
                lines.append(f"    区间总收益 长桥 {s.total_return['longbridge']}× / 腾讯 {s.total_return['tencent']}×")
            if s.volume_note:
                lines.append(f"    {s.volume_note}")
        return "\n".join(lines)


def fetch_reference(store, source, symbols: list[str], start: date, end: date,
                    adjusts: tuple[str, ...] = ("none", "forward"), note: str | None = None,
                    progress=None) -> dict[str, str]:
    """从第二数据源拉数据写入核对表 ref_bars。返回 {股票: 错误信息}（拉取失败的）。"""
    errors: dict[str, str] = {}
    ok = 0
    for adjust in adjusts:
        bars = {}
        for i, sym in enumerate(symbols, 1):
            if sym in errors:
                continue
            # 开头连续两只都连不上，多半是网络或接口整体不可用，剩下的不再逐只重试
            if ok == 0 and sum("ConnectionError" in e for e in errors.values()) >= 2:
                errors[sym] = "跳过：腾讯接口连不上"
                continue
            if progress:
                progress(f"[{i}/{len(symbols)}] 腾讯 {sym} {start} ~ {end} ({adjust}) ...")
            try:
                bars[sym] = source.daily_bars(sym, start, end, adjust)
                ok += 1
            except Exception as exc:  # noqa: BLE001 - 核对源出错不影响其它股票
                errors[sym] = f"{type(exc).__name__}: {exc}"
        if bars:
            store.ingest(bars, source=getattr(source, "name", "reference"), adjust=adjust,
                         reference=True, note=note)
    if "forward" in adjusts and "none" in adjusts:
        from prism_trader.data.adjust import derive_ratio

        derive_ratio(store, [s for s in symbols if s not in errors], note=note, reference=True)
    return errors


def _issue_map(store, symbol: str) -> dict[date, str]:
    df = store.con.execute(
        "SELECT trade_date, issue FROM data_issues WHERE symbol = ? AND trade_date IS NOT NULL",
        [symbol],
    ).fetchall()
    return {pd.Timestamp(d).date(): f"长桥该日入库时被拒：{i}" for d, i in df if "拒" in i or "周末" in i}


def run_xcheck(store, symbols: list[str], *, start: date, end: date, with_returns: bool,
               run_at: str, now_utc: pd.Timestamp | None = None,
               fetch_errors: dict[str, str] | None = None) -> XcheckReport:
    """比较库里已有的主数据和核对数据（不联网）。

    只比较已经收盘的K线：盘中运行时当天未走完的K线两边都可能有、也可能没有，不算差异。
    """
    report = XcheckReport(run_at, start.isoformat(), end.isoformat(), with_returns,
                          fetch_errors=dict(fetch_errors or {}))
    now = now_utc or pd.Timestamp.now(tz="UTC")

    def load(adjust: str, reference: bool) -> dict[str, pd.DataFrame]:
        data = store.load(symbols, adjust=adjust, start=start, end=end, reference=reference)
        return {s: df[df.index <= now] for s, df in data.items()}

    p_none, r_none = load("none", False), load("none", True)
    p_ratio = r_ratio = {}
    if with_returns:
        p_ratio, r_ratio = load("ratio", False), load("ratio", True)
    for sym in symbols:
        if sym in report.fetch_errors:
            report.symbols.append(SymbolCheck(sym, "腾讯拉取失败", error=report.fetch_errors[sym]))
            continue
        report.symbols.append(compare_symbol(
            sym, p_none.get(sym), r_none.get(sym),
            primary_ratio=p_ratio.get(sym) if with_returns else None,
            reference_ratio=r_ratio.get(sym) if with_returns else None,
            primary_issues=_issue_map(store, sym),
        ))
    return report


def save_report(report: XcheckReport, out_dir: Path, day: date) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{day.isoformat()}.json"
    path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path
