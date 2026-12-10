"""长桥（主数据）与腾讯（核对数据）逐日交叉核对。

比较**不复权价格**：同一交易日的开高低收应该一致（交易所的原始成交价，与数据商无关）。
差距超过一个最小价位且超过 0.05% 记为不一致。同时列出一边有、另一边没有的交易日；
长桥入库时拒收过的日子会注明拒收原因，方便对照判断哪边对。

不比较复权后的收益率：腾讯这个接口的"前复权"实际上没有做任何调整，分红拆股信息只能来自长桥。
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
VOLUME_REL_TOL = 0.05
MAX_SAMPLES = 5


@dataclass
class SymbolCheck:
    symbol: str
    status: str  # 一致 / 有差异 / 腾讯数据不全 / 腾讯无数据 / 长桥无数据 / 腾讯拉取失败
    window: list[str | None] = field(default_factory=lambda: [None, None])
    days_compared: int = 0
    price_mismatch_days: int = 0
    only_primary: list[str] = field(default_factory=list)
    only_reference: list[dict[str, Any]] = field(default_factory=list)
    closed_days: list[str] = field(default_factory=list)  # 腾讯多出的零成交日（休市、停牌），只做提示
    price_samples: list[dict[str, Any]] = field(default_factory=list)  # 差距最大的几天，用于显示
    price_mismatches: list[dict[str, Any]] = field(default_factory=list)  # 全部不一致的日子，用于标记
    volume_note: str | None = None
    error: str | None = None

    @property
    def problems(self) -> int:
        return self.price_mismatch_days + len(self.only_primary) + len(self.only_reference)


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
    primary_issues: dict[date, str] | None = None,
) -> SymbolCheck:
    """比较一只股票。输入是 ``BarStore.load`` 返回的 DataFrame（index 为收盘时刻 UTC）。"""
    market = split_symbol(symbol)[1]
    p, r = _by_date(primary, symbol), _by_date(reference, symbol)
    if r.empty:
        return SymbolCheck(symbol, "腾讯无数据")
    if p.empty:
        return SymbolCheck(symbol, "长桥无数据")

    if len(r) < 0.8 * len(p):
        # 例如美股代码后缀没找对，腾讯只返回了最近一两天：重叠部分看起来"一致"，其实没核对到
        return SymbolCheck(symbol, "腾讯数据不全",
                           window=[min(r.index).isoformat(), max(r.index).isoformat()],
                           error=f"腾讯只有 {len(r)} 天，长桥有 {len(p)} 天，没有核对")

    lo, hi = max(min(p.index), min(r.index)), min(max(p.index), max(r.index))
    p, r = p[(p.index >= lo) & (p.index <= hi)], r[(r.index >= lo) & (r.index <= hi)]
    res = SymbolCheck(symbol, "一致", window=[lo.isoformat(), hi.isoformat()])
    issues = primary_issues or {}

    res.only_primary = [d.isoformat() for d in sorted(set(p.index) - set(r.index))]
    for d in sorted(set(r.index) - set(p.index)):
        row = r.loc[d]
        if row.get("volume") == 0 and d not in issues:
            res.closed_days.append(d.isoformat())
            continue
        res.only_reference.append({"date": d.isoformat(), "close": float(row["close"]),
                                   "note": issues.get(d, "")})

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
        for d in worst[bad].sort_values(ascending=False).index:
            res.price_mismatches.append({
                "date": d.isoformat(),
                "longbridge": [float(pc.at[d, c]) for c in ("open", "high", "low", "close")],
                "tencent": [float(rc.at[d, c]) for c in ("open", "high", "low", "close")],
                "max_diff_pct": round(float(worst[d]) * 100, 3),
            })
        res.price_samples = res.price_mismatches[:MAX_SAMPLES]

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

    if res.problems:
        res.status = "有差异"
    return res


@dataclass
class XcheckReport:
    run_at: str
    start: str
    end: str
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
            lines.append(head)
            if s.error:
                lines.append(f"    {s.error}")
            if s.only_primary:
                lines.append(f"    只有长桥有 {len(s.only_primary)} 天：{', '.join(s.only_primary[:MAX_SAMPLES])}")
            if s.only_reference:
                eg = "；".join(f"{x['date']}{('（' + x['note'] + '）') if x['note'] else ''}"
                              for x in s.only_reference[:MAX_SAMPLES])
                lines.append(f"    只有腾讯有 {len(s.only_reference)} 天：{eg}")
            if s.closed_days:
                lines.append(f"    腾讯多出 {len(s.closed_days)} 个零成交日（休市或停牌，长桥没有是对的）："
                             f"{', '.join(s.closed_days[:MAX_SAMPLES])}")
            for x in s.price_samples:
                lines.append(f"    {x['date']} 开高低收 长桥 {x['longbridge']} / 腾讯 {x['tencent']}（最大差 {x['max_diff_pct']}%）")
            if s.volume_note:
                lines.append(f"    {s.volume_note}")
        return "\n".join(lines)


# 核对数据已经有的日期不再重拉，只往回多拉这么多天（覆盖腾讯事后修正的数据）
REFETCH_OVERLAP_DAYS = 10


def fetch_reference(store, source, symbols: list[str], start: date, end: date,
                    note: str | None = None, progress=None) -> dict[str, str]:
    """从第二数据源拉不复权日线写入核对表 ref_bars。返回 {股票: 错误信息}（拉取失败的）。

    增量拉取：核对表里已经有从 start 开始的数据时，只拉最后一天往前 10 天以后的部分，
    避免每次核对都把十年历史重拉一遍（请求太多会被腾讯拦截）。
    """
    from datetime import timedelta

    from prism_trader.data.tencent_source import BlockedError

    have = _reference_ranges(store, symbols)
    errors: dict[str, str] = {}
    bars = {}
    ok = 0
    blocked = None
    for i, sym in enumerate(symbols, 1):
        if blocked:
            errors[sym] = f"跳过：{blocked}"
            continue
        # 开头连续两只都连不上，多半是网络或接口整体不可用，剩下的不再逐只重试
        if ok == 0 and sum("ConnectionError" in e for e in errors.values()) >= 2:
            errors[sym] = "跳过：腾讯接口连不上"
            continue
        first, last = have.get(sym, (None, None))
        sym_start = start
        if first is not None and first <= start + timedelta(days=7) and last is not None:
            sym_start = max(start, last - timedelta(days=REFETCH_OVERLAP_DAYS))
        if sym_start > end:
            continue
        if progress:
            progress(f"[{i}/{len(symbols)}] 腾讯 {sym} {sym_start} ~ {end} ...")
        try:
            bars[sym] = source.daily_bars(sym, sym_start, end, "none")
            ok += 1
        except BlockedError as exc:
            blocked = "腾讯防火墙拦截，暂停请求"
            errors[sym] = str(exc)
        except Exception as exc:  # noqa: BLE001 - 核对源出错不影响其它股票
            errors[sym] = f"{type(exc).__name__}: {exc}"
    if bars:
        store.ingest(bars, source=getattr(source, "name", "reference"), adjust="none",
                     reference=True, note=note)
    return errors


def _reference_ranges(store, symbols: list[str]) -> dict[str, tuple[date, date]]:
    rows = store.con.execute(
        "SELECT symbol, min(trade_date), max(trade_date) FROM ref_bars "
        "WHERE adjust = 'none' AND symbol IN (SELECT unnest(?::VARCHAR[])) GROUP BY symbol",
        [symbols],
    ).fetchall()
    return {s: (pd.Timestamp(a).date(), pd.Timestamp(b).date()) for s, a, b in rows}


def _issue_map(store, symbol: str) -> dict[date, str]:
    df = store.con.execute(
        "SELECT trade_date, issue FROM data_issues WHERE symbol = ? AND trade_date IS NOT NULL",
        [symbol],
    ).fetchall()
    return {pd.Timestamp(d).date(): f"长桥该日入库时被拒：{i}" for d, i in df if "拒" in i or "周末" in i}


def run_xcheck(store, symbols: list[str], *, start: date, end: date, run_at: str, now_utc: pd.Timestamp | None = None,
               fetch_errors: dict[str, str] | None = None) -> XcheckReport:
    """比较库里已有的主数据和核对数据（不联网）。

    只比较已经收盘的K线：盘中运行时当天未走完的K线两边都可能有、也可能没有，不算差异。
    """
    report = XcheckReport(run_at, start.isoformat(), end.isoformat(),
                          fetch_errors=dict(fetch_errors or {}))
    now = now_utc or pd.Timestamp.now(tz="UTC")

    def load(adjust: str, reference: bool) -> dict[str, pd.DataFrame]:
        data = store.load(symbols, adjust=adjust, start=start, end=end, reference=reference)
        return {s: df[df.index <= now] for s, df in data.items()}

    p_none, r_none = load("none", False), load("none", True)
    for sym in symbols:
        if sym in report.fetch_errors:
            report.symbols.append(SymbolCheck(sym, "腾讯拉取失败", error=report.fetch_errors[sym]))
            continue
        report.symbols.append(compare_symbol(
            sym, p_none.get(sym), r_none.get(sym),
            primary_issues=_issue_map(store, sym),
        ))
    return report


CHECKED_STATUSES = ("一致", "有差异")


def flags_from_report(report: XcheckReport) -> list[tuple[str, date, str, str]]:
    """把核对结果变成可疑数据标记：价格不一致的日子、长桥缺失的日子。

    腾讯缺失的日子不标记（不说明长桥有问题），休市日不标记。
    """
    out: list[tuple[str, date, str, str]] = []
    for s in report.symbols:
        if s.status not in CHECKED_STATUSES:
            continue
        for x in s.price_mismatches:
            out.append((s.symbol, date.fromisoformat(x["date"]), "价格不一致",
                        f"开高低收 长桥 {x['longbridge']} / 腾讯 {x['tencent']}（最大差 {x['max_diff_pct']}%）"))
        for x in s.only_reference:
            detail = f"长桥没有这天，腾讯收盘 {x['close']}"
            if x["note"]:
                detail += f"；{x['note']}"
            out.append((s.symbol, date.fromisoformat(x["date"]), "长桥缺失", detail))
    return out


def save_flags(store, report: XcheckReport) -> int:
    """把核对结果写进 data_flags（只替换实际核对过的股票和区间）。"""
    checked = [s.symbol for s in report.symbols if s.status in CHECKED_STATUSES]
    if not checked:
        return 0
    return store.replace_flags(checked, date.fromisoformat(report.start), date.fromisoformat(report.end),
                               flags_from_report(report))


def flags_summary(flags: pd.DataFrame, limit: int = 5) -> list[str]:
    """给命令行和日报用的几行说明。"""
    if flags is None or flags.empty:
        return []
    lines = []
    for sym, g in flags.groupby("symbol", sort=True):
        kinds = "，".join(f"{k} {n} 天" for k, n in g["kind"].value_counts().items())
        eg = "、".join(pd.Timestamp(d).date().isoformat() for d in g["trade_date"].head(limit))
        lines.append(f"{sym}：{kinds}（{eg}{' 等' if len(g) > limit else ''}）")
    return lines


def save_report(report: XcheckReport, out_dir: Path, day: date) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{day.isoformat()}.json"
    path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path
