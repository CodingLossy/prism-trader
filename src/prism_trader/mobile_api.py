"""手机端只读服务与离线导出。默认仅依赖标准库，--study 需要项目研究依赖。"""
import argparse
import base64
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from prism_trader import mobile
from prism_trader.mobile_accounts import Accounts, DEVICE_ID

SCHEMA = "prism.desk.v1"
TEMPLATE = Path(__file__).with_name("mobile_desk.html")
TTL = timedelta(hours=36)
MAX_TRANSFER = 2 * 1024 * 1024


def read(path):
    with path.open("rb") as f:
        raw = f.read(8_388_609)
    if len(raw) > 8_388_608:
        raise ValueError("oversized snapshot")
    return json.loads(raw.decode("utf-8-sig"))


def decision_snapshot(research, seen):
    """Keep arbitrary report text, positions and identifiers off the phone."""
    if not isinstance(research, dict) or "snapshot" not in research:
        return {}
    try:
        row = research["snapshot"]
        day = date.fromisoformat(research["session"])
        market, count = research["market"], research["count"]
        if (market not in ("US", "HK") or day > seen.astimezone(mobile.BJ).date()
                or type(count) is not int or count < 0 or type(row["synthetic"]) is not bool):
            return {}
        values = {k: row[k] for k in ("budget", "cash", "breadth", "benchmark")}
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in values.values())
                or row["budget"] not in (0, .5, 1) or not 0 <= row["breadth"] <= 1
                or not 1 - row["budget"] - 1e-9 <= row["cash"] <= 1 or row["cash"] < 0
                or (row["budget"] == 0) != (row["benchmark"] <= 0 or row["breadth"] < .4)
                or (row["budget"] == 1 and row["breadth"] < .6)):
            return {}
        if "previous" in row:
            previous = date.fromisoformat(row["previous"])
            old = row["prior_budget"]
            if previous >= day or type(old) not in (int, float) or old not in (0, .5, 1):
                return {}
            values.update(previous=previous.isoformat(), prior_budget=old)
        return dict(replay=dict(session=day.isoformat(), market=market, count=count,
                                synthetic=row["synthetic"], **values))
    except (ValueError, KeyError, TypeError, OverflowError):
        return {}


