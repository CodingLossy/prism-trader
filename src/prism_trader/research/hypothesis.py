"""假设登记与样本外检验。

流程（参考 PrismQuant 的"预登记 + 失败台账"）：

1. **写假设**：在 ``research/hypotheses/`` 下写一个 TOML 文件，写清楚
   要验证什么、用什么策略、参数搜索范围、训练段和检验段、通过标准。
2. **登记** ``hypo register``：计算文件内容的哈希，写入台账。
   登记之后文件就被"锁定"，再改任何一个字都会被发现，只能另起一个新假设。
3. **训练** ``hypo train``：只用训练段数据，在参数范围里搜索，选出训练段夏普最高的参数。
   检验段数据在这一步完全不碰。可以反复跑，每次都记入台账。
4. **检验** ``hypo test``：用训练选出的参数，在检验段上**只跑一次**，
   按登记时写好的标准判定通过或失败，结果写入台账。
   已经检验过的假设再检验会被拒绝（检验段已经"用掉"了），
   硬要重跑必须加 ``--force``，台账里会明确标记"重复检验"。

台账 ``research/ledger.jsonl`` 只追加，应该提交到 Git，这样登记时间和结果都有据可查。

登记时还会记下股票池里有哪些股票。之后 ``config/pools.toml`` 里这个池子被改了，
训练、检验、看板信号和模拟盘下单都会拒绝执行，因为那已经不是当初检验的策略了。

5. **备注** ``hypo note``：事后发现的问题（比如数据 bug）不能改旧记录，
   只能追加一条备注说明情况和影响。
"""

from __future__ import annotations

import hashlib
import itertools
import json
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from prism_trader.backtest.runner import BacktestParams, BacktestResult, MarketResult, run_backtest
from prism_trader.backtest.strategies import get_strategy
from prism_trader.data.store import BarStore
from prism_trader.pools import DEFAULT_POOLS_FILE, Pool, load_pool

HYPOTHESES_DIR = Path("research/hypotheses")
LEDGER_FILE = Path("research/ledger.jsonl")

# 支持的通过标准。每个市场都要满足全部标准，假设才算通过
CRITERIA = {
    "min_sharpe": "夏普不低于",
    "min_excess_cagr": "年化收益减买入持有年化收益，不低于",
    "min_return_ratio": "总收益 / 买入持有总收益，不低于",
    "max_drawdown_floor": "最大回撤不比这个更差（负数，例如 -0.25）",
    "min_drawdown_improvement": "最大回撤比买入持有改善至少（正数，例如 0.05 表示好 5 个百分点）",
    "min_trades": "成交笔数不少于（太少说明结果靠运气）",
}


@dataclass
class Hypothesis:
    id: str
    title: str
    statement: str
    strategy: str
    pool: str
    train: tuple[date, date]
    test: tuple[date, date]
    criteria: dict[str, float]
    param_grid: dict[str, list] = field(default_factory=dict)
    selection_metric: str = "sharpe"
    # 复权方式。老假设文件没写这一项，按当时实际用的 forward（长桥前复权）处理；新假设应写 "ratio"
    adjust: str = "forward"
    prior_exposure: str = ""  # 登记前是否已经看过相关数据的结果，诚实写下来
    path: Path | None = None
    content_hash: str = ""

    def grid(self) -> list[dict[str, Any]]:
        """参数组合。没有 param_grid 就只用策略默认参数。"""
        if not self.param_grid:
            return [{}]
        keys = sorted(self.param_grid)
        return [dict(zip(keys, values)) for values in itertools.product(*(self.param_grid[k] for k in keys))]


def load_hypothesis(path: Path) -> Hypothesis:
    raw_bytes = path.read_bytes()
    raw = tomllib.loads(raw_bytes.decode("utf-8"))
    try:
        h = Hypothesis(
            id=raw["id"],
            title=raw["title"],
            statement=raw["statement"],
            strategy=raw["strategy"],
            pool=raw["pool"],
            train=(date.fromisoformat(raw["split"]["train"][0]), date.fromisoformat(raw["split"]["train"][1])),
            test=(date.fromisoformat(raw["split"]["test"][0]), date.fromisoformat(raw["split"]["test"][1])),
            criteria={k: float(v) for k, v in raw["criteria"].items()},
            param_grid={k: list(v) for k, v in raw.get("param_grid", {}).items()},
            selection_metric=raw.get("selection_metric", "sharpe"),
            adjust=raw.get("adjust", "forward"),
            prior_exposure=raw.get("prior_exposure", ""),
            path=path,
            content_hash=hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()[:16],
        )
    except KeyError as e:
        raise ValueError(f"{path} 缺少字段 {e}") from e
    _check(h)
    return h


