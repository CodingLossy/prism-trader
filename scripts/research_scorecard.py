"""Build a portable scorecard from two matching offline research reports."""
import argparse
import json
from pathlib import Path

from prism_trader.backtest.scorecard import allocation_attribution, compare, verdict, WINDOWS, MODES, PAIRS, REGIMES


def signed(value):
    if abs(value) < 1e-10:
        return "0.00"
    if abs(value) < .00005:
        return "微降" if value < 0 else "微升"
    return f"{value*100:+.2f}"


def regime_table(balance, strategy):
    data = allocation_attribution(balance, strategy)
    if not data:
        return '<p>此版本没有市场环境分组。</p>'
    parts = ['<details open><summary>收益差出现在哪些交易日？</summary>',
             '<p>主对照为整股即时成交、单边 10 bp。按前一收盘 SPY 近 63 日收益是否为正、'
             '20 日年化波动是否达到 25% 分组。每段四组贡献之和等于该段收益差。</p>',
             '<div><table><tr><th>区间</th><th>环境</th><th>交易日</th><th>贡献（百分点）</th>'
             '<th>日均收益差（bp）</th><th>八种条件贡献范围（百分点）</th></tr>']
    for window, groups in data.items():
        for name, row in groups.items():
            parts.append(f'<tr><td>{WINDOWS[window]}</td><td>{REGIMES[name]}</td><td>{row["days"]}</td>')
            if not row["days"]:
                parts.append('<td colspan="3">无观察</td></tr>')
                continue
            parts.append(f'<td>{signed(row["gap"])}</td><td>{row["mean"]*10000:+.3f}</td>'
                         f'<td>{signed(row["low"])} 至 {signed(row["high"])}</td></tr>')
    parts.append('</table></div><p>贡献按各自初始资金计算，受此前盈亏影响。日均差按各自前日净值计算，'
                 '方向可能不同。八种条件共用同一行情，不能当作八次独立验证。分组仅用于复盘。</p></details>')
    return ''.join(parts)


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
        if base == 'dynamic':
            result.append(regime_table(balance, key))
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
