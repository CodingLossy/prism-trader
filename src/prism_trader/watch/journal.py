"""短线盯盘事件持久化账本与事后收益复盘评估（零第三方重依赖）。

每次 ``scan_once()`` 触发新提醒（触价、异动、官方公告、突发新闻）时，自动以只追加 JSONL 格式
落盘到 ``data/watch_events.jsonl``。后续可通过 ``python -m prism_trader.watch review``
结合真实后续交易日收盘价统计各类提醒触发后 +1 / +3 / +5 个交易日的收益与胜率，
把短线规则从主观直觉逐步转化为可量化的事件统计。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

DEFAULT_WATCH_JOURNAL = Path("data/watch_events.jsonl")
DEFAULT_WATCH_CLOSES = Path("data/watch_daily_closes.json")


def _event_id(symbol: str, kind: str, trade_date: str, news_id: str, triggered_at: str) -> str:
    raw = f"{symbol}|{kind}|{news_id}" if news_id else f"{symbol}|{kind}|{trade_date}|{triggered_at[:16]}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:14]


def load_journal_events(journal_path: Path = DEFAULT_WATCH_JOURNAL) -> list[dict[str, Any]]:
    """读取全部已记录的短线提醒与新闻事件。"""
    if not journal_path.exists():
        return []
    events: list[dict[str, Any]] = []
    for raw in journal_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def append_watch_events(
    alerts: list[dict[str, Any]],
    stocks: list[dict[str, Any]],
    news: list[dict[str, Any]],
    scan_at: str,
    *,
    journal_path: Path = DEFAULT_WATCH_JOURNAL,
) -> int:
    """将本轮新触发的提醒去重后追加到事件账本，返回新写入条数。"""
    if not alerts:
        return 0

    existing_ids = {str(e.get("event_id", "")) for e in load_journal_events(journal_path)}
    stock_by_sym = {s["symbol"]: s for s in stocks}
    news_by_id = {n["id"]: n for n in news if n.get("id")}

    new_records: list[dict[str, Any]] = []
    for a in alerts:
        sym = str(a.get("symbol") or "")
        kind = str(a.get("kind") or "")
        triggered_at = str(a.get("triggered_at") or scan_at)
        trade_date = triggered_at[:10] if len(triggered_at) >= 10 else scan_at[:10]
        news_id = str(a.get("news_id") or "")
        eid = _event_id(sym, kind, trade_date, news_id, triggered_at)
        if eid in existing_ids:
            continue
        existing_ids.add(eid)

        st = stock_by_sym.get(sym) or {}
        tech = st.get("technicals") or {}
        ni = news_by_id.get(news_id) or {}
        # 仅当事件发布日与本次扫描日为同一天时，当前实时价才代表真实触发价；跨日补录的历史新闻/公告留空，复盘时按发布日收盘价作基准
        same_day_event = (trade_date == scan_at[:10])
        rec = {
            "event_id": eid,
            "recorded_at": scan_at,
            "triggered_at": triggered_at,
            "trade_date": trade_date,
            "symbol": sym,
            "name": st.get("name", sym),
            "market": st.get("market", ""),
            "currency": st.get("currency", ""),
            "kind": kind,
            "level": a.get("level", ""),
            "message": a.get("message", ""),
            "url": a.get("url", ""),
            "news_id": news_id,
            "source": ni.get("source", ""),
            "category": ni.get("category", ""),
            "sentiment": ni.get("sentiment", ""),
            "tags": list(ni.get("tags") or []),
            "price_at_event": st.get("last_price") if same_day_event else None,
            "chg_pct_at_event": st.get("chg_pct") if same_day_event else None,
            "zone_status": st.get("zone_status", ""),
            "trend": tech.get("trend", ""),
            "rsi14": tech.get("rsi14"),
            "vol_ratio": tech.get("vol_ratio"),
            "net_inflow": st.get("net_inflow"),
        }
        new_records.append(rec)

    if not new_records:
        return 0

    journal_path.parent.mkdir(parents=True, exist_ok=True)
    with journal_path.open("a", encoding="utf-8") as fh:
        for rec in new_records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return len(new_records)


def load_daily_closes_from_duckdb(
    symbols: list[str],
    db_path: Path = Path("data/market.duckdb"),
    *,
    adjust: str = "ratio",
) -> dict[str, list[tuple[str, float]]]:
    """可选从本地 DuckDB 行情库读取收盘价序列（无 duckdb 或库不存在时安全返回空字典）。"""
    if not symbols or not db_path.exists():
        return {}
    try:
        import duckdb
    except Exception:  # noqa: BLE001 - Muse 轻量环境未安装 duckdb 时静默跳过
        return {}

    out: dict[str, list[tuple[str, float]]] = {}
    con = None
    try:
        con = duckdb.connect(str(db_path), read_only=True)
        pending = sorted(set(symbols))
        # 优先使用指定复权口径（默认 ratio），缺失该口径的标的再依次回退 forward / none
        for adj in dict.fromkeys((adjust, "forward", "none")):
            if not pending:
                break
            rows = con.execute(
                """
                SELECT symbol, CAST(trade_date AS VARCHAR) AS d, close
                FROM daily_bars
                WHERE adjust = ? AND symbol IN (SELECT unnest(?::VARCHAR[]))
                ORDER BY symbol, trade_date
                """,
                [adj, pending],
            ).fetchall()
            for sym, d_str, close_px in rows:
                if close_px is not None and float(close_px) > 0:
                    out.setdefault(str(sym), []).append((str(d_str)[:10], float(close_px)))
            pending = [s for s in pending if s not in out]
    except Exception:  # noqa: BLE001
        return {}
    finally:
        if con is not None:
            con.close()
    return out


def load_watch_daily_closes(
    closes_path: Path = DEFAULT_WATCH_CLOSES,
    symbols: list[str] | None = None,
) -> dict[str, list[tuple[str, float]]]:
    """读取云端零重依赖的日线收盘价缓存（JSON：{symbol: {YYYY-MM-DD: close}}）。"""
    if not closes_path.exists():
        return {}
    try:
        raw = json.loads(closes_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, dict):
        return {}
    allowed = {s.upper() for s in symbols} if symbols is not None else None
    out: dict[str, list[tuple[str, float]]] = {}
    for sym, by_date in raw.items():
        norm_sym = str(sym).upper()
        if allowed is not None and norm_sym not in allowed:
            continue
        if not isinstance(by_date, dict):
            continue
        pairs: list[tuple[str, float]] = []
        for d_str, px in by_date.items():
            try:
                val = float(px)
            except (TypeError, ValueError):
                continue
            if len(str(d_str)) >= 10 and val > 0:
                pairs.append((str(d_str)[:10], round(val, 4)))
        if pairs:
            pairs.sort(key=lambda x: x[0])
            out[norm_sym] = pairs
    return out


def update_watch_daily_closes(
    updates: dict[str, dict[str, float]],
    closes_path: Path = DEFAULT_WATCH_CLOSES,
    *,
    max_days_per_symbol: int = 180,
) -> int:
    """原子合并写入轻量日线收盘价缓存，供无 DuckDB 的云端（如 Muse）回填历史基准价并计算复盘收益。"""
    if not updates:
        return 0
    existing: dict[str, dict[str, float]] = {}
    if closes_path.exists():
        try:
            loaded = json.loads(closes_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for sym, by_date in loaded.items():
                    if isinstance(by_date, dict):
                        existing[str(sym).upper()] = {
                            str(d)[:10]: round(float(v), 4)
                            for d, v in by_date.items()
                            if v is not None and float(v) > 0
                        }
        except Exception:  # noqa: BLE001
            existing = {}

    changed = 0
    for sym, by_date in updates.items():
        norm_sym = str(sym).upper()
        bucket = existing.setdefault(norm_sym, {})
        for d_str, px in by_date.items():
            if px is None or float(px) <= 0 or len(str(d_str)) < 10:
                continue
            day_key = str(d_str)[:10]
            val = round(float(px), 4)
            if bucket.get(day_key) != val:
                bucket[day_key] = val
                changed += 1
        if len(bucket) > max_days_per_symbol:
            kept_days = sorted(bucket)[-max_days_per_symbol:]
            existing[norm_sym] = {d: bucket[d] for d in kept_days}

    if changed == 0 and closes_path.exists():
        return 0

    closes_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = closes_path.with_suffix(closes_path.suffix + ".tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(closes_path)
    return changed


def load_combined_daily_closes(
    symbols: list[str],
    *,
    db_path: Path = Path("data/market.duckdb"),
    closes_path: Path = DEFAULT_WATCH_CLOSES,
    adjust: str = "ratio",
) -> dict[str, list[tuple[str, float]]]:
    """合并轻量 JSON 日线缓存与本地 DuckDB 行情库（DuckDB 存在时优先覆盖同日收盘价）。"""
    if not symbols:
        return {}
    merged: dict[str, dict[str, float]] = {}
    for sym, pairs in load_watch_daily_closes(closes_path, symbols=symbols).items():
        merged[sym] = {d: px for d, px in pairs}
    for sym, pairs in load_daily_closes_from_duckdb(symbols, db_path, adjust=adjust).items():
        bucket = merged.setdefault(sym.upper(), {})
        for d, px in pairs:
            bucket[d] = px
    return {sym: sorted(by_d.items(), key=lambda x: x[0]) for sym, by_d in merged.items() if by_d}


def _aggregate_bucket(rows: list[dict[str, Any]], horizons: tuple[int, ...]) -> dict[str, Any]:
    bucket: dict[str, Any] = {"events": len(rows)}
    for h in horizons:
        key = f"ret_{h}d"
        vals = [float(r[key]) for r in rows if r.get(key) is not None]
        if vals:
            wins = sum(1 for v in vals if v > 0)
            bucket[f"n_{h}d"] = len(vals)
            bucket[f"avg_{h}d"] = round(sum(vals) / len(vals), 4)
            bucket[f"win_rate_{h}d"] = round(wins / len(vals), 4)
        else:
            bucket[f"n_{h}d"] = 0
            bucket[f"avg_{h}d"] = None
            bucket[f"win_rate_{h}d"] = None
    return bucket


def evaluate_journal_events(
    events: list[dict[str, Any]],
    price_series_by_symbol: dict[str, list[tuple[str, float]]],
    *,
    horizons: tuple[int, ...] = (1, 3, 5),
) -> dict[str, Any]:
    """用事件发生日之后的真实收盘价计算 +1 / +3 / +5 个交易日收益与胜率（零未来函数）。"""
    evaluated_rows: list[dict[str, Any]] = []
    evaluated_count = 0

    for ev in events:
        sym = str(ev.get("symbol") or "")
        tdate = str(ev.get("trade_date") or "")
        series = price_series_by_symbol.get(sym) or []

        rec_date = str(ev.get("recorded_at") or "")[:10]
        base_px = ev.get("price_at_event") if (not rec_date or rec_date == tdate) else None
        if base_px is None or float(base_px) <= 0:
            same_day = [px for d, px in series if d == tdate]
            base_px = same_day[-1] if same_day else None

        future = [(d, px) for d, px in series if d > tdate]
        row: dict[str, Any] = {
            "event_id": ev.get("event_id", ""),
            "triggered_at": ev.get("triggered_at", ""),
            "trade_date": tdate,
            "symbol": sym,
            "name": ev.get("name", sym),
            "kind": ev.get("kind", ""),
            "level": ev.get("level", ""),
            "sentiment": ev.get("sentiment") or "未标注",
            "source": ev.get("source", ""),
            "message": ev.get("message", ""),
            "url": ev.get("url", ""),
            "price_at_event": float(base_px) if base_px is not None else None,
        }

        has_any = False
        for h in horizons:
            key = f"ret_{h}d"
            if base_px is not None and float(base_px) > 0 and len(future) >= h:
                row[key] = round((future[h - 1][1] / float(base_px)) - 1.0, 4)
                has_any = True
            else:
                row[key] = None
        if has_any:
            evaluated_count += 1
        evaluated_rows.append(row)

    def _group_by(field: str) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in evaluated_rows:
            k = str(r.get(field) or "未知")
            buckets.setdefault(k, []).append(r)
        return {k: _aggregate_bucket(v, horizons) for k, v in sorted(buckets.items())}

    return {
        "total_events": len(evaluated_rows),
        "evaluated_events": evaluated_count,
        "pending_events": len(evaluated_rows) - evaluated_count,
        "horizons": list(horizons),
        "by_kind": _group_by("kind"),
        "by_sentiment": _group_by("sentiment"),
        "by_symbol": _group_by("symbol"),
        "recent_events": list(reversed(evaluated_rows[-20:])),
    }


def format_review_markdown(review: dict[str, Any]) -> str:
    """将事件账本事后复盘结果整理为精简 Markdown。"""
    lines = [
        f"## 短线事件复盘统计（总记录 {review['total_events']} 条 | 已结算 {review['evaluated_events']} 条 | 待验证 {review['pending_events']} 条）",
        "",
    ]
    if review["total_events"] == 0:
        lines.append("尚无历史提醒记录。运行 `scan` 触发触价、公告或突发新闻后会自动写入事件账本。")
        return "\n".join(lines)

    def _fmt_pct(v: float | None) -> str:
        return f"{v:+.2%}" if v is not None else "--"

    def _fmt_wr(v: float | None) -> str:
        return f"{v:.0%}" if v is not None else "--"

    lines.append("### 按提醒类型统计（+1日 / +3日 / +5日均值与胜率）")
    for kind, st in (review.get("by_kind") or {}).items():
        lines.append(
            f"- {kind}（{st['events']} 条）| "
            f"+1日 {_fmt_pct(st.get('avg_1d'))}（胜率 {_fmt_wr(st.get('win_rate_1d'))}，样本 {st.get('n_1d', 0)}）| "
            f"+3日 {_fmt_pct(st.get('avg_3d'))}（胜率 {_fmt_wr(st.get('win_rate_3d'))}，样本 {st.get('n_3d', 0)}）| "
            f"+5日 {_fmt_pct(st.get('avg_5d'))}（胜率 {_fmt_wr(st.get('win_rate_5d'))}，样本 {st.get('n_5d', 0)}）"
        )
    lines.append("")

    lines.append("### 最近事件明细（最多展示 10 条）")
    for r in (review.get("recent_events") or [])[:10]:
        px = f"{r['price_at_event']:.2f}" if r.get("price_at_event") is not None else "--"
        lines.append(
            f"- [{r['triggered_at']}] {r['symbol']} [{r['kind']}] 触发价 {px} | "
            f"+1日 {_fmt_pct(r.get('ret_1d'))} / +3日 {_fmt_pct(r.get('ret_3d'))} / +5日 {_fmt_pct(r.get('ret_5d'))} | "
            f"{r['message']}"
        )
    return "\n".join(lines)
