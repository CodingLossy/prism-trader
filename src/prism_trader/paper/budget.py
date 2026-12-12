"""模拟盘买入风险预算。以信号日收盘估算，不发送止损委托。"""
import math
import statistics

from prism_trader.markets import round_to_tick, split_symbol


def _history(symbol, bars, now, max_age):
    df = bars.get(symbol)
    if df is None or len(df) < 61:
        raise ValueError(f"{symbol} 不足 61 根日线")
    df = df.iloc[-61:]
    market = split_symbol(symbol)[1]
    days = df.index.tz_convert(market.tz).date.tolist()
    if days != sorted(set(days)) or df.index[-1] > now:
        raise ValueError(f"{symbol} 日线时间异常")
    if (now.tz_convert(market.tz).date() - days[-1]).days > max_age:
        raise ValueError(f"{symbol} 日线已过期")
    rows = df[["high", "low", "close", "volume"]].to_numpy(dtype=float).tolist()
    if any(not all(math.isfinite(x) and x > 0 for x in row) or not row[1] <= row[2] <= row[0]
           for row in rows):
        raise ValueError(f"{symbol} 价格或成交量无效")
    returns = [b[2]/a[2] - 1 for a, b in zip(rows, rows[1:])]
    ranges = [max(high, prev[2]) - min(low, prev[2])
              for prev, (high, low, _, _) in zip(rows[-15:-1], rows[-14:])]
    return days, returns, statistics.mean(ranges), rows[-1][2]


def estimate(symbol, lot, bars, now, config, *, equity, cash, drawdown, holdings):
    """同一市场的持仓含本轮已批准买入，不提前扣除未成交的卖出。"""
    market = split_symbol(symbol)[1]
    code = market.code
    policy = config.budget
    fee = config.fee_rate[code]
    if (not all(math.isfinite(v) for v in (equity, cash, drawdown, fee, config.max_position_weight,
                                           config.max_order_notional[code], config.max_drawdown_halt))
            or equity <= 0 or cash < 0 or lot <= 0 or fee < 0 or not -1 <= drawdown <= 0
            or not -1 <= config.max_drawdown_halt < 0):
        raise ValueError("账户、费率或风控配置无效")
    days, returns, atr, price = _history(symbol, bars, now, config.max_data_age_days)
    stop = round_to_tick(price - policy.atr_multiple * atr, market, up=False)
    if atr <= 0 or not 0 < stop < price:
        raise ValueError("ATR 止损距离无效")
    risk = price - stop + fee * (price + stop)
    remaining = max(0.0, 1 - drawdown / config.max_drawdown_halt)
    budget = equity * policy.risk_fraction * remaining
    held = holdings.get(symbol, 0)
    exposure = held * price
    correlations = {}
    for sym, qty in holdings.items():
        if not math.isfinite(qty) or qty < 0:
            raise ValueError("不支持负数或无效持仓")
        if sym == symbol or not qty or split_symbol(sym)[1].code != code:
            continue
        other_days, other, _, close = _history(sym, bars, now, config.max_data_age_days)
        if days != other_days:
            raise ValueError(f"{sym} 交易日未对齐")
        try:
            corr = statistics.correlation(returns, other)
        except statistics.StatisticsError as exc:
            raise ValueError(f"{sym} 相关系数不可用") from exc
        if not math.isfinite(corr):
            raise ValueError("相关系数无效")
        correlations[sym] = corr
        if corr >= policy.correlation:
            exposure += qty * close
    limits = {
        "risk": budget / risk - held,
        "cash": cash / (price * (1 + fee)),
        "order": config.max_order_notional[code] / price,
        "position": equity * config.max_position_weight / price - held,
        "correlated": (equity * policy.cluster_weight - exposure) / price,
    }
    binding = min(limits, key=limits.get)
    qty = max(0, math.floor(limits[binding] / lot) * lot)
    return dict(symbol=symbol, date=days[-1].isoformat(), currency=market.currency, reference=price,
                atr14=atr, stop=stop, per_share_risk=risk, budget=budget, drawdown=drawdown,
                max_buy=qty, estimated_risk=(held + qty)*risk, binding=binding,
                correlations=correlations, correlated_value=exposure)


def check_buy(intent, account, config, bars, now, equity, cash, holdings):
    try:
        if any(order.get("market", intent.market) == intent.market for order in account.pending_orders):
            raise ValueError("该市场有未结算订单")
        result = estimate(intent.symbol, intent.lot_size, bars, now, config,
                          equity=equity, cash=cash, drawdown=account.drawdown[intent.market],
                          holdings=holdings)
        passed = intent.quantity <= result["max_buy"]
        detail = (f"最多新增 {result['max_buy']} 股，ATR14 {result['atr14']:.4f}，"
                  f"止损参考 {result['stop']}，风险预算 {result['budget']:.2f} {intent.currency}"
                  f"（限制项 {result['binding']}）")
    except (ValueError, ArithmeticError, KeyError, TypeError) as exc:
        result, passed, detail = None, False, f"无法计算买入预算，{exc}"
    return dict(name="risk_budget", passed=passed, detail=detail, estimate=result)