def _check(h: Hypothesis) -> None:
    spec = get_strategy(h.strategy)
    for combo in h.grid():
        spec.resolve(combo)  # 参数名写错会在这里报出来
    unknown = set(h.criteria) - set(CRITERIA)
    if unknown:
        raise ValueError(f"{h.id}: 不认识的通过标准 {', '.join(sorted(unknown))}，可选: {', '.join(CRITERIA)}")
    if not h.criteria:
        raise ValueError(f"{h.id}: 至少要写一条通过标准")
    if h.train[0] >= h.train[1] or h.test[0] >= h.test[1]:
        raise ValueError(f"{h.id}: 训练段或检验段的起止日期写反了")
    if h.train[1] >= h.test[0]:
        raise ValueError(f"{h.id}: 训练段必须完全在检验段之前（训练段结束 {h.train[1]}，检验段开始 {h.test[0]}）")
    if h.adjust not in ("forward", "ratio", "none"):
        raise ValueError(f"{h.id}: adjust 只能是 ratio / forward / none")
    if h.selection_metric not in ("sharpe", "cagr", "total_return"):
        raise ValueError(f"{h.id}: selection_metric 只能是 sharpe / cagr / total_return")


def find_hypothesis(hypo_id: str, directory: Path = HYPOTHESES_DIR) -> Hypothesis:
    for path in sorted(directory.glob("*.toml")):
        h = load_hypothesis(path)
        if h.id == hypo_id:
            return h
    raise KeyError(f"{directory} 里没有找到假设 {hypo_id}")


# ---------------------------------------------------------------------- 台账


