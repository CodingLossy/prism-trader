"""个股短线盘中盯盘引擎：长桥实时行情 + 分钟线技术位 + 资金流 + 多源新闻 + 提醒冷却去重。"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from prism_trader.watch import quality
from prism_trader.watch.config import DEFAULT_WATCH_FILE, DEFAULT_WATCH_STATE, StockPlan, WatchConfig, load_watch_config
from prism_trader.watch.journal import (
    DEFAULT_WATCH_JOURNAL,
    append_watch_events,
    load_watch_daily_closes,
    update_watch_daily_closes,
)
from prism_trader.watch.news import (
    NewsItem,
    _norm_title,
    filing_id,
    collect_news,
    news_fingerprint,
    resolve_news_proxy_modes,
    titles_similar,
)
from prism_trader.watch.notify import NotifyResult, configured_channels, format_alerts_markdown, load_env_file, send_wechat

log = logging.getLogger(__name__)
try:
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001 - 极简 Linux 容器未装 tzdata 时退回固定 UTC+8
    SHANGHAI = timezone(timedelta(hours=8))

try:
    _MARKET_TZS = {"HK": ZoneInfo("Asia/Hong_Kong"), "US": ZoneInfo("America/New_York")}
except Exception:  # noqa: BLE001
    _MARKET_TZS = {"HK": timezone(timedelta(hours=8)), "US": timezone(timedelta(hours=-5))}

_PRICE_ALERT_PRIORITY: dict[str, int] = {
    "STOP_LOSS": 0,
    "TAKE_PROFIT": 1,
    "BREAKOUT": 2,
    "BUY_ZONE": 3,
    "INTRADAY_MOVE": 4,
    "VOLUME_SPIKE": 5,
}
_HIGH_VALUE_EVENT_TAGS = frozenset({"业绩/销量", "产品/合作", "融资/减持", "评级/目标价", "监管/风险"})


def resolve_quote_transport() -> str:
    """解析长桥行情传输模式（``ws`` 或 ``http``）。

    支持 ``PRISM_QUOTE_TRANSPORT`` 与长桥官方 ``LONGBRIDGE_QUOTE_TRANSPORT`` 两个环境变量；
    云端虚拟机若受限无法建 WebSocket 长连接，设为 ``http`` 即可走纯 HTTPS REST 拉取行情。
    """
    raw = (os.environ.get("PRISM_QUOTE_TRANSPORT") or os.environ.get("LONGBRIDGE_QUOTE_TRANSPORT") or "").strip().lower()
    if raw in ("http", "https", "rest"):
        return "http"
    return "ws"


def coalesce_price_alerts(price_alerts: list[AlertItem]) -> list[AlertItem]:
    """将同只标的同一轮扫描触发的多条行情类提醒按优先级合并为一条，避免一价多报。"""
    if len(price_alerts) <= 1:
        return list(price_alerts)
    ordered = sorted(price_alerts, key=lambda a: _PRICE_ALERT_PRIORITY.get(a.kind, 99))
    primary = ordered[0]
    extras = [a.message for a in ordered[1:] if a.message]
    merged_msg = f"{primary.message}；同时" + "、".join(extras) if extras else primary.message
    return [
        AlertItem(
            symbol=primary.symbol,
            kind=primary.kind,
            level=primary.level,
            message=merged_msg,
            triggered_at=primary.triggered_at,
            url=primary.url,
            news_id=primary.news_id,
        )
    ]


@dataclass
class AlertItem:
    symbol: str
    kind: str  # STOP_LOSS / TAKE_PROFIT / BREAKOUT / BUY_ZONE / INTRADAY_MOVE / VOLUME_SPIKE / NEW_FILING / NEW_NEWS
    level: str  # 紧急 / 机会 / 异动 / 公告 / 新闻
    message: str
    triggered_at: str
    url: str = ""
    news_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ema_last(values: list[float], *, alpha: float) -> float:
    """与 pandas ``ewm(alpha=alpha, adjust=False).mean().iloc[-1]`` 等价的纯标准库实现。"""
    acc = float(values[0])
    one_minus = 1.0 - alpha
    for v in values[1:]:
        acc = alpha * float(v) + one_minus * acc
    return acc


def compute_intraday_technicals(closes: list[float], volumes: list[float]) -> dict[str, Any]:
    """根据分钟 K 线计算短期 EMA 趋势、RSI14 和最新放量倍数（零第三方依赖）。"""
    if len(closes) < 5:
        return {"trend": "数据不足", "ema5": None, "ema20": None, "rsi14": None, "vol_ratio": None, "volume_spike": False}
    ema5 = _ema_last(closes, alpha=2.0 / (5.0 + 1.0))
    span20 = min(20, len(closes))
    ema20 = _ema_last(closes, alpha=2.0 / (span20 + 1.0))
    gap = (ema5 - ema20) / ema20 if ema20 > 0 else 0.0
    if gap > 0.002:
        trend = "短线多头"
    elif gap < -0.002:
        trend = "短线空头"
    else:
        trend = "震荡"

    rsi14 = None
    if len(closes) >= 15:
        deltas = [float(closes[i]) - float(closes[i - 1]) for i in range(1, len(closes))]
        gains = [d if d > 0.0 else 0.0 for d in deltas]
        losses = [-d if d < 0.0 else 0.0 for d in deltas]
        gain = _ema_last(gains, alpha=1.0 / 14.0)
        loss = _ema_last(losses, alpha=1.0 / 14.0)
        if loss == 0.0:
            rsi14 = 100.0
        else:
            rs = gain / loss
            rsi14 = round(float(100.0 - 100.0 / (1.0 + rs)), 1)

    vol_ratio = None
    volume_spike = False
    if len(volumes) >= 6:
        # 用倒数第 2 根完整 K 线（若当前 K 线刚开盘量偏小）与最新 K 线取大值对比前 10 根均值
        vols = [float(v) for v in volumes]
        base_slice = vols[max(0, len(vols) - 12):-2] if len(vols) > 4 else vols[:-1]
        avg_vol = (sum(base_slice) / len(base_slice)) if base_slice else 0.0
        recent_v = max(vols[-1], vols[-2])
        if avg_vol > 0:
            vol_ratio = round(recent_v / avg_vol, 2)
            volume_spike = vol_ratio >= 2.0

    return {
        "trend": trend,
        "ema5": round(ema5, 3),
        "ema20": round(ema20, 3),
        "rsi14": rsi14,
        "vol_ratio": vol_ratio,
        "volume_spike": volume_spike,
    }


def _holding_metrics(plan: StockPlan, last_price: float | None) -> dict[str, Any] | None:
    """根据配置的真实持仓股数与成本价计算实时市值和浮盈亏（未持仓返回 None）。"""
    if plan.holding_shares <= 0:
        return None
    shares = int(plan.holding_shares)
    avg_cost = float(plan.avg_cost) if plan.avg_cost is not None else None
    cost_basis = round(shares * avg_cost, 2) if avg_cost is not None else None
    market_value = round(shares * float(last_price), 2) if (last_price is not None and last_price > 0) else None
    unrealized_pnl = (
        round(market_value - cost_basis, 2)
        if (market_value is not None and cost_basis is not None)
        else None
    )
    unrealized_pnl_pct = (
        round(float(last_price) / avg_cost - 1.0, 4)
        if (last_price is not None and last_price > 0 and avg_cost is not None and avg_cost > 0)
        else None
    )
    return {
        "shares": shares,
        "avg_cost": avg_cost,
        "cost_basis": cost_basis,
        "market_value": market_value,
        "unrealized_pnl": unrealized_pnl,
        "unrealized_pnl_pct": unrealized_pnl_pct,
    }


def evaluate_plan_alerts(
    plan: StockPlan,
    quote: dict[str, Any],
    technicals: dict[str, Any],
    now_str: str,
) -> tuple[str, list[AlertItem]]:
    """根据个股计划价位和实时行情判定当前位置状态与触价/异动提醒。"""
    px = quote.get("last_price")
    chg = quote.get("chg_pct")
    if px is None or px <= 0:
        return "无行情", []

    alerts: list[AlertItem] = []
    zone_status = "观察区间"

    if plan.stop_loss is not None and px <= plan.stop_loss:
        zone_status = "触发止损"
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="STOP_LOSS", level="紧急",
            message=f"最新价 {px:.2f} 跌破硬止损位 {plan.stop_loss:.2f}，请立即复核风险",
            triggered_at=now_str,
        ))
    elif plan.take_profit is not None and px >= plan.take_profit:
        zone_status = "到达止盈"
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="TAKE_PROFIT", level="机会",
            message=f"最新价 {px:.2f} 触及目标止盈位 {plan.take_profit:.2f}，可考虑分批落袋",
            triggered_at=now_str,
        ))
    elif plan.breakout is not None and px >= plan.breakout:
        zone_status = "突破关注位"
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="BREAKOUT", level="机会",
            message=f"最新价 {px:.2f} 站上突破关注位 {plan.breakout:.2f}（{technicals.get('trend', '')}）",
            triggered_at=now_str,
        ))
    elif plan.buy_zone is not None and plan.buy_zone[0] <= px <= plan.buy_zone[1]:
        zone_status = "落入低吸区间"
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="BUY_ZONE", level="机会",
            message=f"最新价 {px:.2f} 进入计划低吸区间 [{plan.buy_zone[0]:.2f}, {plan.buy_zone[1]:.2f}]",
            triggered_at=now_str,
        ))

    if chg is not None and abs(chg) >= plan.intraday_move_pct:
        direction = "大涨" if chg > 0 else "大跌"
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="INTRADAY_MOVE", level="异动",
            message=f"盘中{direction} {chg:+.2f}%（最新 {px:.2f}，超过 ±{plan.intraday_move_pct:.1f}% 阈值）",
            triggered_at=now_str,
        ))

    if technicals.get("volume_spike") and technicals.get("vol_ratio"):
        alerts.append(AlertItem(
            symbol=plan.symbol, kind="VOLUME_SPIKE", level="异动",
            message=f"分钟线显著放量（量比 {technicals['vol_ratio']:.2f}x，当前趋势：{technicals.get('trend')}）",
            triggered_at=now_str,
        ))

    return zone_status, alerts


def _fetch_longbridge_live(ctx, config: WatchConfig) -> tuple[dict[str, dict], dict[str, dict], dict[str, float | None]]:
    """一次拉取全部监控标的的实时报价、分钟线指标与盘中净资金流。"""
    from longbridge.openapi import AdjustType, Period

    period_enum = getattr(Period, config.settings.bar_period)
    syms = config.symbols
    quotes_map: dict[str, dict[str, Any]] = {}

    for q in ctx.quote(syms) or []:
        last_px = float(q.last_done) if q.last_done is not None else None
        prev_px = float(q.prev_close) if q.prev_close is not None else None
        chg_pct = round((last_px / prev_px - 1.0) * 100.0, 2) if (last_px and prev_px and prev_px > 0) else None
        ts = getattr(q, "timestamp", None)
        ts_str = ts.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S") if isinstance(ts, datetime) else ""
        quotes_map[q.symbol] = {
            "last_price": last_px,
            "prev_close": prev_px,
            "open": float(q.open) if q.open is not None else None,
            "high": float(q.high) if q.high is not None else None,
            "low": float(q.low) if q.low is not None else None,
            "volume": float(q.volume) if q.volume is not None else None,
            "turnover": float(q.turnover) if getattr(q, "turnover", None) is not None else None,
            "chg_pct": chg_pct,
            "quote_time": ts_str,
        }

    tech_map: dict[str, dict[str, Any]] = {}
    flow_map: dict[str, float | None] = {}
    for sym in syms:
        try:
            bars = ctx.candlesticks(sym, period_enum, config.settings.bar_count, AdjustType.NoAdjust) or []
            closes = [float(b.close) for b in bars if b.close is not None]
            vols = [float(b.volume) for b in bars if b.volume is not None]
            tech = compute_intraday_technicals(closes, vols)
            tech["sparkline"] = [round(c, 3) for c in closes[-24:]]
            tech["bar_period"] = config.settings.bar_period
            tech_map[sym] = tech
        except Exception as exc:  # noqa: BLE001
            log.warning("分钟 K 线拉取失败 %s: %s", sym, exc)
            tech_map[sym] = {"trend": "拉取失败", "ema5": None, "ema20": None, "rsi14": None,
                             "vol_ratio": None, "volume_spike": False, "sparkline": [], "bar_period": config.settings.bar_period}
        try:
            flows = ctx.capital_flow(sym) or []
            flow_map[sym] = round(float(flows[-1].inflow), 2) if flows else None
        except Exception as exc:  # noqa: BLE001
            log.warning("资金流拉取失败 %s: %s", sym, exc)
            flow_map[sym] = None

    return quotes_map, tech_map, flow_map


def _load_prev_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _open_quote_context():
    """创建静默的长桥行情上下文（关闭套餐横幅打印，并按环境变量支持 HTTP/WS 传输切换）。"""
    from longbridge.openapi import Config, QuoteContext

    prev_pkg = os.environ.get("LONGBRIDGE_PRINT_QUOTE_PACKAGES")
    prev_tr = os.environ.get("LONGBRIDGE_QUOTE_TRANSPORT")
    os.environ["LONGBRIDGE_PRINT_QUOTE_PACKAGES"] = "false"
    if resolve_quote_transport() == "http":
        os.environ["LONGBRIDGE_QUOTE_TRANSPORT"] = "http"
    try:
        return QuoteContext(Config.from_apikey_env())
    finally:
        if prev_pkg is None:
            os.environ.pop("LONGBRIDGE_PRINT_QUOTE_PACKAGES", None)
        else:
            os.environ["LONGBRIDGE_PRINT_QUOTE_PACKAGES"] = prev_pkg
        if prev_tr is None:
            os.environ.pop("LONGBRIDGE_QUOTE_TRANSPORT", None)
        else:
            os.environ["LONGBRIDGE_QUOTE_TRANSPORT"] = prev_tr


def _collect_daily_close_updates(
    config: WatchConfig,
    quotes_map: dict[str, dict[str, Any]],
    *,
    ctx=None,
    closes_path: Path | None = None,
    now_str: str = "",
) -> dict[str, dict[str, float]]:
    """收集用于云端轻量日线缓存的收盘价（优先当日实时价，历史天数不足时顺手补近 15 个交易日）。"""
    updates: dict[str, dict[str, float]] = {}
    existing = load_watch_daily_closes(closes_path, symbols=config.symbols) if closes_path is not None else {}

    for plan in config.stocks:
        q = quotes_map.get(plan.symbol) or {}
        last_px = q.get("last_price")
        if last_px is not None and float(last_px) > 0:
            qt = str(q.get("quote_time") or "")
            day_key = qt[:10] if len(qt) >= 10 else now_str[:10]
            if len(day_key) == 10:
                updates.setdefault(plan.symbol, {})[day_key] = round(float(last_px), 4)

        if ctx is not None and len(existing.get(plan.symbol.upper()) or []) < 10:
            try:
                from longbridge.openapi import AdjustType, Period

                mkt_tz = _MARKET_TZS.get(plan.market, SHANGHAI)
                day_bars = ctx.candlesticks(plan.symbol, Period.Day, 15, AdjustType.NoAdjust) or []
                for b in day_bars:
                    if b.close is None or float(b.close) <= 0:
                        continue
                    ts = getattr(b, "timestamp", None)
                    if isinstance(ts, datetime):
                        d_str = ts.astimezone(mkt_tz).date().isoformat()
                        updates.setdefault(plan.symbol, {})[d_str] = round(float(b.close), 4)
            except Exception as exc:  # noqa: BLE001
                log.warning("日线收盘缓存回填失败 %s: %s", plan.symbol, exc)

    return updates


def scan_once(
    *,
    config_path: Path = DEFAULT_WATCH_FILE,
    state_path: Path = DEFAULT_WATCH_STATE,
    journal_path: Path | None = DEFAULT_WATCH_JOURNAL,
    closes_path: Path | None = None,
    event_db: Path | None = None,
    env_file: Path = Path(".env"),
    notify: bool = False,
    skip_quotes: bool = False,
    ctx=None,
    live_fetcher=None,
    news_fetcher=None,
    notifier=None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一次完整的盘中短线扫描：行情 + 技术位 + 资金流 + 多源新闻 + 提醒冷却去重 + 落盘。"""
    load_env_file(env_file)
    config = load_watch_config(config_path)
    now_dt = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    now_ts = now_dt.timestamp()

    prev = _load_prev_state(state_path)
    is_first_run = not bool(prev)
    seen_news_ids: set[str] = set(prev.get("seen_news_ids") or [])
    # 升级前的短标题 ID 会碰撞，只迁移上次快照中有文档地址的已读公告。
    for item in prev.get("news") or []:
        if item.get("category") == "官方公告" and item.get("url") and item.get("id") in seen_news_ids:
            seen_news_ids.add(filing_id(item["symbol"], item["title"], item["url"], item["published_at"]))
    seen_news_norms: list[str] = [str(x) for x in (prev.get("seen_news_norms") or []) if isinstance(x, str)]
    seen_norms_by_sym: dict[str, list[str]] = {}
    for fp in seen_news_norms:
        if "|" in fp:
            s_k, n_k = fp.split("|", 1)
            seen_norms_by_sym.setdefault(s_k, []).append(n_k)
    last_sent_map: dict[str, float] = {str(k): float(v) for k, v in (prev.get("last_alert_sent") or {}).items()}
    cooldown_s = config.settings.alert_cooldown_minutes * 60

    quotes_map, tech_map, flow_map = {}, {}, {}
    if not skip_quotes:
        try:
            if live_fetcher is not None:
                quotes_map, tech_map, flow_map = live_fetcher(config)
            else:
                if ctx is None:
                    ctx = _open_quote_context()
                quotes_map, tech_map, flow_map = _fetch_longbridge_live(ctx, config)
        except Exception as exc:
            log.warning("行情采集失败，暂停价格提醒，继续处理新闻 %s", type(exc).__name__)

    verify_hk = os.environ.get("PRISM_WATCH_TENCENT_HK", "").strip() == "1" and not skip_quotes
    refs = quality.references(config.symbols) if verify_hk and quotes_map else {}
    # 网络采集完成后再判定时效，避免请求期间的新成交被当作未来行情。
    if now is None:
        now_dt = datetime.now(SHANGHAI)
        now_str = now_dt.strftime(quality.STAMP)
        now_ts = now_dt.timestamp()
    checks = {}
    risk_review = set()
    quotes_map = dict(quotes_map)
    for plan in config.stocks:
        sym = plan.symbol
        q = quotes_map.get(sym) or {}
        check = quality.assess(q, now_dt.replace(tzinfo=None, microsecond=0),
                               require_reference=verify_hk and sym.endswith(".HK"),
                               reference=refs.get(sym))
        checks[sym] = check
        if check["blocked"]:
            if (plan.stop_loss is not None and quality.positive(q.get("last_price"))
                    and q["last_price"] <= plan.stop_loss):
                risk_review.add(sym)
            quotes_map.pop(sym, None)
        else:
            quotes_map[sym] = dict(q, chg_pct=round((q["last_price"] / q["prev_close"] - 1) * 100, 2))

    resolved_closes = closes_path if closes_path is not None else (
        journal_path.parent / "watch_daily_closes.json" if journal_path is not None else None
    )
    if resolved_closes is not None and quotes_map:
        close_updates = _collect_daily_close_updates(
            config, quotes_map, ctx=ctx, closes_path=resolved_closes, now_str=now_str,
        )
        if close_updates:
            update_watch_daily_closes(close_updates, resolved_closes)

    batches = []

    def observe(channel, items, symbols):
        batches.append((channel, items, symbols, now.timestamp() if now else time.time()))

    if news_fetcher is not None:
        news_by_sym: dict[str, list[NewsItem]] = news_fetcher(config)
        if event_db is not None:
            observe("custom", [n for group in news_by_sym.values() for n in group], config.symbols)
    else:
        news_by_sym = collect_news(
            config.stocks,
            ctx=ctx,
            lookback_hours=config.settings.news_lookback_hours,
            max_per_symbol=config.settings.max_news_per_symbol,
            now=now_dt,
            observe=observe if event_db is not None else None,
        )

    archive = None
    if event_db is not None:
        from prism_trader.watch.events import archive_batches
        try:
            archive = archive_batches(event_db, batches, quotes_map)
        except (OSError, ValueError, sqlite3.Error) as exc:
            log.warning("事件采集库写入失败，盯盘继续：%s", type(exc).__name__)
            archive = {"error": type(exc).__name__}

    stock_cards: list[dict[str, Any]] = []
    all_news_flat: list[dict[str, Any]] = []
    active_alerts: list[AlertItem] = []
    new_push_alerts: list[AlertItem] = []

    for plan in config.stocks:
        q = quotes_map.get(plan.symbol) or {}
        t = tech_map.get(plan.symbol) or {}
        net_inflow = flow_map.get(plan.symbol)
        items = news_by_sym.get(plan.symbol) or []

        check = checks[plan.symbol]
        if check["blocked"]:
            t, net_inflow = {}, None
            zone_status = "无行情" if skip_quotes else "暂停价格提醒 · " + "、".join(check["reasons"])
            raw_price_alerts = []
            if plan.symbol in risk_review:
                raw_price_alerts.append(AlertItem(plan.symbol, "QUALITY_RISK", "紧急",
                    f"{zone_status}。未核实报价已触及止损位，请手动核对券商行情。", now_str))
        else:
            zone_status, raw_price_alerts = evaluate_plan_alerts(plan, q, t, now_str)
        price_alerts = coalesce_price_alerts(raw_price_alerts)
        active_alerts.extend(price_alerts)

        for a in price_alerts:
            ckey = f"{a.symbol}:{a.kind}"
            if now_ts - last_sent_map.get(ckey, 0.0) >= cooldown_s:
                new_push_alerts.append(a)
                last_sent_map[ckey] = now_ts

        # 检查新公告与新重要新闻（首次建库只推送最近 4 小时内的突发，避免刷屏）
        first_run_cut = (now_dt - timedelta(hours=4)).timestamp()
        sym_key = plan.symbol.upper()
        prior_norms = seen_norms_by_sym.setdefault(sym_key, [])
        for it in items:
            all_news_flat.append(it.to_dict())
            is_filing = it.category == "官方公告"
            norm_t = _norm_title(it.title)
            fp = news_fingerprint(plan.symbol, it.title)
            is_dup = (it.id in seen_news_ids) or (
                not is_filing and bool(norm_t) and any(titles_similar(norm_t, prev_n) for prev_n in prior_norms)
            )
            if is_dup:
                seen_news_ids.add(it.id)
                continue
            seen_news_ids.add(it.id)
            if norm_t and not is_filing:
                prior_norms.append(norm_t)
                seen_news_norms.append(fp)
            if is_first_run and it.published_ts < first_run_cut:
                continue
            is_flash = it.category == "7x24快讯"
            has_event_tag = bool(set(it.tags) & _HIGH_VALUE_EVENT_TAGS)
            should_push = (
                is_filing
                or (it.sentiment in config.settings.push_news_sentiment)
                or (is_flash and has_event_tag)
            )
            if should_push:
                na = AlertItem(
                    symbol=plan.symbol,
                    kind="NEW_FILING" if is_filing else "NEW_NEWS",
                    level="公告" if is_filing else ("快讯" if is_flash else f"{it.sentiment}新闻"),
                    message=f"【{it.source}】{it.title}",
                    triggered_at=it.published_at,
                    url=it.url,
                    news_id=it.id,
                )
                active_alerts.append(na)
                new_push_alerts.append(na)

        stock_cards.append({
            "symbol": plan.symbol,
            "name": plan.name,
            "market": plan.market,
            "currency": plan.currency,
            "lot_size": plan.lot_size,
            "zone_status": zone_status,
            "thesis": plan.thesis,
            "holding": _holding_metrics(plan, q.get("last_price")),
            "plan": {
                "buy_zone": list(plan.buy_zone) if plan.buy_zone else None,
                "breakout": plan.breakout,
                "take_profit": plan.take_profit,
                "stop_loss": plan.stop_loss,
                "intraday_move_pct": plan.intraday_move_pct,
                "max_notional": plan.max_notional,
                "holding_shares": plan.holding_shares,
                "avg_cost": plan.avg_cost,
            },
            **q,
            "quality": None if skip_quotes else check,
            "last_price": q.get("last_price"),
            "net_inflow": net_inflow,
            "technicals": t,
            "news_count": len(items),
            "filing_count": sum(1 for x in items if x.category == "官方公告"),
            "alerts": [a.to_dict() for a in price_alerts],
        })

    all_news_flat.sort(key=lambda x: x["published_ts"], reverse=True)

    forward_recorded = 0
    forward_error = None
    if journal_path is not None and new_push_alerts:
        from prism_trader.forward import record

        try:
            forward_recorded = record(journal_path.with_name("forward.sqlite"), new_push_alerts,
                                      stock_cards, now_dt if now else datetime.now(SHANGHAI))
        except (sqlite3.Error, OSError, ValueError) as exc:
            forward_error = type(exc).__name__
            log.warning("前瞻账本写入失败，继续发送风险提醒 %s", forward_error)

    notify_results: list[dict[str, Any]] = []
    if notify and new_push_alerts:
        title, md = format_alerts_markdown([a.to_dict() for a in new_push_alerts], stock_cards, now_str)
        send_fn = notifier or send_wechat
        res_list: list[NotifyResult] = send_fn(title, md)
        notify_results = [asdict(r) for r in res_list]

    # 仅保留最近 500 条已读新闻 ID 与归一化指纹，避免状态文件无限增长
    seen_list = list(seen_news_ids)[-500:]
    seen_norms_list = list(dict.fromkeys(seen_news_norms))[-500:]
    # 合并最近提醒历史（保留最新 40 条）
    prev_history = prev.get("alert_history") or []
    new_alert_dicts = [a.to_dict() for a in new_push_alerts]
    new_hist = new_alert_dicts + prev_history
    alert_history = new_hist[:40]

    journal_recorded = 0
    if journal_path is not None and new_alert_dicts:
        journal_recorded = append_watch_events(
            [a for a in new_alert_dicts if a["kind"] != "QUALITY_RISK"],
            stock_cards, all_news_flat, now_str, journal_path=journal_path,
        )

    snapshot = {
        "scan_at": now_str,
        "forward_recorded": forward_recorded,
        "forward_error": forward_error,
        "quality_blocked": [sym for sym, check in checks.items() if check["blocked"] and not skip_quotes],
        "config_file": str(config_path).replace("\\", "/"),
        "bar_period": config.settings.bar_period,
        "stocks": stock_cards,
        "news": all_news_flat[:60],
        "active_alerts": [a.to_dict() for a in active_alerts],
        "new_alerts": new_alert_dicts,
        "alert_history": alert_history,
        "journal_recorded": journal_recorded,
        **({"event_archive": archive} if archive is not None else {}),
        "notify_results": notify_results,
        "seen_news_ids": seen_list,
        "seen_news_norms": seen_norms_list,
        "last_alert_sent": last_sent_map,
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def load_watch_snapshot(
    *,
    config_path: Path = DEFAULT_WATCH_FILE,
    state_path: Path = DEFAULT_WATCH_STATE,
) -> dict[str, Any]:
    """给本地看板 /api/watch 只读读取最新盯盘快照；尚未扫描过时返回配置占位信息。"""
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            # 去掉内部去重字段，减少前端响应体积
            return {k: v for k, v in data.items() if k not in ("seen_news_ids", "seen_news_norms", "last_alert_sent")}
        except Exception as exc:  # noqa: BLE001
            return {"configured": False, "error": f"读取盯盘状态失败：{exc}", "stocks": [], "news": []}

    if not config_path.exists():
        return {"configured": False, "scan_at": None, "stocks": [], "news": [], "active_alerts": [], "alert_history": []}

    cfg = load_watch_config(config_path)
    return {
        "configured": True,
        "scan_at": None,
        "config_file": str(config_path).replace("\\", "/"),
        "bar_period": cfg.settings.bar_period,
        "stocks": [
            {
                "symbol": s.symbol, "name": s.name, "market": s.market, "currency": s.currency,
                "lot_size": s.lot_size, "zone_status": "尚未扫描", "thesis": s.thesis,
                "holding": _holding_metrics(s, None),
                "plan": {
                    "buy_zone": list(s.buy_zone) if s.buy_zone else None,
                    "breakout": s.breakout, "take_profit": s.take_profit, "stop_loss": s.stop_loss,
                    "intraday_move_pct": s.intraday_move_pct, "max_notional": s.max_notional,
                    "holding_shares": s.holding_shares, "avg_cost": s.avg_cost,
                },
                "last_price": None, "chg_pct": None, "net_inflow": None,
                "technicals": {}, "news_count": 0, "filing_count": 0, "alerts": [],
            }
            for s in cfg.stocks
        ],
        "news": [],
        "active_alerts": [],
        "alert_history": [],
    }


def format_brief_markdown(snapshot: dict[str, Any], *, max_news: int = 10) -> str:
    """将盯盘快照整理成适合 Muse 空间卡片或消息播报的精简 Markdown 简报。"""
    scan_at = snapshot.get("scan_at") or "尚未扫描"
    period = snapshot.get("bar_period") or "Min_15"
    lines = [f"## 短线盯盘简报（{scan_at} | {period}）", ""]

    new_alerts = snapshot.get("new_alerts") or []
    if new_alerts:
        lines.append(f"### 本轮新增提醒（{len(new_alerts)} 条）")
        for a in new_alerts:
            url_part = f" [原文]({a['url']})" if a.get("url") else ""
            lines.append(f"- [{a['level']}] {a['symbol']} {a['message']}{url_part}")
        lines.append("")

    lines.append("### 标的盘中状态")
    for s in snapshot.get("stocks") or []:
        px = s.get("last_price")
        chg = s.get("chg_pct")
        px_txt = f"{px:.2f} {s['currency']}（{chg:+.2f}%）" if (px is not None and chg is not None) else "未拉取实时价"
        tech = s.get("technicals") or {}
        rsi = f"RSI14={tech['rsi14']}" if tech.get("rsi14") is not None else "RSI14=--"
        vr = f"量比={tech['vol_ratio']}x" if tech.get("vol_ratio") is not None else "量比=--"
        flow = s.get("net_inflow")
        flow_txt = f"净流入={flow / 1e4:+,.0f}万" if flow is not None else "净流入=--"
        plan = s.get("plan") or {}
        bz = plan.get("buy_zone")
        bz_txt = f"{bz[0]}-{bz[1]}" if bz else "--"
        hold = s.get("holding")
        hold_part = ""
        if hold and hold.get("shares"):
            cost_txt = f"成本 {hold['avg_cost']:.2f}" if hold.get("avg_cost") is not None else "成本 --"
            if hold.get("unrealized_pnl") is not None and hold.get("unrealized_pnl_pct") is not None:
                pnl_txt = f" 浮盈亏 {hold['unrealized_pnl']:+,.2f} {s['currency']}（{hold['unrealized_pnl_pct']:+.2%}）"
            else:
                pnl_txt = ""
            hold_part = f" | 持仓 {hold['shares']} 股（{cost_txt}{pnl_txt}）"
        if s.get("quality"):
            px_txt += f" | 行情质量 {s['quality']['score']}/100"
        lines.append(
            f"- {s['symbol']} {s['name']} | {px_txt} | 状态：{s.get('zone_status', '--')}{hold_part} | "
            f"{tech.get('trend', '--')} {rsi} {vr} {flow_txt} | "
            f"低吸 {bz_txt} / 突破 {plan.get('breakout') or '--'} / 止盈 {plan.get('take_profit') or '--'} / 止损 {plan.get('stop_loss') or '--'}"
        )
    lines.append("")

    news = (snapshot.get("news") or [])[:max_news]
    lines.append(f"### 最新新闻与公告（展示前 {len(news)} 条，共 {len(snapshot.get('news') or [])} 条）")
    if not news:
        lines.append("- 暂无命中的最新新闻或公告。")
    else:
        for n in news:
            tags = " ".join(f"#{t}" for t in (n.get("tags") or []))
            url_part = f" [链接]({n['url']})" if n.get("url") else ""
            lines.append(
                f"- [{n['published_at']}] {n['symbol']}（{n['category']}|{n['sentiment']}|{n['source']}）"
                f"{n['title']} {tags}{url_part}".rstrip()
            )
    return "\n".join(lines)


def run_doctor(
    *,
    config_path: Path = DEFAULT_WATCH_FILE,
    env_file: Path = Path(".env"),
    check_network: bool = False,
) -> dict[str, Any]:
    """检查运行环境、配置、长桥凭证就绪状态（绝不输出密钥明文）以及可选联网探测。"""
    load_env_file(env_file)
    report: dict[str, Any] = {
        "checked_at": datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S"),
        "python_version": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 12),
        "config_path": str(config_path).replace("\\", "/"),
        "env_file": str(env_file).replace("\\", "/"),
        "env_file_exists": env_file.exists(),
    }

    try:
        cfg = load_watch_config(config_path)
        report["config_ok"] = True
        report["symbols"] = cfg.symbols
        report["bar_period"] = cfg.settings.bar_period
    except Exception as exc:  # noqa: BLE001
        cfg = None
        report["config_ok"] = False
        report["config_error"] = f"{type(exc).__name__}: {exc}"
        report["symbols"] = []

    try:
        import longbridge  # noqa: F401

        report["longbridge_sdk_installed"] = True
    except Exception:  # noqa: BLE001
        report["longbridge_sdk_installed"] = False

    lb_keys = ("LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN")
    lb_present = {k: bool(os.environ.get(k, "").strip()) for k in lb_keys}
    report["longbridge_credentials_configured"] = all(lb_present.values())
    report["longbridge_env_status"] = lb_present
    report["quote_transport"] = resolve_quote_transport()
    report["news_proxy"] = resolve_news_proxy_modes()
    report["notify_channels"] = configured_channels()

    if check_network and cfg is not None:
        from prism_trader.watch.news import (
            _direct_get,
            _proxy_get,
            fetch_eastmoney_724,
            fetch_eastmoney_search,
            fetch_google_news,
            fetch_wscn_724,
        )

        def _probe_news(fn, getter) -> dict[str, Any]:
            err: list[str] = []
            sizes: list[int] = []

            def tracked(url: str) -> str:
                try:
                    text = getter(url)
                    sizes.append(len(text.encode("utf-8", errors="ignore")))
                    return text
                except Exception as exc:  # noqa: BLE001
                    err.append(f"{type(exc).__name__}: {exc}")
                    raise

            t0 = time.monotonic()
            cnt = fn(tracked)
            ms = round((time.monotonic() - t0) * 1000)
            if err:
                return {"ok": False, "error": err[0], "latency_ms": ms}
            return {"ok": True, "bytes": sum(sizes), "matched_items": cnt, "latency_ms": ms}

        probes: dict[str, dict[str, Any]] = {}
        sample_plan = cfg.stocks[0]
        checks = [
            ("eastmoney_724", lambda g: len(fetch_eastmoney_724(cfg.stocks, get=g)), _direct_get),
            ("wscn_724", lambda g: len(fetch_wscn_724(cfg.stocks, get=g)), _direct_get),
            (
                "eastmoney_search",
                lambda g: len(fetch_eastmoney_search(sample_plan, get=g)),
                lambda u: _direct_get(u, referer="https://so.eastmoney.com/"),
            ),
            ("google_news_rss", lambda g: len(fetch_google_news(sample_plan, get=g)), _proxy_get),
        ]
        for name, fn, getter in checks:
            probes[name] = _probe_news(fn, getter)

        if report["longbridge_sdk_installed"] and report["longbridge_credentials_configured"]:
            t0 = time.monotonic()
            try:
                qctx = _open_quote_context()
                quotes = qctx.quote(cfg.symbols[:1])
                probes["longbridge_quote"] = {
                    "ok": True,
                    "returned": len(quotes),
                    "latency_ms": round((time.monotonic() - t0) * 1000),
                }
            except Exception as exc:  # noqa: BLE001
                probes["longbridge_quote"] = {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "latency_ms": round((time.monotonic() - t0) * 1000),
                }
        else:
            probes["longbridge_quote"] = {"ok": False, "skipped": True, "reason": "SDK 未安装或未配置长桥凭证"}
        report["network_probes"] = probes

    return report


