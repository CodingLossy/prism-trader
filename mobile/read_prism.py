"""Portable local reader for a private, synced Prism file. No network or credentials."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path


def read(packet, now, seen):
    if packet["schema"] != "prism.mobile.v1" or packet.get("historical"):
        raise ValueError("unsupported or historical")
    if packet["status"] != "扫描完成":
        raise ValueError("scan unavailable")
    scan = datetime.fromisoformat(packet["scan_at"])
    if not scan <= now < datetime.fromisoformat(packet["expires_at"]) or (now-scan).total_seconds() >= 900:
        raise ValueError("expired")
    alerts, missing = [], []
    for stock in packet["stocks"]:
        if "price" not in stock or not datetime.fromisoformat(stock["quote_at"]) <= now < datetime.fromisoformat(stock["expires_at"]):
            missing.append(stock["symbol"])
            continue
        for kind in stock.get("alerts", []):
            if kind in ("INTRADAY_MOVE", "VOLUME_SPIKE"):
                alerts.append({"symbol": stock["symbol"], "kind": kind, "quote_at": stock["quote_at"]})
    news = []
    known = set(seen)
    for event in packet["news"]:
        if event["id"] not in known:
            news.append({key: event.get(key) for key in ("id", "symbol", "title", "source", "published_at")})
            known.add(event["id"])
    return dict(scan_at=packet["scan_at"], missing_quotes=missing, current_alerts=alerts,
                newly_observed=news, news_truncated=packet.get("news_truncated", False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    parser.add_argument("--seen", type=Path, help="private local path for the last 2000 event IDs")
    args = parser.parse_args()
    if args.seen and args.seen.resolve() == args.packet.resolve():
        parser.error("cannot use the packet as history")
    try:
        seen = json.loads(args.seen.read_text(encoding="utf8")) if args.seen and args.seen.exists() else []
        if not isinstance(seen, list):
            raise ValueError("invalid history")
        result = read(json.loads(args.packet.read_text(encoding="utf8")), datetime.now(timezone.utc), seen)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.seen:
            seen.extend(n["id"] for n in result["newly_observed"])
            tmp = args.seen.with_name(args.seen.name + ".tmp")
            if tmp.resolve() == args.packet.resolve():
                parser.error("temporary path conflicts with input")
            with tmp.open("x", encoding="utf8") as file:
                json.dump(seen[-2000:], file)
            os.replace(tmp, args.seen)
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        parser.exit(1, "简报过期、历史示例、格式或文件异常。请核对采集及同步状态。\n")


if __name__ == "__main__":
    main()
