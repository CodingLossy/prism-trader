"""读取并校验短线个股盯盘配置（config/watch.toml）。"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

DEFAULT_WATCH_FILE = Path("config/watch.toml")
DEFAULT_WATCH_STATE = Path("data/watch_state.json")

ALLOWED_PERIODS = ("Min_1", "Min_5", "Min_15", "Min_30", "Min_60")
_MARKET_CURRENCIES = {"US": "USD", "HK": "HKD"}


def _parse_symbol(symbol: str) -> tuple[str, str, str]:
    """校验 ``<ticker>.<market>`` 并返回 ``(ticker, market_code, currency)``（零第三方依赖）。"""
    ticker, sep, suffix = symbol.strip().rpartition(".")
    code = suffix.upper()
    if not sep or not ticker:
        raise ValueError(f"股票代码格式应为 <ticker>.<market>，收到: {symbol!r}")
    currency = _MARKET_CURRENCIES.get(code)
    if currency is None:
        raise ValueError(f"暂不支持的市场 {suffix!r}（目前只支持 US、HK）: {symbol!r}")
    return ticker.upper(), code, currency


@dataclass(frozen=True)
class MonitorSettings:
    bar_period: str = "Min_15"
    bar_count: int = 40
    alert_cooldown_minutes: int = 30
    news_lookback_hours: int = 72
    max_news_per_symbol: int = 15
    push_news_sentiment: tuple[str, ...] = ("利好", "利空")


@dataclass(frozen=True)
class StockPlan:
    symbol: str
    name: str
    lot_size: int
    search_keywords: tuple[str, ...]
    match_keywords: tuple[str, ...]
    buy_zone: tuple[float, float] | None = None
    breakout: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    intraday_move_pct: float = 5.0
    max_notional: float = 50_000.0
    thesis: str = ""
    holding_shares: int = 0
    avg_cost: float | None = None

    @property
    def market(self) -> str:
        return _parse_symbol(self.symbol)[1]

    @property
    def currency(self) -> str:
        return _parse_symbol(self.symbol)[2]


@dataclass(frozen=True)
class WatchConfig:
    settings: MonitorSettings = field(default_factory=MonitorSettings)
    stocks: tuple[StockPlan, ...] = ()

    @property
    def symbols(self) -> list[str]:
        return [s.symbol for s in self.stocks]

    def by_symbol(self, symbol: str) -> StockPlan:
        norm = symbol.strip().upper()
        for s in self.stocks:
            if s.symbol.upper() == norm:
                return s
        raise KeyError(f"watch.toml 中没有配置标的 {symbol!r}，当前已配置: {', '.join(self.symbols)}")


def _opt_float(val) -> float | None:
    if val is None or val == "":
        return None
    f = float(val)
    if f <= 0:
        raise ValueError(f"价位必须大于 0，收到 {val!r}")
    return f


def load_watch_config(path: Path = DEFAULT_WATCH_FILE) -> WatchConfig:
    if not path.exists():
        raise FileNotFoundError(f"短线盯盘配置文件不存在：{path}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    m = raw.get("monitor") or {}
    period = str(m.get("bar_period", "Min_15"))
    if period not in ALLOWED_PERIODS:
        raise ValueError(f"bar_period 只能是 {ALLOWED_PERIODS}，收到 {period!r}")
    settings = MonitorSettings(
        bar_period=period,
        bar_count=max(20, int(m.get("bar_count", 40))),
        alert_cooldown_minutes=max(1, int(m.get("alert_cooldown_minutes", 30))),
        news_lookback_hours=max(1, int(m.get("news_lookback_hours", 72))),
        max_news_per_symbol=max(1, int(m.get("max_news_per_symbol", 15))),
        push_news_sentiment=tuple(str(x) for x in m.get("push_news_sentiment", ["利好", "利空"])),
    )

    stocks: list[StockPlan] = []
    seen: set[str] = set()
    for item in raw.get("stocks") or []:
        sym = str(item["symbol"]).strip().upper()
        _parse_symbol(sym)  # 校验格式与支持市场
        if sym in seen:
            raise ValueError(f"watch.toml 中存在重复标的 {sym}")
        seen.add(sym)

        bz_raw = item.get("buy_zone")
        buy_zone: tuple[float, float] | None = None
        if bz_raw is not None:
            if not isinstance(bz_raw, list) or len(bz_raw) != 2:
                raise ValueError(f"{sym}: buy_zone 必须是 [下沿, 上沿]")
            lo, hi = float(bz_raw[0]), float(bz_raw[1])
            if lo <= 0 or hi < lo:
                raise ValueError(f"{sym}: buy_zone 无效 {bz_raw}")
            buy_zone = (lo, hi)

        name = str(item.get("name") or sym)
        search_kw = tuple(str(k).strip() for k in item.get("search_keywords", [name]) if str(k).strip())
        match_kw = tuple(str(k).strip() for k in item.get("match_keywords", [name, sym.split(".")[0]]) if str(k).strip())

        raw_shares = item.get("holding_shares", 0)
        holding_shares = int(raw_shares) if raw_shares not in (None, "") else 0
        if holding_shares < 0:
            raise ValueError(f"{sym}: holding_shares 不能为负数，收到 {raw_shares!r}")
        avg_cost = _opt_float(item.get("avg_cost"))

        stocks.append(StockPlan(
            symbol=sym,
            name=name,
            lot_size=max(1, int(item.get("lot_size", 100 if sym.endswith(".HK") else 1))),
            search_keywords=search_kw or (name,),
            match_keywords=match_kw or (name,),
            buy_zone=buy_zone,
            breakout=_opt_float(item.get("breakout")),
            take_profit=_opt_float(item.get("take_profit")),
            stop_loss=_opt_float(item.get("stop_loss")),
            intraday_move_pct=max(0.5, float(item.get("intraday_move_pct", 5.0))),
            max_notional=max(1000.0, float(item.get("max_notional", 50_000.0))),
            thesis=str(item.get("thesis", "")).strip(),
            holding_shares=holding_shares,
            avg_cost=avg_cost,
        ))

    if not stocks:
        raise ValueError(f"{path} 中至少需要配置一只 [[stocks]] 标的")
    return WatchConfig(settings=settings, stocks=tuple(stocks))


def _toml_str(val: str) -> str:
    return json.dumps(str(val), ensure_ascii=False)


def _toml_list_str(vals: tuple[str, ...]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in vals) + "]"


def _fmt_num(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{float(val):g}"


def dump_watch_config(config: WatchConfig) -> str:
    """将 WatchConfig 序列化为结构规范、可读性好的 TOML 文本。"""
    s = config.settings
    lines = [
        "# 个股短线交易计划与实时新闻盯盘配置（prism-trader watch）",
        "# 可直接编辑本文件，或通过 `python -m prism_trader.watch plan-set / plan-rm` 安全修改。",
        "",
        "[monitor]",
        f"bar_period = {_toml_str(s.bar_period)}",
        f"bar_count = {s.bar_count}",
        f"alert_cooldown_minutes = {s.alert_cooldown_minutes}",
        f"news_lookback_hours = {s.news_lookback_hours}",
        f"max_news_per_symbol = {s.max_news_per_symbol}",
        f"push_news_sentiment = {_toml_list_str(s.push_news_sentiment)}",
    ]
    for st in config.stocks:
        lines.extend([
            "",
            "[[stocks]]",
            f"symbol = {_toml_str(st.symbol)}",
            f"name = {_toml_str(st.name)}",
            f"lot_size = {st.lot_size}",
            f"search_keywords = {_toml_list_str(st.search_keywords)}",
            f"match_keywords = {_toml_list_str(st.match_keywords)}",
        ])
        if st.buy_zone is not None:
            lines.append(f"buy_zone = [{_fmt_num(st.buy_zone[0])}, {_fmt_num(st.buy_zone[1])}]")
        if st.breakout is not None:
            lines.append(f"breakout = {_fmt_num(st.breakout)}")
        if st.take_profit is not None:
            lines.append(f"take_profit = {_fmt_num(st.take_profit)}")
        if st.stop_loss is not None:
            lines.append(f"stop_loss = {_fmt_num(st.stop_loss)}")
        lines.append(f"intraday_move_pct = {_fmt_num(st.intraday_move_pct)}")
        lines.append(f"max_notional = {_fmt_num(st.max_notional)}")
        if st.holding_shares > 0:
            lines.append(f"holding_shares = {st.holding_shares}")
        if st.avg_cost is not None:
            lines.append(f"avg_cost = {_fmt_num(st.avg_cost)}")
        if st.thesis:
            lines.append(f"thesis = {_toml_str(st.thesis)}")
    lines.append("")
    return "\n".join(lines)


def save_watch_config(config: WatchConfig, path: Path = DEFAULT_WATCH_FILE) -> WatchConfig:
    """先校验序列化后的 TOML 可被完整解析，再原子替换写盘，避免写坏配置文件。"""
    text = dump_watch_config(config)
    # 写入前先在内存中做往返校验
    tomllib.loads(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    validated = load_watch_config(tmp)
    tmp.replace(path)
    return validated


def upsert_stock_plan(
    path: Path,
    symbol: str,
    *,
    name: str | None = None,
    lot_size: int | None = None,
    buy_zone: tuple[float, float] | None = None,
    clear_buy_zone: bool = False,
    breakout: float | None = None,
    clear_breakout: bool = False,
    take_profit: float | None = None,
    clear_take_profit: bool = False,
    stop_loss: float | None = None,
    clear_stop_loss: bool = False,
    intraday_move_pct: float | None = None,
    max_notional: float | None = None,
    thesis: str | None = None,
    search_keywords: tuple[str, ...] | None = None,
    match_keywords: tuple[str, ...] | None = None,
    holding_shares: int | None = None,
    avg_cost: float | None = None,
    clear_holding: bool = False,
) -> tuple[WatchConfig, StockPlan, bool]:
    """安全更新已有标的或新增一只短线计划标的，返回 ``(新配置, 目标计划, 是否新增)``。"""
    ticker, market, _ = _parse_symbol(symbol)
    norm_sym = f"{ticker}.{market}"
    if holding_shares is not None and int(holding_shares) < 0:
        raise ValueError(f"holding_shares 不能为负数，收到 {holding_shares!r}")
    norm_avg_cost = _opt_float(avg_cost) if avg_cost is not None else None
    cfg = load_watch_config(path)

    existing_idx = next((i for i, s in enumerate(cfg.stocks) if s.symbol.upper() == norm_sym), None)
    if existing_idx is not None:
        cur = cfg.stocks[existing_idx]
        if clear_holding:
            new_shares, new_cost = 0, None
        else:
            new_shares = int(holding_shares) if holding_shares is not None else cur.holding_shares
            if holding_shares is not None and int(holding_shares) == 0 and avg_cost is None:
                new_cost = None
            else:
                new_cost = norm_avg_cost if avg_cost is not None else cur.avg_cost
        updated = replace(
            cur,
            name=name.strip() if (name is not None and name.strip()) else cur.name,
            lot_size=max(1, int(lot_size)) if lot_size is not None else cur.lot_size,
            buy_zone=None if clear_buy_zone else (buy_zone if buy_zone is not None else cur.buy_zone),
            breakout=None if clear_breakout else (_opt_float(breakout) if breakout is not None else cur.breakout),
            take_profit=None if clear_take_profit else (_opt_float(take_profit) if take_profit is not None else cur.take_profit),
            stop_loss=None if clear_stop_loss else (_opt_float(stop_loss) if stop_loss is not None else cur.stop_loss),
            intraday_move_pct=max(0.5, float(intraday_move_pct)) if intraday_move_pct is not None else cur.intraday_move_pct,
            max_notional=max(1000.0, float(max_notional)) if max_notional is not None else cur.max_notional,
            thesis=thesis.strip() if thesis is not None else cur.thesis,
            search_keywords=search_keywords if search_keywords else cur.search_keywords,
            match_keywords=match_keywords if match_keywords else cur.match_keywords,
            holding_shares=new_shares,
            avg_cost=new_cost,
        )
        new_stocks = list(cfg.stocks)
        new_stocks[existing_idx] = updated
        created = False
    else:
        disp_name = (name or "").strip() or ticker
        default_lot = 100 if market == "HK" else 1
        default_match = tuple(dict.fromkeys([disp_name, ticker.zfill(5) if market == "HK" and ticker.isdigit() else ticker]))
        new_shares = 0 if clear_holding else (int(holding_shares) if holding_shares is not None else 0)
        new_cost = None if (clear_holding or (new_shares == 0 and avg_cost is None)) else norm_avg_cost
        updated = StockPlan(
            symbol=norm_sym,
            name=disp_name,
            lot_size=max(1, int(lot_size)) if lot_size is not None else default_lot,
            search_keywords=search_keywords if search_keywords else (disp_name,),
            match_keywords=match_keywords if match_keywords else default_match,
            buy_zone=None if clear_buy_zone else buy_zone,
            breakout=None if clear_breakout else _opt_float(breakout),
            take_profit=None if clear_take_profit else _opt_float(take_profit),
            stop_loss=None if clear_stop_loss else _opt_float(stop_loss),
            intraday_move_pct=max(0.5, float(intraday_move_pct)) if intraday_move_pct is not None else 5.0,
            max_notional=max(1000.0, float(max_notional)) if max_notional is not None else 50_000.0,
            thesis=(thesis or "").strip(),
            holding_shares=new_shares,
            avg_cost=new_cost,
        )
        new_stocks = [*cfg.stocks, updated]
        created = True

    saved = save_watch_config(WatchConfig(settings=cfg.settings, stocks=tuple(new_stocks)), path)
    return saved, saved.by_symbol(norm_sym), created


def remove_stock_plan(path: Path, symbol: str) -> WatchConfig:
    """从配置中删除一只短线标的（至少保留 1 只标的）。"""
    ticker, market, _ = _parse_symbol(symbol)
    norm_sym = f"{ticker}.{market}"
    cfg = load_watch_config(path)
    remaining = tuple(s for s in cfg.stocks if s.symbol.upper() != norm_sym)
    if len(remaining) == len(cfg.stocks):
        raise KeyError(f"watch.toml 中没有配置标的 {norm_sym}")
    if not remaining:
        raise ValueError("watch.toml 中至少需要保留一只标的，无法删除最后一只")
    return save_watch_config(WatchConfig(settings=cfg.settings, stocks=remaining), path)
