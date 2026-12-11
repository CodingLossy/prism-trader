"""读取并校验短线个股盯盘配置（config/watch.toml）。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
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
        ))

    if not stocks:
        raise ValueError(f"{path} 中至少需要配置一只 [[stocks]] 标的")
    return WatchConfig(settings=settings, stocks=tuple(stocks))