class Ledger:
    def __init__(self, path: Path = LEDGER_FILE) -> None:
        self.path = path

    def entries(self, hypo_id: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        rows = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if hypo_id is None or r["id"] == hypo_id]

    def append(self, record: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"), **record}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record

    def registration(self, h: Hypothesis) -> dict | None:
        regs = [e for e in self.entries(h.id) if e["event"] == "register"]
        return regs[-1] if regs else None


class HypothesisError(RuntimeError):
    pass


class PoolChangedError(HypothesisError):
    pass


def registered_adjust(hypo_id: str, ledger: Ledger) -> str:
    """假设使用的复权方式。登记记录里没有这一项的老假设，用的是长桥前复权。"""
    regs = [e for e in ledger.entries(hypo_id) if e["event"] == "register"]
    return regs[-1].get("adjust", "forward") if regs else "forward"


def locked_pool_symbols(hypo_id: str, ledger: Ledger) -> list[str] | None:
    """登记时锁定的股票清单。老登记没有记录时，看有没有补录的 pool_lock。"""
    es = ledger.entries(hypo_id)
    regs = [e for e in es if e["event"] == "register"]
    if regs and regs[-1].get("pool_symbols"):
        return list(regs[-1]["pool_symbols"])
    locks = [e for e in es if e["event"] == "pool_lock"]
    return list(locks[-1]["pool_symbols"]) if locks else None


def check_pool(hypo_id: str, pool_name: str, ledger: Ledger, pools_file: Path = DEFAULT_POOLS_FILE) -> Pool:
    """确认股票池和登记时一致，返回当前的池子；不一致就报错。"""
    pool = load_pool(pool_name, pools_file)
    locked = locked_pool_symbols(hypo_id, ledger)
    if locked is None:
        raise PoolChangedError(
            f"{hypo_id} 登记时没有记录股票清单。确认 config/pools.toml 里的 {pool_name} 池自登记以来没改过后，"
            f"运行 `prism-trader hypo lock-pool {hypo_id}` 补录"
        )
    if sorted(locked) != sorted(pool.symbols):
        added = sorted(set(pool.symbols) - set(locked))
        removed = sorted(set(locked) - set(pool.symbols))
        detail = "；".join(x for x in (
            f"新增 {', '.join(added)}" if added else "", f"删除 {', '.join(removed)}" if removed else "",
        ) if x)
        raise PoolChangedError(
            f"{hypo_id} 用的股票池 {pool_name} 在登记后被修改了（{detail}）。"
            "这已经不是当初检验的策略。请把池子改回去，或者新建一个池子并登记新的假设"
        )
    return pool


def lock_pool(hypo_id: str, ledger: Ledger, pools_file: Path = DEFAULT_POOLS_FILE, note: str = "") -> dict:
    """给登记时没有记录股票清单的老假设补录一次。只能补一次，已锁定的不能改。"""
    regs = [e for e in ledger.entries(hypo_id) if e["event"] == "register"]
    if not regs:
        raise HypothesisError(f"{hypo_id} 还没登记")
    if locked_pool_symbols(hypo_id, ledger) is not None:
        raise HypothesisError(f"{hypo_id} 的股票池已经锁定，不能再改")
    pool = load_pool(regs[-1]["pool"], pools_file)
    return ledger.append({
        "event": "pool_lock",
        "id": hypo_id,
        "hash": regs[-1]["hash"],
        "pool": pool.name,
        "pool_symbols": list(pool.symbols),
        "text": note or "登记时未记录股票清单，按当前 config/pools.toml 补录",
    })


def _require_registered(h: Hypothesis, ledger: Ledger) -> dict:
    reg = ledger.registration(h)
    if reg is None:
        raise HypothesisError(f"{h.id} 还没登记。先运行 `prism-trader hypo register {h.id}`")
    if reg["hash"] != h.content_hash:
        raise HypothesisError(
            f"{h.id} 的文件在登记后被修改过（登记时 {reg['hash']}，现在 {h.content_hash}）。"
            "登记后的假设不能改：要换参数、标准或区间，请复制成一个新编号的假设重新登记"
        )
    return reg


def register(h: Hypothesis, ledger: Ledger, pools_file: Path = DEFAULT_POOLS_FILE) -> dict:
    reg = ledger.registration(h)
    if reg is not None:
        if reg["hash"] == h.content_hash:
            raise HypothesisError(f"{h.id} 已经在 {reg['at']} 登记过了")
        raise HypothesisError(
            f"{h.id} 已经登记过，但文件内容变了。登记后的假设不能改，请换一个新编号"
        )
    return ledger.append({
        "event": "register",
        "id": h.id,
        "hash": h.content_hash,
        "title": h.title,
        "statement": h.statement,
        "strategy": h.strategy,
        "pool": h.pool,
        "pool_symbols": list(load_pool(h.pool, pools_file).symbols),
        "adjust": h.adjust,
        "train": h.train,
        "test": h.test,
        "param_grid": h.param_grid,
        "criteria": h.criteria,
        "prior_exposure": h.prior_exposure,
        "file": str(h.path) if h.path else None,
    })


def add_note(hypo_id: str, text: str, ledger: Ledger) -> dict:
    """给已登记的假设追加一条备注。旧记录一个字都不改。"""
    text = text.strip()
    if not text:
        raise HypothesisError("备注内容不能为空")
    regs = [e for e in ledger.entries(hypo_id) if e["event"] == "register"]
    if not regs:
        raise HypothesisError(f"{hypo_id} 还没登记，不能加备注")
    return ledger.append({"event": "note", "id": hypo_id, "hash": regs[-1]["hash"], "text": text})


# ---------------------------------------------------------------------- 训练和检验


@dataclass
class Trial:
    params: dict[str, Any]
    score: float
    markets: list[dict]


def _score(result: BacktestResult, metric: str) -> float:
    """多个市场取平均，选参时两个市场同等重要。"""
    values = [getattr(m, metric) for m in result.markets]
    return float(sum(values) / len(values))


def train(
    h: Hypothesis, store: BarStore, ledger: Ledger, *, as_of: str | None = None,
    pools_file: Path = DEFAULT_POOLS_FILE,
) -> dict:
    _require_registered(h, ledger)
    pool = check_pool(h.id, h.pool, ledger, pools_file)
    trials: list[Trial] = []
    for combo in h.grid():
        params = BacktestParams(
            pool=h.pool, start=h.train[0], end=h.train[1], as_of=as_of, adjust=h.adjust,
            strategy=h.strategy, strategy_params=combo,
        )
        result = run_backtest(store, pool, params)
        trials.append(Trial(combo, _score(result, h.selection_metric), [asdict(m) for m in result.markets]))

    best = max(trials, key=lambda t: t.score)
    prior_trains = [e for e in ledger.entries(h.id) if e["event"] == "train"]
    return ledger.append({
        "event": "train",
        "id": h.id,
        "hash": h.content_hash,
        "train_number": len(prior_trains) + 1,
        "as_of": as_of,
        "selection_metric": h.selection_metric,
        "n_trials": len(trials),
        "best_params": best.params,
        "best_score": best.score,
        "trials": [asdict(t) for t in sorted(trials, key=lambda t: -t.score)],
    })


def evaluate(market: MarketResult, criteria: dict[str, float]) -> list[tuple[str, bool, str]]:
    """逐条判定，返回 [(标准名, 是否通过, 说明)]。"""
    checks = []
    for name, threshold in criteria.items():
        if name == "min_sharpe":
            value, ok = market.sharpe, market.sharpe >= threshold
            text = f"夏普 {value:.2f}，要求 ≥ {threshold:.2f}"
        elif name == "min_excess_cagr":
            value = market.cagr - market.bh_cagr
            ok = value >= threshold
            text = f"年化超额 {value:+.2%}，要求 ≥ {threshold:+.2%}"
        elif name == "min_return_ratio":
            bh = market.buy_and_hold_return
            value = market.total_return / bh if bh > 0 else float("nan")
            ok = bh > 0 and value >= threshold
            text = (f"收益是买入持有的 {value:.0%}，要求 ≥ {threshold:.0%}" if bh > 0
                    else f"买入持有收益为 {bh:+.1%}，这条标准无法判定，按不通过处理")
        elif name == "max_drawdown_floor":
            value, ok = market.max_drawdown, market.max_drawdown >= threshold
            text = f"最大回撤 {value:.1%}，要求不差于 {threshold:.1%}"
        elif name == "min_drawdown_improvement":
            value = market.max_drawdown - market.bh_max_drawdown
            ok = value >= threshold
            text = f"回撤比买入持有改善 {value * 100:+.1f} 个百分点，要求 ≥ {threshold * 100:.1f}"
        elif name == "min_trades":
            value, ok = market.trades, market.trades >= threshold
            text = f"成交 {value} 笔，要求 ≥ {threshold:.0f}"
        else:  # load 时已经校验过，不会走到这里
            raise ValueError(name)
        checks.append((name, bool(ok), text))
    return checks


def test(
    h: Hypothesis, store: BarStore, ledger: Ledger, *, as_of: str | None = None,
    force: bool = False, pools_file: Path = DEFAULT_POOLS_FILE,
) -> dict:
    _require_registered(h, ledger)
    trains = [e for e in ledger.entries(h.id) if e["event"] == "train" and e["hash"] == h.content_hash]
    if not trains:
        raise HypothesisError(f"{h.id} 还没训练。先运行 `prism-trader hypo train {h.id}`")
    previous_tests = [e for e in ledger.entries(h.id) if e["event"] == "test"]
    if previous_tests and not force:
        last = previous_tests[-1]
        raise HypothesisError(
            f"{h.id} 已经在 {last['at']} 检验过（结果: {'通过' if last['passed'] else '失败'}）。"
            "检验段只能用一次，反复检验等于拿检验段调参。确实要重跑请加 --force，台账会标记为重复检验"
        )

    chosen = trains[-1]["best_params"]
    pool = check_pool(h.id, h.pool, ledger, pools_file)
    params = BacktestParams(
        pool=h.pool, start=h.test[0], end=h.test[1], as_of=as_of, adjust=h.adjust,
        strategy=h.strategy, strategy_params=chosen,
    )
    result = run_backtest(store, pool, params)

    per_market = []
    for m in result.markets:
        checks = evaluate(m, h.criteria)
        per_market.append({
            "market": m.market,
            "passed": all(ok for _, ok, _ in checks),
            "checks": [{"criterion": n, "passed": ok, "detail": t} for n, ok, t in checks],
            "metrics": asdict(m),
        })

    return ledger.append({
        "event": "test",
        "id": h.id,
        "hash": h.content_hash,
        "as_of": as_of,
        "retest": bool(previous_tests),
        "test_number": len(previous_tests) + 1,
        "adjust": h.adjust,
        "params": chosen,
        "data_sources": result.data_sources,
        "data_range": [result.first_bar, result.last_bar],
        "passed": all(m["passed"] for m in per_market),
        "markets": per_market,
    })


# ---------------------------------------------------------------------- 汇总


def summary(ledger: Ledger) -> dict:
    """台账总览：一共登记了多少假设、试了多少组参数、通过了几个。

    试的次数越多，碰巧通过一个的概率就越大，所以总试验次数要和通过数一起看。
    """
    entries = ledger.entries()
    ids = sorted({e["id"] for e in entries if e["event"] == "register"})
    rows = []
    total_trials = 0
    for hid in ids:
        es = [e for e in entries if e["id"] == hid]
        reg = [e for e in es if e["event"] == "register"][-1]
        trains = [e for e in es if e["event"] == "train"]
        tests = [e for e in es if e["event"] == "test"]
        notes = [e for e in es if e["event"] == "note"]
        n_trials = sum(t["n_trials"] for t in trains)
        total_trials += n_trials
        last = tests[-1] if tests else None
        rows.append({
            "id": hid,
            "title": reg["title"],
            "registered": reg["at"][:10],
            "trials": n_trials,
            "status": ("未训练" if not trains else "已训练，未检验" if not last
                       else ("通过" if last["passed"] else "失败")),
            "retests": max(len(tests) - 1, 0),
            "notes": len(notes),
            "demo_data": bool(last and "demo" in last.get("data_sources", [])),
        })
    passed = sum(1 for r in rows if r["status"] == "通过")
    tested = sum(1 for r in rows if r["status"] in ("通过", "失败"))
    return {"hypotheses": rows, "total_trials": total_trials, "tested": tested, "passed": passed}