def plan_manual_order(
    symbol: str,
    side: str,
    *,
    notional: float | None = None,
    quantity: int | None = None,
    broker_name: str = "local",
    execute: bool = False,
    config_path: Path = DEFAULT_WATCH_FILE,
    state_path: Path = DEFAULT_WATCH_STATE,
    risk_file: Path | None = None,
    paper_dir: Path | None = None,
) -> dict[str, Any]:
    """人工短线计划下单预演 / 确认执行（强制过硬风控、整手校验与审计日志，不自动盲买）。"""
    from prism_trader.paper.broker import LocalPaperBroker, LongbridgePaperBroker
    from prism_trader.paper.risk import (
        DEFAULT_PAPER_DIR,
        DEFAULT_RISK_FILE,
        AuditLog,
        KillSwitch,
        OrderIntent,
        load_risk_config,
    )

    risk_file = risk_file or DEFAULT_RISK_FILE
    paper_dir = paper_dir or DEFAULT_PAPER_DIR

    cfg = load_watch_config(config_path)
    plan = cfg.by_symbol(symbol)
    side_u = side.strip().upper()
    if side_u not in ("BUY", "SELL"):
        raise ValueError(f"side 只能是 BUY 或 SELL，收到 {side!r}")

    snap = load_watch_snapshot(config_path=config_path, state_path=state_path)
    card = next((s for s in snap.get("stocks", []) if s["symbol"] == plan.symbol), None)
    px = card.get("last_price") if card else None
    if px is None or px <= 0:
        raise RuntimeError(f"没有 {plan.symbol} 的最新价格，请先运行 `prism-trader watch --once`")

    risk_cfg = load_risk_config(risk_file)
    audit = AuditLog(paper_dir / "audit.jsonl")
    ks = KillSwitch(paper_dir / "kill_switch.json", audit=audit)
    broker = (
        LocalPaperBroker(paper_dir / "local_account.json", risk_cfg)
        if broker_name == "local"
        else LongbridgePaperBroker(paper_dir / "longbridge_peaks.json", limit_buffer=risk_cfg.longbridge_limit_buffer)
    )
    account = broker.snapshot({plan.symbol: px}, persist_peaks=False)
    cur_pos = account.positions.get(plan.symbol)
    cur_qty = cur_pos.quantity if cur_pos else 0

    lot = plan.lot_size
    if quantity is not None:
        qty = (int(quantity) // lot) * lot
    elif side_u == "SELL":
        qty = cur_qty
    else:
        budget = min(float(notional or plan.max_notional), plan.max_notional)
        qty = int(budget // (px * lot)) * lot

    reasons: list[str] = []
    if qty <= 0:
        reasons.append(f"可下单股数为 0（参考价 {px:.2f}，每手 {lot} 股，当前持仓 {cur_qty} 股）")
    ks_state = ks.status()
    if ks_state["active"]:
        if ks_state["mode"] == "halt" or (ks_state["mode"] == "close_only" and side_u == "BUY"):
            reasons.append(f"全局熔断已激活（{ks_state['mode']}）：{ks_state['reason']}")
    order_val = qty * px
    max_ord = risk_cfg.max_order_notional.get(plan.market, 0.0)
    if max_ord and order_val > max_ord:
        reasons.append(f"单笔金额 {order_val:,.0f} 超过风控上限 {max_ord:,.0f} {plan.currency}")
    if side_u == "BUY":
        free_cash = account.cash.get(plan.market, 0.0)
        if order_val * (1.0 + risk_cfg.fee_rate.get(plan.market, 0.0015)) > free_cash:
            reasons.append(f"可用资金不足（需约 {order_val:,.0f}，可用 {free_cash:,.0f} {plan.currency}）")
    elif qty > cur_qty:
        reasons.append(f"卖出股数 {qty} 超过当前持仓 {cur_qty}")

    today_str = datetime.now(SHANGHAI).date().isoformat()
    intent = OrderIntent(
        hypothesis_id="WATCH_MANUAL",
        symbol=plan.symbol,
        market=plan.market,
        currency=plan.currency,
        side=side_u,
        quantity=qty,
        target_quantity=(cur_qty + qty) if side_u == "BUY" else max(0, cur_qty - qty),
        current_quantity=cur_qty,
        ref_price=px,
        lot_size=lot,
        trade_date=today_str,
        reason=f"人工短线计划确认单（{plan.name}，参考价 {px:.2f}）",
    )

    approved = not reasons
    receipt_dict = None
    if execute and approved:
        receipt = broker.submit_order(intent)
        receipt_dict = asdict(receipt)
        audit.append("watch_manual_order", **{**intent.to_dict(), **receipt_dict, "broker": broker.mode_label})
    else:
        audit.append("watch_manual_preview", broker=broker.mode_label, approved=approved,
                     reasons=reasons, **intent.to_dict())

    return {
        "symbol": plan.symbol,
        "name": plan.name,
        "side": side_u,
        "quantity": qty,
        "lot_size": lot,
        "ref_price": px,
        "notional": round(order_val, 2),
        "currency": plan.currency,
        "broker": broker.mode_label,
        "approved": approved,
        "reasons": reasons,
        "executed": bool(execute and approved),
        "receipt": receipt_dict,
    }
