"""Export the synthetic portfolio walkthrough, without fetching or reading user data."""
import argparse
import json
from importlib.util import find_spec
from pathlib import Path

from prism_trader.paper.market_review import timeline
from prism_trader.paper.shadow import demo


def render(run=None):
    history = ()
    historical = run is not None
    if not historical:
        run = demo()
    if find_spec("prism_trader.paper.strategy_monitor"):
        from prism_trader.paper.strategy_monitor import monitor
        history = monitor(run)
    data = json.dumps(timeline(run, history), ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    if historical:
        template = template.replace("合成行情 · 离线研究", "历史回测 · 美股行业 ETF")
        template = template.replace("合成行情仅供流程验收", "输入为本地复权日线，未经独立交叉核验")
    return template.replace("__REPLAY__", data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.suffix.lower() != ".html":
        parser.error("请选择新的 .html 文件")
    page = render()
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(page)
