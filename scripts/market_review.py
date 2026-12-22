"""Export the synthetic portfolio walkthrough, without fetching or reading user data."""
import argparse
import json
from importlib.util import find_spec
from pathlib import Path

from prism_trader.paper.market_review import timeline
from prism_trader.paper.shadow import demo


def render():
    history = ()
    run = demo()
    if find_spec("prism_trader.paper.strategy_monitor"):
        from prism_trader.paper.strategy_monitor import monitor
        history = monitor(run)
    data = json.dumps(timeline(run, history), ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    return Path(__file__).with_suffix(".html").read_text(encoding="utf8").replace("__REPLAY__", data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.suffix.lower() != ".html":
        parser.error("请选择新的 .html 文件")
    page = render()
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(page)
