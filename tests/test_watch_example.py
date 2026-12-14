from pathlib import Path

from prism_trader.watch.config import load_watch_config


def test_example_is_loadable_without_private_positions():
    config = load_watch_config(Path(__file__).resolve().parents[1] / "config/watch.example.toml")
    assert list(config.symbols) == ["DEMO.US"]
    assert all(not stock.holding_shares and stock.avg_cost is None for stock in config.stocks)
