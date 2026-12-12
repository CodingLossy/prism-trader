"""Generate a historical-only packet from two public daily bars and Yahoo search."""
import argparse
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from prism_trader.mobile import BJ, brief, publish


def daily(sym, rows):
    prev, current = rows[-2:]
    gap = (date.fromisoformat(current[0]) - date.fromisoformat(prev[0])).days
    close = float(current[2])
    if not math.isfinite(close) or close <= 0 or gap <= 0 or date.fromisoformat(current[0]) > datetime.now(BJ).date():
        raise ValueError("invalid historical quote")
    status = "腾讯日线 · 未复权"
    if gap > 1:
        status += f" · 前条相隔 {gap} 天，未核对交易日，不计算涨跌幅"
    return dict(symbol=sym, date=current[0], close=close, status=status)


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("results/mobile_example"))
    parser.add_argument("--cache", type=Path, help="directory containing local mobile_probe_*.json")
    args = parser.parse_args()
    stocks = []
    for key, code, sym in [("hk", "hk00700", "700.HK"), ("us", "usAAPL", "AAPL.US")]:
        if args.cache:
            rows = json.loads((args.cache / f"mobile_probe_{key}.json").read_text(encoding="utf8"))
        else:
            rows = fetch(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,5,")["data"][code]["day"]
        stocks.append(daily(sym, rows))
    if args.cache:
        news = json.loads((args.cache / "mobile_probe_news.json").read_text(encoding="utf8"))
    else:
        news = fetch("https://query1.finance.yahoo.com/v1/finance/search?q=AAPL&newsCount=5")["news"]
    now = datetime.now(BJ)
    items = []
    for row in news:
        pub = datetime.fromtimestamp(row["providerPublishTime"], BJ)
        if pub <= now and "AAPL" in (row.get("relatedTickers") or []):
            items.append(dict(symbol="AAPL.US", source=row["publisher"], category="关联报道",
                              title=row["title"], published_at=pub.strftime("%Y-%m-%d %H:%M")))
    data = brief(dict(stocks=stocks, news=items, scan_at=now.strftime("%Y-%m-%d %H:%M:%S")), now)
    data.update(stocks=stocks, status="历史示例 · 腾讯日线 / Yahoo 关联报道", expires_at="不适用",
                scan_at="示例生成于 " + now.isoformat(timespec="seconds"), historical=True)
    publish(data, args.out)
    print(len(stocks), "symbols,", len(data["news"]), "related headlines")


if __name__ == "__main__":
    main()
