"""One scheduled poll for the isolated daily research account."""

import hashlib
import json
import re
import sqlite3
import tomllib
import urllib.request
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

from prism_trader.data.daily import daily_source
from prism_trader.markets import MARKETS, close_timestamp
from prism_trader.minutes import market_zone
from prism_trader.paper.agent import settle
from prism_trader.paper.risk import KillSwitch
from prism_trader.pools import load_pool
from prism_trader.research import agent
from prism_trader.research.agent_review import review
from prism_trader.research.agent_validation import performance, window_summary
from prism_trader.research.radar import BENCHMARKS
from prism_trader.watch.notify import load_env_file, send_wechat


def now():
    return pd.Timestamp.now(tz="UTC")


def post_notification(url, body, headers):
    """Keep scheduled messages on the selected provider, including on redirects."""
    target = urlsplit(url)
    if (target.scheme != "https" or not re.fullmatch(
            r"qyapi\.weixin\.qq\.com|sctapi\.ftqq\.com|[0-9]+\.push\.ft07\.com|www\.pushplus\.plus",
            target.netloc)):
        raise ValueError("推送地址不符合渠道配置")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(urllib.request.Request(url, data=body, headers=headers), timeout=15) as response:
        return response.read(65536).decode("utf-8")


def window(code, stamp):
    market = MARKETS[code]
    day = agent.session_window(stamp, market)
    if day is None or stamp < close_timestamp(day, market) + timedelta(minutes=15):
        return None
    return day if stamp - close_timestamp(day, market) < timedelta(hours=18) else None


def config(code):
    path = Path(f"data/agent-{code.lower()}.toml")
    try:
        cfg = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"请检查 {path} 的路径及 TOML 格式") from exc
    return validate_config(code, cfg)


def validate_config(code, cfg):
    allowed = {"symbols", "file", "source", "adjust", "provider", "start", "channels", "pool"}
    symbols = cfg.get("symbols")
    if (set(cfg) - allowed or not isinstance(symbols, list) or not symbols
            or not all(isinstance(s, str) and s.endswith("." + code) for s in symbols)
            or len(set(symbols)) != len(symbols) or BENCHMARKS[code] in symbols):
        raise ValueError("请检查任务字段及同一市场的标的列表，基准自动加入")
    for symbol in symbols:
        market_zone(symbol)
    channels = cfg.setdefault("channels", [])
    if not isinstance(channels, list) or any(c not in ("wecom", "serverchan", "pushplus") for c in channels):
        raise ValueError("请检查推送渠道")
    if any(not isinstance(cfg[k], str) or not cfg[k] for k in cfg.keys() - {"symbols", "channels", "start"}):
        raise ValueError("任务参数格式错误")
    if "provider" in cfg:
        if (cfg["provider"] not in ("api", "longbridge") or type(cfg.get("start")) is not date
                or {"file", "source", "adjust"} & cfg.keys()):
            raise ValueError("自动下载请单独配置 provider 和 start 日期")
    elif "start" in cfg or ("file" in cfg and {"source", "adjust"} & cfg.keys()):
        raise ValueError("请选择一种日线输入方式")
    elif "file" in cfg:
        if Path(cfg["file"]).suffix.lower() not in (".csv", ".parquet"):
            raise ValueError("本地输入必须为 CSV 或 Parquet")
    else:
        daily_source(None, cfg.get("source"), cfg.get("adjust"))
    return cfg


def process(code, day, cfg, db, pools_file, progress):
    progress["stage"] = "safety"
    if KillSwitch(Path("data/paper/kill_switch.json")).status()["active"]:
        raise ValueError("halt")
    symbols = cfg["symbols"]
    lots = load_pool(cfg.get("pool", "default"), pools_file).lot_sizes if code == "HK" else {}
    progress["stage"] = "prices"
    path = Path(cfg["file"]) if "file" in cfg else None
    if "provider" in cfg:
        from prism_trader.data.byok import sync

        load_env_file()
        path = Path(f"data/agent-{code.lower()}.parquet")
        sync(cfg["provider"], symbols, cfg["start"], day, path, replace=True)
    daily = daily_source(path, cfg.get("source"), cfg.get("adjust"))
    universe = [BENCHMARKS[code], *symbols]
    stamp = now()
    frames, flags, info = daily.load(db, universe, as_of=stamp)
    close = close_timestamp(day, MARKETS[code])
    if (any(f.empty or f.index[-1] != close for f in frames.values())
            or (pd.to_datetime(flags.trade_date).dt.date == day).any()):
        return dict(progress, status="waiting")
    progress["stage"] = "decision"
    folder = Path("results/agent")
    record = folder / f"{code}-{day}.json"
    if record.exists():
        raw = record.read_bytes()
        report = json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        if sorted(d["symbol"] for d in report["decisions"]) != sorted(symbols):
            raise ValueError("标的列表不符")
    else:
        report = agent.analyze_snapshot(MARKETS[code], sorted(symbols), frames, flags, info, stamp)
        finished = now()
        if not report["fresh"] or report["session"] != str(day) or window(code, finished) != day:
            raise ValueError("已过收盘窗口")
        report["decided_at"] = finished.isoformat()
        _, digest = agent.publish(report, folder)
    progress["stage"] = "settle"
    result = settle(db, daily, code, lots, now())
    summary = dict(progress, candidates=len(report["shortlist"]), sha256=digest)
    if result["account"]["latest"]:
        progress["stage"] = "performance"
        report_card = performance(code)
        stats = report_card["results"]
        summary["windows"] = window_summary(report_card["windows"])
        progress["stage"] = "review"
        assessment = review(code)
        summary.update(weeks=assessment["weeks"], total_return=stats["strategy"]["total_return"],
                       excess_return=stats["excess_return"],
                       quality=assessment["quality"], findings=assessment["findings"])
    return dict(summary, stage="complete", status="ok")


