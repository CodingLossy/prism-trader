"""由不复权价格和长桥前复权价格，重建"等比前复权"价格。

为什么需要：长桥的前复权对港股是"减法复权"——把之后派的现金分红直接从历史价格里减掉。
高分红股票（招商银行、汇丰、中国移动）十年下来，早年价格会被减到接近 0 甚至负数，
用它算出的历史收益率会被严重夸大。美股的前复权是标准的等比复权，没有这个问题。

长桥前复权价格和不复权价格之间满足（在两次除权除息之间）：

    前复权 = k × 不复权 − D

k 是按比例缩放的部分（拆股、送股、配股，以及美股的分红），D 是被直接减掉的现金分红。
每次除权除息时 k、D 会跳变一次，其余日子保持不变。

某一天的真实总收益（含当天除息的分红、拆股的影响）可以写成

    r_t = (前复权_t − 前复权_{t−1}) ÷ (k_{t−1} × 不复权_{t−1})

推导：普通交易日 k、D 不变，r_t 就是不复权价格的涨跌；除息日 D 减少的部分正好是分红，
拆股日 k 的变化正好抵消价格的跳变。用这个收益率从最新一天往回连乘，
就得到等比前复权价格：最新一天等于实际价格，早年价格按比例缩小，永远不会变成负数。

美股本来 D = 0，算出来和长桥的前复权一致，可以当作对算法的校验。
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

PRICE_COLUMNS = ["open", "high", "low", "close"]
# 两份数据都只保留 3 位小数，拟合残差在这个范围内算吻合
_ABS_TOL = 0.0025
_REL_TOL = 2e-5


def _fits(k: float, d: float, raw: float, fwd: float) -> bool:
    return abs(k * raw - d - fwd) <= _ABS_TOL + _REL_TOL * abs(raw)


def _refit(raw: np.ndarray, fwd: np.ndarray, lo: int, hi: int) -> tuple[float, float] | None:
    """对 [lo, hi] 这些天做 前复权 = k × 不复权 − D 的最小二乘拟合，全部吻合才返回。"""
    if hi - lo < 2:
        return None
    x, y = raw[lo:hi + 1], fwd[lo:hi + 1]
    if np.ptp(x) < 1e-9:
        return None
    k, intercept = np.polyfit(x, y, 1)
    d = -intercept
    if all(_fits(k, d, a, b) for a, b in zip(x, y)):
        return float(k), float(d)
    return None


def _new_segment(raw: np.ndarray, fwd: np.ndarray, i: int, k: float, d: float) -> tuple[float, float]:
    """第 i 天开始（往前）是新区间，估计它的 (k, D)。之后往前走时还会随着区间变长用最小二乘重新拟合。

    用第 i 天及更早的若干天做拟合，窗口从大到小尝试；同一窗口里按从简单到复杂试三种解释，
    取第一个让窗口内每一天都吻合的：
    1. 只派了现金分红：k 不变，只估 D
    2. 只按比例缩放（拆股、送股、按比例处理的分红）：D 不变，只估 k
    3. 两者都变：同时估 k、D
    窗口里如果又碰上另一次除权除息，三种都不吻合，就缩小窗口再试。
    """
    for w in (40, 20, 10, 5, 3):
        lo = max(i - w + 1, 0)
        x, y = raw[lo:i + 1], fwd[lo:i + 1]
        if len(x) < 2:
            break
        cands = [(k, float(np.mean(k * x - y)))]
        if np.dot(x, x) > 0:
            cands.append((float(np.dot(y + d, x) / np.dot(x, x)), d))
        if np.ptp(x) > 1e-9:
            slope, intercept = np.polyfit(x, y, 1)
            cands.append((float(slope), float(-intercept)))
        for ck, cd in cands:
            if all(_fits(ck, cd, a, b) for a, b in zip(x, y)):
                return ck, cd
    # 连续几天都在除权（极少见）：价格为正时按比例缩放，减法前复权为非正数时按现金分红平移
    if raw[i] > 0 and fwd[i] > 0:
        return (float(fwd[i] / raw[i]), 0.0)
    if raw[i] > 0:
        return (k, float(k * raw[i] - fwd[i]))
    return (k, d)


def segment_params(raw: np.ndarray, fwd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """从最新一天往前，逐日确定每天所在区间的 (k, D)。

    最新一天的区间一定是 k=1、D=0（前复权以最新价格为基准）。往前走，
    只要当天还满足当前区间的关系就属于同一区间；一旦不满足，说明这天之后发生了除权除息。
    新区间的参数见 ``_new_segment``；区间变长后某天不再吻合时，先用最小二乘重新拟合整个区间
    （单点估计有误差，价格走远后残差会慢慢超标），整个区间都拟合不上才认定发生了新的除权除息。
    """
    n = len(raw)
    ks = np.ones(n)
    ds = np.zeros(n)
    k, d = 1.0, 0.0
    run_end = n - 1  # 当前区间里最新的一天（往前走，所以区间是 [i+1, run_end]）
    i = n - 1
    while i >= 0:
        if _fits(k, d, raw[i], fwd[i]):
            ks[i], ds[i] = k, d
            i -= 1
            continue
        # 先试着用最小二乘重新拟合当前区间：单点估出的 k 有微小误差，价格走远后残差会慢慢超标，
        # 这不是新事件
        refit = _refit(raw, fwd, i, run_end)
        if refit is not None:
            k, d = refit
            ks[i:run_end + 1], ds[i:run_end + 1] = k, d  # 整个区间统一用新参数，避免区间内出现假接缝
            i -= 1
            continue
        run_end = i
        k, d = _new_segment(raw, fwd, i, k, d)
        ks[i], ds[i] = k, d
        i -= 1
    return ks, ds


def ratio_adjust(raw: pd.DataFrame, fwd: pd.DataFrame, market: str = "HK") -> pd.DataFrame:
    """输入同一只股票的不复权、前复权日线（index 为收盘时刻，含 OHLC），返回等比前复权日线。

    美股：长桥的前复权本来就是等比的（实测 SPY、TSLA、GOOG 与重建结果误差 < 0.05%），
    直接使用；早年价格很低的股票（如 NVDA 2016 年约 0.6 美元）只有 3 位小数，重建反而会引入误差。
    港股：用上面的方法重建。只用两份数据都有的交易日。成交量保持不复权口径（策略目前不用成交量）。
    """
    if market == "US":
        cols = [c for c in (*PRICE_COLUMNS, "volume", "turnover") if c in fwd]
        return fwd[cols].copy()
    both = raw.join(fwd[["close"]].rename(columns={"close": "fwd_close"}), how="inner").dropna(
        subset=["close", "fwd_close"]
    )
    if len(both) < 2:
        return pd.DataFrame(columns=[*PRICE_COLUMNS, "volume", "turnover"])
    r = both["close"].to_numpy(dtype=float)
    f = both["fwd_close"].to_numpy(dtype=float)
    ks, ds = segment_params(r, f)

    base = ks * r  # = 前复权 + D，等于"只做比例缩放"的价格
    ret = np.empty(len(r))
    ret[0] = 0.0
    ret[1:] = (f[1:] - f[:-1]) / base[:-1]

    # 从最新一天往回连乘：P_T = 实际收盘价，P_{t-1} = P_t / (1 + r_t)
    growth = np.cumprod(1.0 + ret)
    adj_close = r[-1] * growth / growth[-1]
    factor = adj_close / r

    out = pd.DataFrame(index=both.index)
    for col in PRICE_COLUMNS:
        out[col] = both[col].to_numpy(dtype=float) * factor
    out["volume"] = both["volume"] if "volume" in both else np.nan
    out["turnover"] = both["turnover"] if "turnover" in both else np.nan
    return out


def summarize_events(raw: pd.DataFrame, fwd: pd.DataFrame) -> pd.DataFrame:
    """列出识别到的除权除息日，便于人工核对（例如和公司公告的派息金额对比）。

    派息金额由前后两段的 D 推算，是近似值（误差通常在几分钱以内）；价格重建不依赖它。
    """
    both = raw[["close"]].join(fwd[["close"]].rename(columns={"close": "fwd"}), how="inner").dropna()
    r = both["close"].to_numpy(dtype=float)
    f = both["fwd"].to_numpy(dtype=float)
    ks, ds = segment_params(r, f)
    rows = []
    for i in range(1, len(r)):
        if abs(ks[i] - ks[i - 1]) > 1e-6 or abs(ds[i] - ds[i - 1]) > 1e-4:
            # D 减少的部分（换算回当时的价格单位）就是这次派的现金
            cash = (ds[i - 1] - ds[i]) / ks[i] if ks[i] else np.nan
            rows.append({
                "date": both.index[i],
                "k_before": ks[i - 1], "k_after": ks[i],
                "cash_dividend": cash,
                "split_ratio": ks[i] / ks[i - 1] if ks[i - 1] else np.nan,
            })
    return pd.DataFrame(rows)


def derive_ratio(store, symbols: list[str], note: str | None = None, *, reference: bool = False):
    """用库里最新的不复权和前复权数据，为每只股票算出等比前复权并入库（adjust='ratio'）。

    ``reference=True`` 时读写核对表 ref_bars（腾讯数据）。
    返回 IngestResult；缺少任一份数据的股票会记成数据问题。
    """
    from prism_trader.markets import split_symbol

    raw_all = store.load(symbols, adjust="none", reference=reference)
    fwd_all = store.load(symbols, adjust="forward", reference=reference)
    bars = {}
    for sym in symbols:
        raw, fwd = raw_all.get(sym), fwd_all.get(sym)
        _, market = split_symbol(sym)
        if market.code != "US" and (raw is None or raw.empty):
            bars[sym] = pd.DataFrame()  # ingest 会记一条"没有返回任何K线"
            continue
        adj = ratio_adjust(raw if raw is not None else pd.DataFrame(), fwd, market.code)
        if adj.empty:
            bars[sym] = pd.DataFrame()
            continue
        frame = adj.reset_index(drop=True)
        frame.insert(0, "trade_date", [ts.tz_convert(market.tz).date() for ts in adj.index])
        bars[sym] = frame
    return store.ingest(bars, source="derived", adjust="ratio", reference=reference,
                        note=note or "由不复权和前复权计算的等比前复权")


def append_new_days(store, bars: dict, *, source: str, note: str | None = None):
    """备用数据只补主数据里还没有的新交易日，不改动已有历史（备用源自己的历史也有错）。"""
    last = store.last_dates(list(bars), "none")
    fresh = {}
    for sym, df in bars.items():
        if df is None or df.empty:
            fresh[sym] = df
            continue
        dates = pd.to_datetime(df["trade_date"]).dt.date
        cut = last.get(sym)
        fresh[sym] = df[dates > cut] if cut else df
    fresh = {s: d for s, d in fresh.items() if d is None or not d.empty or s not in last}
    return store.ingest(fresh, source=source, adjust="none", note=note or "备用数据补最新交易日")


def extend_adjusted(store, symbols: list[str], adjust: str, *, source: str, note: str | None = None):
    """备用数据源只有不复权价格时，把复权序列（forward / ratio）顺延到最新的不复权日期。

    新增的日期按复权序列最后一天的复权因子（复权收盘 / 不复权收盘）换算。
    前复权以最新价格为基准，最后一天的因子通常就是 1，所以新增的日子基本等于不复权价格。
    唯一的误差：如果新增的日子里有除权除息日，那次分红拆股要等长桥恢复、重拉全部历史后才会体现。

    返回 IngestResult；没有可顺延的股票时写入 0 行。
    """
    from prism_trader.markets import split_symbol

    raw_all = store.load(symbols, adjust="none")
    adj_all = store.load(symbols, adjust=adjust)
    bars = {}
    for sym in symbols:
        raw, adj = raw_all.get(sym), adj_all.get(sym)
        if raw is None or adj is None or raw.empty or adj.empty:
            continue
        last = adj.index.max()
        if last not in raw.index:
            continue  # 没有同一天的不复权价格，算不出因子
        new = raw[raw.index > last]
        if new.empty:
            continue
        factor = float(adj.at[last, "close"]) / float(raw.at[last, "close"])
        frame = new.copy()
        frame[["open", "high", "low", "close"]] = frame[["open", "high", "low", "close"]] * factor
        frame = frame.reset_index(drop=True)
        frame.insert(0, "trade_date", [ts.tz_convert(split_symbol(sym)[1].tz).date() for ts in new.index])
        bars[sym] = frame
    return store.ingest(bars, source=source, adjust=adjust, note=note or "按最后的复权因子顺延（备用数据）")