def daily(folder, now):
    files = [p for p in folder.glob("????-??-??.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)]
    if not files:
        raise FileNotFoundError
    report = read(max(files))
    if isinstance(report, dict) and not report.get("brief"):
        return dict(status="invalid", reason="brief_missing")
    data = report["brief"]
    seen = datetime.fromisoformat(data["as_of"])
    if seen > now or (data["halted"] is not None and type(data["halted"]) is not bool):
        raise ValueError("invalid daily metadata")
    history = decision_snapshot(data.get("research"), seen)
    if data["halted"] is None:
        return dict(status="invalid", reason="risk_unavailable", at=seen.isoformat(), **history)
    if not data.get("expires_at"):
        return dict(status="unverified", at=seen.isoformat(), halted=data["halted"], **history)
    expiry = datetime.fromisoformat(data["expires_at"])
    if expiry > seen + TTL:
        raise ValueError("invalid expiry")
    out = dict(at=seen.isoformat(), expires_at=expiry.isoformat(), halted=data["halted"], **history)
    if expiry <= now:
        return dict(out, status="expired")
    markets = {}
    for market, group in data["markets"].items():
        if market not in ("US", "HK"):
            raise ValueError("market")
        if group["status"] != "ok" or not group["rows"]:
            markets[market] = dict(status="paused", rows=[])
            continue
        session = date.fromisoformat(group["session"])
        if not 0 <= (now.astimezone(mobile.BJ).date() - session).days <= 4:
            markets[market] = dict(status="expired", rows=[])
            continue
        rows = []
        for row in group["rows"]:
            sym = row["symbol"]
            if not re.fullmatch(r"[A-Z0-9.-]{1,22}\." + market, sym):
                raise ValueError("symbol")
            score = mobile.number(row["score"])
            mom = mobile.number(row["factors"]["momentum_20"])
            rank = row["rank"]
            if (score is None or not 0 <= score <= 100 or mom is None
                    or type(rank) is not int or not 1 <= rank <= 3):
                raise ValueError("rank")
            rows.append(dict(symbol=sym, rank=rank, score=score, change_20_pct=round(mom*100, 2),
                             candidate=not out["halted"] and row["candidate"] is True,
                             strengths=[mobile.text(v, 40) for v in row["strengths"][:3]],
                             risks=[mobile.text(v, 50) for v in row["risks"][:4]],
                             event=mobile.text(row["event"], 100)))
        markets[market] = dict(status="ok", session=session.isoformat(), rows=rows)
    ok = markets and all(g["status"] == "ok" for g in markets.values())
    return dict(out, status="ok" if ok else "partial", markets=markets)


def watch(path, now):
    data = mobile.brief(read(path), now)
    if datetime.fromisoformat(data["expires_at"]) <= now:
        return dict(status="expired", at=data["scan_at"], expires_at=data["expires_at"])
    status = "ok" if all("price" in s for s in data["stocks"]) else "partial"
    return dict(status=status, at=data["scan_at"], expires_at=data["expires_at"],
                stocks=data["stocks"], news=data["news"], news_truncated=data["news_truncated"])


def coverage(root):
    """只返回归档计数，文件数量不能代表合格样本数。"""
    counts = {}
    try:
        days = {p.name[:8] for p in (root / "results/screens").glob("*.json")
                if re.fullmatch(r"[0-9]{8}T[0-9]{12}Z\.json", p.name) and p.is_file()}
        counts["screen_file_days_utc"] = len(days)
    except OSError:
        counts["screen_file_days_utc"] = None
    for name, key, query in (
        ("observations", "events", "SELECT COUNT(*) FROM observations"),
        ("forward", "signals", "SELECT COUNT(*) FROM signals"),
        ("forward", "settled_20d", "SELECT COUNT(*) FROM outcomes WHERE horizon=20"),
    ):
        path = root / "data" / (name + ".sqlite")
        try:
            if not path.is_file():
                counts[key] = None
                continue
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
                counts[key] = db.execute(query).fetchone()[0]
        except (sqlite3.Error, OSError):
            counts[key] = "unavailable"
    return counts


def research(path, now):
    """只允许汇总计数和收益差进入移动端，原始路径和自选名单留在本地。"""
    import math

    data = read(path)
    at = datetime.fromisoformat(data["at"])
    if at > now:
        raise ValueError("future report")
    out = dict(at=at.isoformat(), expires_at=(at+TTL).isoformat())
    if at+TTL <= now:
        return dict(out, status="expired")
    if data["status"] == "failed":
        return dict(out, status="invalid")
    if data["status"] not in ("ok", "partial") or type(data["screened"]) is not bool:
        raise ValueError("invalid status")

    def counts(row, keys):
        if not all(type(row[k]) is int and row[k] >= 0 for k in keys):
            raise ValueError("invalid count")
        return {k: row[k] for k in keys}

    out.update(counts(data, ("total", "watch", "usable", "blocked", "gaps")))
    if max(out["watch"], out["usable"], out["gaps"]) > out["total"]:
        raise ValueError("invalid coverage")
    out.update(status=data["status"], screened=data["screened"], markets={})
    for m, row in data["markets"].items():
        if m not in ("US", "HK"):
            raise ValueError("market")
        group = counts(row, ("total", "settled", "paired"))
        if not group["paired"] <= group["settled"] <= group["total"]:
            raise ValueError("invalid progress")
        if group["paired"]:
            for k in ("spread", "excess"):
                v = row[k]
                if type(v) not in (float, int) or not math.isfinite(v):
                    raise ValueError("invalid return")
                group[k] = v
        out["markets"][m] = group
    return out


def close_brief(root, code, now):
    """Project the verified node decision into a small, symbol-free mobile summary."""
    node = root / "results/node"
    report = read(node / f"{code}-latest.json")
    if report["schema"] != "prism.node-report.v1" or report["market"] != code:
        raise ValueError("wrong report")
    session = date.fromisoformat(report["session"]).isoformat()
    with (root / f"results/agent/{code}-{session}.json").open("rb") as f:
        raw = f.read(8_388_609)
    if len(raw) > 8_388_608 or hashlib.sha256(raw).hexdigest() != report["sha256"]:
        raise ValueError("decision mismatch")
    record = json.loads(raw)
    if (record["schema"] != "prism.agent.v1" or record["market"] != code
            or record["session"] != session or record["fresh"] is not True):
        raise ValueError("invalid decision")
    daily = record["daily"]
    at = datetime.fromisoformat(record["as_of"])
    close = datetime.fromisoformat(daily["oldest_last_close"])
    if (close.date().isoformat() != session or not close <= at <= now
            or daily["requested"] != daily["available"] or daily["adjust"] not in ("ratio", "forward")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", daily["source"])):
        raise ValueError("invalid daily input")
    expiry = close + timedelta(hours=18)
    if now >= expiry:
        return dict(status="expired")
    status_path = node / f"{code}-status.json"
    if status_path.exists():
        poll = read(status_path)
        if poll["market"] != code or poll["status"] not in ("ok", "notification_failed"):
            return dict(status="unverified")
    rows = record["decisions"]
    if not rows or any(row["action"] not in ("candidate", "wait") for row in rows):
        raise ValueError("invalid actions")
    candidates = sum(row["action"] == "candidate" for row in rows)
    if candidates != report["candidates"] or len(rows) + 1 != daily["requested"]:
        raise ValueError("invalid totals")
    risk = record["radar"]
    volatility = risk.get("volatility_percentile")
    return dict(status="ok", at=at.isoformat(), expires_at=expiry.isoformat(), session=session,
                source=daily["source"], adjust=daily["adjust"], total=len(rows), candidates=candidates,
                trend_up=risk.get("trend") == "up", volatility_warning=volatility is None or volatility >= .9,
                downside=sum(row.get("p10", 0) < -.10 for row in rows))


def paper_curve(path, now):
    """Read up to 60 settlements plus a baseline without exporting positions or orders."""
    if path.is_symlink() or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
        rows = db.execute("SELECT day,snapshot FROM ledger ORDER BY day DESC LIMIT 61").fetchall()
    if not rows:
        return None
    points = []
    for day, raw in reversed(rows):
        row = json.loads(raw)
        stamp = date.fromisoformat(day)
        if (stamp.isoformat() != day or row["session"] != day or stamp > now.date()
                or not all(type(row[k]) in (float, int) and math.isfinite(row[k]) and row[k] > -1
                           for k in ("total_return", "benchmark_return"))):
            raise ValueError("invalid settlement")
        points.append([day, row["total_return"], row["benchmark_return"]])
    return points


def summary(root, now):
    result = dict(schema=SCHEMA, generated=now.isoformat(), coverage=coverage(root))
    for code in ("US", "HK"):
        try:
            curve = paper_curve(root / f"data/agent-paper/{code}.sqlite", now)
            if curve:
                result.setdefault("paper_curves", {})[code] = curve
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, KeyError, RecursionError):
            pass  # A damaged optional ledger must not block the rest of the snapshot.
        try:
            brief = close_brief(root, code, now)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, OverflowError, KeyError, AttributeError, RecursionError):
            brief = dict(status="invalid")
        result.setdefault("close_briefs", {})[code] = brief
    for key, load, path in (("watch", watch, root / "data/watch_state.json"),
                            ("research", research, root / "results/research_sync.json"),
                            ("daily", daily, root / "results/daily")):
        try:
            result[key] = load(path, now)
        except FileNotFoundError:
            result[key] = dict(status="missing")
        except (OSError, ValueError, TypeError, OverflowError, KeyError, AttributeError, RecursionError):
            result[key] = dict(status="invalid")
    return result


def health(data):
    states = {name: {k: v for k, v in data[name].items() if k in ("status", "at", "expires_at", "reason")}
              for name in ("watch", "daily")}
    ready = all(s["status"] == "ok" for s in states.values())
    sync = data["research"]
    states["research"] = {k: sync[k] for k in ("status", "at", "expires_at", "total", "usable", "blocked")
                          if k in sync}
    ready = ready and sync["status"] in ("missing", "ok")
    return dict(schema="prism.health.v1", generated=data["generated"], ready=ready, coverage=data["coverage"], **states)


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def export_json(root, target, now, study=None, *, paper=None):
    """Export only the filtered mobile summary, preserving source timestamps."""
    if not target.name.endswith(".prism.json"):
        raise ValueError("请使用 .prism.json 文件名")
    data = summary(root, now)
    if study is not None:
        data["study"] = study
    if paper:
        from prism_trader.mobile_paper import paper_accounts
        data["local_paper"] = paper_accounts(root, paper, now)
    payload = encode(data).encode("utf-8")
    if len(payload) > MAX_TRANSFER:
        raise ValueError("快照超过 2 MiB，请缩小自选范围")
    with open(target, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
        file.write(payload)
    return health(data)


def render(snapshot=None):
    page = TEMPLATE.read_text(encoding="utf8")
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    page = page.replace("SCRIPT_HASH", digest).replace("CONNECT_POLICY", "'none'" if snapshot else "'self'")
    return page.replace("SNAPSHOT_JSON", encode(snapshot).replace("<", "\\u003c"))


class Pairing:
    """One short-lived invitation and one revocable read-only session per process."""

    def __init__(self):
        self.lock = threading.Lock()
        self.code = "pt1_" + secrets.token_urlsafe(16)
        self.deadline = time.monotonic() + 300
        self.digest = None

    def exchange(self, header):
        with self.lock:
            if (not self.code or time.monotonic() >= self.deadline or
                    not secrets.compare_digest(header, ("Pair " + self.code).encode())):
                return None
            self.code = None
            key = secrets.token_urlsafe(32)
            self.digest = hashlib.sha256(("Bearer " + key).encode()).digest()
            self.deadline = time.monotonic() + 12 * 3600
            return key

    def authorized(self, header, *, revoke=False):
        with self.lock:
            if (self.digest is None or time.monotonic() >= self.deadline or
                    not secrets.compare_digest(self.digest, hashlib.sha256(header).digest())):
                return False
            if revoke:
                self.digest = None
            return True


def handler(root, token, study_provider=None, pairing=None, accounts=None, *, paper_access=None, quotes=None):
    grants = {}
    for spec in paper_access or ():
        name, _, code = spec.partition(":")
        if accounts is None or not name or not re.fullmatch(r"H[0-9]{3,6}", code):
            raise ValueError("模拟同步需要已存在的私人账户和策略编号，如 owner:H010")
        codes = grants.setdefault(accounts.account_id(name), [])
        if code in codes or len(codes) >= 10:
            raise ValueError("同一账户最多授权 10 个不重复的策略")
        codes.append(code)
    if (token or (pairing is None and accounts is None)) and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise ValueError("PRISM_MOBILE_TOKEN must be 32-128 URL-safe characters")
    from prism_trader.mobile_sync import transfer
    sync_key = secrets.token_bytes(32)
    home = render().encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, obj=None):
            body = home if obj is None else encode(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ("text/html" if obj is None else "application/json") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorization(self):
            auth = self.headers.get_all("Authorization", [])
            return auth[0].encode() if len(auth) == 1 else b""

        def do_GET(self):
            if self.path == "/":
                return self.reply(200)
            if accounts is not None and self.path == "/v1/account/devices":
                try:
                    result = accounts.devices(self.authorization())
                except sqlite3.Error:
                    return self.reply(503, {"error": "account_store_unavailable"})
                return self.reply(200, result) if result is not None else self.reply(401, {"error": "unauthorized"})
            if self.path not in ("/v1/summary", "/v1/health"):
                return self.reply(404, {"error": "not_found"})
            auth = self.authorization()
            account_id = None
            allowed = ((token and secrets.compare_digest(auth, ("Bearer " + token).encode()))
                       or (pairing and pairing.authorized(auth)))
            if not allowed and accounts is not None:
                try:
                    account_id = accounts.authenticated_id(auth)
                    allowed = account_id is not None
                except sqlite3.Error:
                    return self.reply(503, {"error": "account_store_unavailable"})
            if not allowed:
                return self.reply(401, {"error": "unauthorized"})
            data = summary(root, datetime.now(mobile.BJ))
            if self.path == "/v1/health":
                state = health(data)
                return self.reply(200 if state["ready"] else 503, state)
            if study_provider is not None:
                try:
                    study = study_provider()
                except (ValueError, OSError):
                    return self.reply(503, {"error": "study_unavailable"})
                data["study"] = {k: v for k, v in study.items() if k != "journal"}
                data["generated"] = datetime.now(mobile.BJ).isoformat()
            if account_id in grants:
                from prism_trader.mobile_paper import paper_accounts
                now = datetime.now(mobile.BJ)
                try:
                    rows = paper_accounts(root, grants[account_id], now)
                except ValueError:
                    return self.reply(503, {"error": "paper_unavailable"})
                data["paired_paper"] = {"account": account_id, "records": rows}
                data["generated"] = now.isoformat()
            if quotes is not None and account_id:
                feed = quotes.read(account_id)
                if feed:
                    data["paired_quotes"] = {"account": account_id, **feed}
                    data["generated"] = datetime.now(mobile.BJ).isoformat()
            versions = self.headers.get_all("X-Prism-Sync", [])
            if len(versions) == 1 and len(encode(data).encode()) <= MAX_TRANSFER:
                packet = transfer(data, versions[0], auth, sync_key)
                if packet is not data and len(encode(packet).encode()) <= MAX_TRANSFER:
                    data = packet
            return self.reply(200, data)

    class PairingHandler(Handler):
        def do_POST(self):
            if accounts is not None and self.path == "/v1/account/pair":
                lengths = self.headers.get_all("Content-Length", [])
                if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                        or not re.fullmatch(r"[0-9]{1,3}", lengths[0]) or not 0 < int(lengths[0]) <= 512):
                    return self.reply(400, {"error": "invalid_device"})
                try:
                    self.connection.settimeout(5)
                    payload = json.loads(self.rfile.read(int(lengths[0])).decode("utf-8"))
                    if not isinstance(payload, dict) or set(payload) != {"device"}:
                        raise ValueError("invalid device")
                    result = accounts.exchange(self.authorization(), payload["device"])
                except (ValueError, OSError, RecursionError):
                    return self.reply(400, {"error": "invalid_device"})
                except sqlite3.Error:
                    return self.reply(503, {"error": "account_store_unavailable"})
                return self.reply(200, result) if result is not None else self.reply(401, {"error": "unauthorized"})
            if pairing is None or self.path != "/v1/pair":
                return self.reply(404, {"error": "not_found"})
            key = pairing.exchange(self.authorization())
            if key is None:
                return self.reply(401, {"error": "unauthorized"})
            return self.reply(200, {"session": key})

        def do_DELETE(self):
            prefix = "/v1/account/devices/"
            if accounts is not None and self.path.startswith(prefix):
                target = self.path[len(prefix):]
                if not DEVICE_ID.fullmatch(target):
                    return self.reply(404, {"error": "not_found"})
                try:
                    result = accounts.revoke(self.authorization(), target)
                except sqlite3.Error:
                    return self.reply(503, {"error": "account_store_unavailable"})
                if result is None:
                    return self.reply(401, {"error": "unauthorized"})
                return self.reply(200, {"revoked": True}) if result else self.reply(404, {"error": "not_found"})
            if pairing is None or self.path != "/v1/pair":
                return self.reply(404, {"error": "not_found"})
            if not pairing.authorized(self.authorization(), revoke=True):
                return self.reply(401, {"error": "unauthorized"})
            return self.reply(200, {"revoked": True})

    return PairingHandler if pairing is not None or accounts is not None else Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--export", type=Path)
    actions.add_argument("--export-json", type=Path, metavar="FILE.prism.json",
                         help="导出个人版离线快照，不覆盖已有文件")
    actions.add_argument("--serve", action="store_true")
    actions.add_argument("--invite-account", metavar="NAME", help="为自托管账户生成一个新设备配对码")
    parser.add_argument("--account-db", type=Path, help="私有 SQLite 账户库路径")
    parser.add_argument("--port", type=int, default=8877)
    parser.add_argument("--pair", action="store_true", help="仅在交互终端生成一次性手机配对码")
    parser.add_argument("--quote-symbol", action="append", metavar="OWNER:SYMBOL",
                        help="仅在指定私人账户请求时读取已授权的长桥行情，默认关闭")
    parser.add_argument("--share-paper", action="append", metavar="OWNER:H010",
                        help="仅向指定的已配对私人账户同步本地模拟明细，可重复")
    parser.add_argument("--paper-account", action="append", metavar="H010",
                        help="仅离线导出指定本地模拟账户的明文现金、持仓和成交，可重复")
    parser.add_argument("--study", action="append", metavar="SYMBOL", help="增加研究面板，最多 6 个标的")
    parser.add_argument("--daily-file", type=Path, help="研究面板只读导入本地 CSV / Parquet 日线")
    parser.add_argument("--daily-source", help="研究面板行情库来源")
    parser.add_argument("--daily-adjust", choices=["ratio", "forward"], help="研究面板复权口径")
    parser.add_argument("--form", choices=["10-Q", "10-K", "8-K"], help="美股事件使用 SEC 历史申报")
    parser.add_argument("--weights", type=Path, help="指定本地组合权重，摘要会包含组合标的")
    parser.add_argument("--journal", type=Path, help="仅离线导出时加入日记复盘汇总")
    args = parser.parse_args()
    if args.quote_symbol and not (args.serve and args.account_db):
        parser.error("--quote-symbol 需要 --serve 和 --account-db")
    if args.share_paper and not (args.serve and args.account_db):
        parser.error("--share-paper 需要 --serve 和 --account-db")
    if args.paper_account and not args.export_json:
        parser.error("--paper-account 仅可用于 --export-json")
    if args.pair and (not args.serve or not sys.stderr.isatty()):
        parser.error("--pair 需要在交互终端配合 --serve 使用")
    if args.account_db is not None and not (args.serve or args.invite_account is not None):
        parser.error("--account-db 仅支持 --serve 或 --invite-account")
    if args.invite_account is not None:
        if args.account_db is None or not sys.stderr.isatty() or args.study or any(
                value is not None for value in (args.weights, args.journal, args.daily_file,
                                                 args.daily_source, args.daily_adjust, args.form)):
            parser.error("--invite-account 需要在交互终端配合 --account-db 使用，不可与研究选项一起使用")
        try:
            code = Accounts(args.account_db).invite(args.invite_account)
        except (ValueError, OSError, sqlite3.Error) as exc:
            parser.error(str(exc))
        print("账户配对码（5 分钟有效，请勿转发）", code, file=sys.stderr)
        return 0
    provider = None
    if args.journal and not args.export_json:
        parser.error("--journal 仅可用于 --export-json")
    if (args.weights or args.journal or args.form or args.daily_file or
            args.daily_source is not None or args.daily_adjust) and not args.study:
        parser.error("研究选项需要 --study")
    if args.study:
        if not (args.export_json or args.serve):
            parser.error("--study 仅支持 --serve 或 --export-json")
        from prism_trader.data.daily import daily_source
        from prism_trader.mobile_study import provider as make_provider
        try:
            daily = daily_source(args.daily_file, args.daily_source, args.daily_adjust)
            provider = make_provider(args.root, args.study, daily=daily, form=args.form,
                                     daily_file=args.daily_file if args.serve else None,
                                     weights=args.weights, journal=args.journal)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.export_json:
        try:
            study = provider() if provider else None
            state = export_json(args.root, args.export_json, datetime.now(mobile.BJ), study, paper=args.paper_account)
        except FileExistsError:
            parser.error("目标已存在，请更换文件名")
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(encode(state))
        if not state["ready"]:
            print("快照已导出，部分数据不可用，请在手机「我的 → 采集状态」中检查。", file=sys.stderr)
    elif args.serve:
        pairing = Pairing() if args.pair else None
        try:
            accounts = Accounts(args.account_db) if args.account_db is not None else None
            from prism_trader.mobile_quotes import QuoteFeed
            quotes = QuoteFeed(accounts, args.quote_symbol) if args.quote_symbol else None
            service = handler(args.root, os.environ.get("PRISM_MOBILE_TOKEN", ""), provider, pairing,
                              accounts, paper_access=args.share_paper, quotes=quotes)
        except (ValueError, OSError, sqlite3.Error) as exc:
            parser.error(str(exc))
        with ThreadingHTTPServer(("127.0.0.1", args.port), service) as http:
            if pairing:
                print("一次性配对码（5 分钟有效，请勿转发）", pairing.code, file=sys.stderr)
            print(f"http://127.0.0.1:{http.server_port}/", flush=True)
            http.serve_forever()
    else:
        data = summary(args.root, datetime.now(mobile.BJ))
        if args.check:
            state = health(data)
            print(encode(state))
            return int(not state["ready"])
        with args.export.open("x", encoding="utf8", newline="\n") as f:
            f.write(render(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
