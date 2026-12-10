"""回测运行器：从本地行情库读数据，跑 NautilusTrader 回测，输出可读的报告。

美股和港股分成两个虚拟交易所（venue），各自一个现金账户（不能做空、不能加杠杆）：
- US 账户用美元
- HK 账户用港币

两个账户的收益分开算，不做汇率换算，避免把汇率波动混进策略收益里。
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.objects import Money

from prism_trader.backtest.nautilus_bridge import CURRENCIES, daily_bar_type, make_equity, to_market_data, venue_for
from prism_trader.backtest.strategies.ma_cross import MaCross, MaCrossConfig
from prism_trader.data.store import BarStore
from prism_trader.markets import MARKETS, split_symbol
from prism_trader.pools import Pool

log = logging.getLogger(__name__)


@dataclass
class BacktestParams:
    pool: str
    start: date | None = None
    end: date | None = None
    adjust: str = "forward"
    as_of: str | None = None  # 只用这个时刻（UTC）之前入库的数据，复现历史研究用
    fast_period: int = 20
    slow_period: int = 60
    # 每个市场的起始资金（该市场货币）
    starting_cash: dict[str, int] = field(default_factory=lambda: {"US": 100_000, "HK": 800_000})
    # 单只股票的开仓金额。不填则把该市场的资金平均分给池子里每只股票，
    # 这样全部持仓时就是满仓等权，和"等权买入持有"基准可以公平比较
    trade_notional: dict[str, int] | None = None
    # 交易成本（占成交金额的比例，买卖都收）。港股含 0.1% 印花税，所以更高
    fee_rate: dict[str, str] = field(default_factory=lambda: {"US": "0.0005", "HK": "0.0013"})


@dataclass
class MarketResult:
    market: str
    currency: str
    starting_cash: float
    final_equity: float
    total_return: float
    max_drawdown: float
    trades: int
    fees: float
    buy_and_hold_return: float  # 同一股票池等权买入持有，作为基准
    account_cash: float  # 回测结束时 Nautilus 账户里的现金（持仓已全部平掉），用于核对

    def line(self) -> str:
        beat = "跑赢" if self.total_return > self.buy_and_hold_return else "跑输"
        return (
            f"[{self.market}] 收益 {self.total_return:+.2%} | 最大回撤 {self.max_drawdown:.2%} | "
            f"成交 {self.trades} 笔 | 手续费 {self.fees:,.0f} {self.currency} | "
            f"等权买入持有 {self.buy_and_hold_return:+.2%}（{beat}）"
        )


@dataclass
class BacktestResult:
    params: BacktestParams
    data_sources: list[str]
    first_bar: str
    last_bar: str
    markets: list[MarketResult]
    fills: pd.DataFrame
    equity_curves: dict[str, pd.Series]

    def summary(self) -> str:
        lines = [
            f"股票池 {self.params.pool} | 数据 {self.first_bar} ~ {self.last_bar} | "
            f"复权 {self.params.adjust} | 均线 {self.params.fast_period}/{self.params.slow_period}",
        ]
        if "demo" in self.data_sources:
            lines.append("⚠ 使用了合成的演示数据，结果没有任何参考价值，只用于验证流程")
        lines += [m.line() for m in self.markets]
        return "\n".join(lines)


def run_backtest(store: BarStore, pool: Pool, params: BacktestParams, log_level: str = "ERROR") -> BacktestResult:
    as_of = pd.Timestamp(params.as_of, tz="UTC") if params.as_of else None
    data = store.load(pool.symbols, adjust=params.adjust, start=params.start, end=params.end, as_of=as_of)
    missing = [s for s, df in data.items() if df.empty]
    if missing:
        raise RuntimeError(f"本地库里没有这些股票的数据，请先拉取: {', '.join(missing)}")

    stored_lots = store.lot_sizes(pool.symbols)
    sources = store.con.execute(
        "SELECT DISTINCT source FROM daily_bars WHERE symbol IN (SELECT unnest(?::VARCHAR[]))",
        [pool.symbols],
    ).fetchall()

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("PRISM-001"),
        logging=LoggingConfig(log_level=log_level),
    ))

    markets_used = sorted({split_symbol(s)[1].code for s in pool.symbols})
    for code in markets_used:
        market = MARKETS[code]
        engine.add_venue(
            venue=venue_for(f"X.{code}"),
            oms_type=OmsType.NETTING,
            account_type=AccountType.CASH,
            base_currency=None,
            starting_balances=[Money(params.starting_cash[code], CURRENCIES[market.currency])],
        )

    per_market = {c: sum(1 for s in pool.symbols if split_symbol(s)[1].code == c) for c in markets_used}
    notional = params.trade_notional or {
        c: int(params.starting_cash[c] * 0.98 / per_market[c]) for c in markets_used  # 留 2% 付手续费
    }

    instruments = {}
    for symbol in pool.symbols:
        _, market = split_symbol(symbol)
        lot = stored_lots.get(symbol, pool.lot_size(symbol))
        inst = make_equity(symbol, lot, Decimal(params.fee_rate[market.code]))
        instruments[symbol] = inst
        engine.add_instrument(inst)
        engine.add_data(to_market_data(symbol, inst, data[symbol]))
        engine.add_strategy(MaCross(MaCrossConfig(
            order_id_tag=str(len(instruments)),
            instrument_id=inst.id,
            bar_type=daily_bar_type(inst),
            fast_period=params.fast_period,
            slow_period=params.slow_period,
            trade_notional=Decimal(notional[market.code]),
        )))

    engine.run()
    fills = engine.trader.generate_order_fills_report()
    final_cash = {}
    for code in markets_used:
        account = engine.portfolio.account(venue_for(f"X.{code}"))
        final_cash[code] = float(account.balance_total(CURRENCIES[MARKETS[code].currency]).as_double())
    engine.dispose()

    closes = pd.DataFrame({s: df["close"] for s, df in data.items()})
    first = min(df.index.min() for df in data.values())
    last = max(df.index.max() for df in data.values())

    curves, results = {}, []
    for code in markets_used:
        market = MARKETS[code]
        syms = [s for s in pool.symbols if split_symbol(s)[1].code == code]
        curve, n_trades, fees = _equity_curve(
            fills, closes[syms].dropna(how="all"), instruments, params.starting_cash[code]
        )
        curves[code] = curve
        # 自检：回测结束时所有持仓都已平掉，所以我们重算的权益应该等于 Nautilus 账户里的现金
        gap = abs(curve.iloc[-1] - final_cash[code]) / params.starting_cash[code]
        if gap > 0.005:
            log.warning("[%s] 重算的权益 %.2f 与账户现金 %.2f 不一致，权益曲线可能有误",
                        code, curve.iloc[-1], final_cash[code])
        results.append(MarketResult(
            market=code,
            currency=market.currency,
            starting_cash=params.starting_cash[code],
            final_equity=float(curve.iloc[-1]),
            total_return=float(curve.iloc[-1] / params.starting_cash[code] - 1),
            max_drawdown=float((curve / curve.cummax() - 1).min()),
            trades=n_trades,
            fees=fees,
            buy_and_hold_return=_buy_and_hold(closes[syms]),
            account_cash=final_cash[code],
        ))

    return BacktestResult(
        params=params,
        data_sources=[s for (s,) in sources],
        first_bar=str(first.date()),
        last_bar=str(last.date()),
        markets=results,
        fills=fills,
        equity_curves=curves,
    )


def _equity_curve(
    fills: pd.DataFrame, closes: pd.DataFrame, instruments: dict, starting_cash: float
) -> tuple[pd.Series, int, float]:
    """按每日收盘价给持仓估值：权益 = 现金 + 持仓市值。

    自己从成交记录重算，而不是用 Nautilus 的现金账户余额，
    因为现金账户余额不包含持仓的市值。
    """
    id_to_symbol = {str(inst.id): s for s, inst in instruments.items()}
    cash = pd.Series(0.0, index=closes.index)
    holdings = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    n_trades, total_fees = 0, 0.0

    if not fills.empty:
        for _, f in fills.iterrows():
            symbol = id_to_symbol.get(str(f["instrument_id"]))
            if symbol not in closes.columns:
                continue
            qty = float(f["filled_qty"])
            px = float(f["avg_px"])
            fee = _parse_commission(f.get("commissions"))
            sign = 1.0 if str(f["side"]).upper() == "BUY" else -1.0
            ts = pd.Timestamp(f["ts_last"], tz="UTC") if not isinstance(f["ts_last"], pd.Timestamp) else f["ts_last"]
            after = closes.index >= ts
            cash[after] -= sign * qty * px + fee
            holdings.loc[after, symbol] += sign * qty
            n_trades += 1
            total_fees += fee

    market_value = (holdings * closes.ffill().fillna(0.0)).sum(axis=1)
    return starting_cash + cash + market_value, n_trades, total_fees


def _parse_commission(value) -> float:
    """Nautilus 的手续费字段形如 ['12.34 USD']。"""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return 0.0
    items = value if isinstance(value, (list, tuple)) else [value]
    total = 0.0
    for item in items:
        text = str(item).strip("[]' ")
        if text:
            total += float(text.split()[0])
    return total


def _buy_and_hold(closes: pd.DataFrame) -> float:
    """等权买入持有：每只股票从它第一天到最后一天的收益，取平均。"""
    rets = []
    for col in closes:
        s = closes[col].dropna()
        if len(s) > 1:
            rets.append(s.iloc[-1] / s.iloc[0] - 1)
    return float(np.mean(rets)) if rets else 0.0


def record_run(result: BacktestResult, path: Path = Path("results/runs.jsonl")) -> None:
    """把每次回测的参数和结果追加到运行记录里。

    PrismQuant 思路里的"不删失败记录"：好的坏的都留下，
    回头才能知道自己一共试了多少次，避免只记住碰巧好看的那次。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "run_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "git_commit": _git_commit(),
        "params": asdict(result.params),
        "data_sources": result.data_sources,
        "data_range": [result.first_bar, result.last_bar],
        "markets": [asdict(m) for m in result.markets],
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _git_commit() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None
