from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from prism_trader.markets import split_symbol

DEFAULT_POOLS_FILE = Path("config/pools.toml")


@dataclass
class Pool:
    name: str
    symbols: list[str]
    description: str = ""
    lot_sizes: dict[str, int] = field(default_factory=dict)

    def lot_size(self, symbol: str) -> int:
        _, market = split_symbol(symbol)
        return int(self.lot_sizes.get(symbol, market.default_lot_size))


def load_pool(name: str, path: Path = DEFAULT_POOLS_FILE) -> Pool:
    with open(path, "rb") as f:
        pools = tomllib.load(f).get("pools", {})
    if name not in pools:
        raise KeyError(f"{path} 里没有股票池 {name!r}，可选: {', '.join(pools)}")
    raw = pools[name]
    symbols = list(raw["symbols"])
    for s in symbols:
        split_symbol(s)  # 提前校验代码格式
    return Pool(name, symbols, raw.get("description", ""), dict(raw.get("lot_sizes", {})))
