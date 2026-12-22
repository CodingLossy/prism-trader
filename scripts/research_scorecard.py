"""Build a portable scorecard from two matching offline research reports."""
import argparse
import json
from pathlib import Path

from prism_trader.backtest.scorecard import compare, verdict, WINDOWS, MODES, PAIRS


def signed(value):
    if abs(value) < 1e-10:
        return "0.00"
    if abs(value) < .00005:
        return "微降" if value < 0 else "微升"
    return f"{value*100:+.2f}"


def render(risk, balance):
    groups = compare(risk, balance)
    result = []
    for key, rows in groups.items():
        title, base, label = PAIRS[key]
        result.append(f'<section><h2>{title}</h2><strong>{verdict(rows)}</strong>'
                      f'<p>与{label}比较 · 差异次数按' +
                      ('月度调仓后的持股数量' if base == 'dynamic' else '月度目标权重') + '统计</p>')
        for mode, text in MODES.items():
            opened = " open" if mode == "whole" else ""
            result.append(f'<details{opened}><summary>{text}</summary><div><table><tr>'
                          '<th>区间</th><th>成本</th><th>差异次数</th><th>净收益</th><th>收益差</th>'
                          '<th>最大回撤</th><th>回撤改善</th><th>换手差</th></tr>')
            for row in rows:
                if row["mode"] != mode:
                    continue
                net, draw, _ = row["candidate"]
                result.append(f'<tr><td>{WINDOWS[row["window"]]}</td><td>{row["cost"]} bp</td>'
                              f'<td>{row["active"]}</td><td>{net:.2%}</td><td>{signed(row["net"])}</td>'
                              f'<td>{draw:.2%}</td><td>{signed(row["draw"])}</td>'
                              f'<td>{row["turnover"]:+.2f} 倍</td></tr>')
            result.append('</table></div></details>')
        result.append('</section>')
    return Path(__file__).with_suffix(".html").read_text(encoding="utf8").replace("__ROWS__", "".join(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("risk", "balance", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.output.suffix.lower() != ".html":
        parser.error("请选择新的 HTML 文件")
    page = render(*(json.loads(p.read_text(encoding="utf8")) for p in (args.risk, args.balance)))
    with args.output.open("x", encoding="utf8") as stream:
        stream.write(page)