def deliver(conn, report, channels, retry=False):
    """Commit each reservation before sending. An interrupted send needs explicit retry."""
    day, event = report["session"], report["status"]
    title = f"Prism {report['market']} · {day}"
    message = (f"研究已完成，候选 {report['candidates']} 个。请在本机查看模拟账户和复盘。"
               if event == "ok" else f"研究任务暂停，阶段 {report['stage']}。请在本机检查。")
    states = {}
    for channel in sorted(set(channels)):
        key = (day, event, channel)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT state FROM deliveries WHERE day=? AND event=? AND channel=?", key).fetchone()
            if retry and not previous:
                continue
            if previous and (not retry or previous[0] == "sent"):
                states[channel] = previous[0]
                continue
            conn.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?,'reserved')", key)
        try:
            results = send_wechat(title, message, channels={channel}, post=post_notification)
            sent = len(results) == 1 and results[0].channel == channel and results[0].ok
        except Exception:
            sent = False
        states[channel] = "sent" if sent else "failed"
        with conn:
            conn.execute("UPDATE deliveries SET state=? WHERE day=? AND event=? AND channel=?",
                         (states[channel], *key))
    return states


def poll(code, db, pools_file, mode):
    if code not in MARKETS or mode not in ("preview", "status", "retry", "execute"):
        raise ValueError("未知市场")
    path = Path(f"data/agent-{code.lower()}.sqlite")
    if mode == "status":
        if not path.exists():
            return {"status": "missing"}
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
            last = conn.execute("SELECT day, report FROM runs ORDER BY day DESC LIMIT 1").fetchone()
            if not last:
                return {"status": "missing"}
            report = json.loads(last[1])
            states = dict(conn.execute("SELECT channel,state FROM deliveries WHERE day=? AND event=?",
                                       (last[0], report["status"])))
            return dict(report, notifications=states)
    cfg = config(code)
    stamp = now()
    day = window(code, stamp)
    if mode == "preview":
        return dict(status="preview", market=code, eligible=day is not None, symbols=len(cfg["symbols"]),
                    channels=cfg["channels"], provider=cfg.get("provider", "local"))
    if day is None:
        return dict(status="outside_window", market=code)
    with closing(sqlite3.connect(path, timeout=1)) as conn:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS runs(day TEXT PRIMARY KEY, report TEXT)")
            conn.execute("""CREATE TABLE IF NOT EXISTS deliveries(day TEXT, event TEXT, channel TEXT,
                          state TEXT, PRIMARY KEY(day,event,channel))""")
            conn.execute("BEGIN IMMEDIATE")
            saved = conn.execute("SELECT report FROM runs WHERE day=?", (str(day),)).fetchone()
            report = json.loads(saved[0]) if saved else None
            if mode == "retry" and not report:
                raise ValueError("没有可重试的当日通知")
            if mode == "execute" and (not report or report["status"] != "ok"):
                progress = dict(market=code, session=str(day), checked_at=stamp.isoformat(),
                                channels=cfg["channels"])
                try:
                    report = process(code, day, cfg, db, pools_file, progress)
                except Exception:
                    # Provider exceptions can contain credentials or private payloads.
                    report = dict(progress, status="failed")
                conn.execute("INSERT OR REPLACE INTO runs VALUES (?,?)",
                             (str(day), json.dumps(report, ensure_ascii=False, allow_nan=False)))
        states = {}
        if report["status"] != "waiting":
            channels = set(report["channels"]).intersection(cfg["channels"])
            states = deliver(conn, report, channels, mode == "retry")
        return dict(report, notifications=states)
