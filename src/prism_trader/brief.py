"""盘后研究简报。只消费已有快照，不生成交易信号。"""
import argparse
import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

from prism_trader import screen
from prism_trader.minutes import market_zone

LABELS = dict(momentum_20="20 日涨跌", momentum_60="60 日涨跌", volatility_20="日波动率",
              profit_assets="净利润 / 资产", cashflow_assets="经营现金流 / 资产",
              liabilities_assets="负债 / 资产")
NAMES = {"HK": "港股", "US": "美股"}
BJ = timezone(timedelta(hours=8))


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("missing timezone")
    return dt


def rebuild(group, market, cutoff, now):
    symbols = screen.universe(json.dumps(group["universe"]).encode())
    if any(not s.endswith("." + market) for s in symbols):
        raise ValueError("market mismatch")
    zone = market_zone(next(iter(symbols)))
    days = [date.fromisoformat(x) for x in group["sessions"]]
    if len(days) != 61 or days != sorted(set(days)) or days[-1] >= cutoff.astimezone(zone).date():
        raise ValueError("invalid calendar")
    if (now.astimezone(zone).date()-days[-1]).days > 4:
        raise ValueError("old session")
    rows = {}
    for sym, cik in symbols.items():
        entry = group["evidence"][sym]
        annual = entry["annual"]
        if stamp(annual["observed"]) > cutoff or annual["cik"] != cik:
            raise ValueError("financial identity or time")
        bars = dict(zip(days, entry["close_volume"], strict=True))
        moves = entry.get("moves", [])
        # 仅重放原筛选已保存的异常复核结果，禁止重新联网。
        verified = {}
        for move in moves:
            if move["confirmed"] is not True or not math.isfinite(move["yahoo"]):
                raise ValueError("unconfirmed move")
            start, end = date.fromisoformat(move["start"]), date.fromisoformat(move["end"])
            verified.setdefault(start, 1.0)
            verified[end] = verified[start]*(1+move["yahoo"])
        audit = []
        rows[sym] = screen.factors(annual, bars, days, cutoff.astimezone(zone).date(), sym, audit,
                                   lambda *_: verified)
        if [(m["start"], m["end"]) for m in moves] != [(m["start"], m["end"]) for m in audit]:
            raise ValueError("move mismatch")
    ranking = screen.rank(rows)
    if not ranking or ranking != group["ranking"]:
        raise ValueError("rank mismatch")
    return days[-1].isoformat(), ranking


def describe(row, entry, position):
    values = row["factors"]
    points = row["points"]
    if not all(math.isfinite(x) for x in values.values()):
        raise ValueError("nonfinite")
    best = [LABELS[k] for k in points if points[k] == max(points.values()) and points[k] > 50]
    reasons = []
    for key in ("momentum_20", "momentum_60", "profit_assets", "cashflow_assets"):
        if values[key] <= 0:
            reasons.append(LABELS[key] + "非正")
    risks = list(reasons)
    if entry.get("moves"):
        risks.append("出现过单日超 30% 波动，已复核")
    if points["volatility_20"] == 0:
        risks.append("组内波动最高")
    if points["liabilities_assets"] == 0:
        risks.append("组内负债率最高")
    return dict(rank=position, symbol=row["symbol"], score=row["score"], factors=values,
                fiscal_end=entry["annual"]["end"], batch=entry["annual"]["batch"],
                strengths=best, risks=risks, candidate=position == 1 and not reasons)


def event_note(root, symbol, now):
    from prism_trader.watch.insights import explain

    if not root or not (root / "observations.sqlite").is_file():
        return "未接入事件归档"
    try:
        archive = explain(root, symbol, 10, now.timestamp())
        for row in archive["events"]:
            if row["timing"] == "timely" and now-stamp(row["published"]) <= timedelta(days=1):
                source = {"sec_match": "SEC 申报元数据一致", "same_provider_match": "同一供应商记录一致",
                          "metadata_difference": "来源差异待核", "time_difference": "时间差异待核"}
                label = source.get(row["evidence"]["metadata"], "未经独立核对")
                return f"{row['topic']} · {label} · {row['id'][:12]}"
        return "最近归档中无及时发现的近 24 小时事件"
    except Exception:
        return "事件归档不可用"


def build(path, now, forward=None, halted=False, data_dir=None):
    if now.tzinfo is None:
        raise ValueError("timezone required")
    forward = forward or {}
    result = dict(as_of=now.astimezone(BJ).isoformat(), signals=forward.get("signals"),
                  settlement_issues=len(forward.get("issues", [])), halted=halted,
                  markets={}, candidates=[], state="没有筛选快照")
    if halted is None:
        result["state"] = "熔断状态未知，暂停复核排名"
        return result
    if path is None:
        return result
    try:
        raw = path.read_bytes()
        data = screen.sec._parse(raw)
        result["sha256"] = hashlib.sha256(raw).hexdigest()
        cutoff, generated = stamp(data["cutoff"]), stamp(data["generated"])
        if data["model"] != "peer-v1" or data["directions"] != screen.DIRECTION:
            raise ValueError("model")
        if not cutoff <= generated <= now or now-cutoff > timedelta(hours=36):
            result["state"] = "快照超过 36 小时或时间异常"
            return result
        result["expires_at"] = (cutoff + timedelta(hours=36)).isoformat()
        groups = data["markets"]
        if not groups or not set(groups) <= NAMES.keys():
            raise ValueError("markets")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        result["state"] = "快照不可用"
        return result
    for market in groups:
        group = groups[market]
        try:
            if group["status"] != "ok" or group["excluded"]:
                result["markets"][market] = dict(status="样本不足或有排除项", rows=[])
                continue
            end, ranking = rebuild(group, market, cutoff, now)
            rows = []
            for i, row in enumerate(ranking):
                rank = i+1 if not i or row["score"] != ranking[i-1]["score"] else rows[-1]["rank"]
                if rank > 3:
                    break
                card = describe(row, group["evidence"][row["symbol"]], rank)
                card["candidate"] = card["candidate"] and not halted
                card["event"] = event_note(data_dir, row["symbol"], now)
                rows.append(card)
            result["markets"][market] = dict(status="ok", session=end, size=len(ranking), rows=rows)
            result["candidates"].extend(r["symbol"] for r in rows if r["candidate"])
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, OSError):
            result["markets"][market] = dict(status="时间、行情或评分复核未通过", rows=[])
    result["state"] = "已复核" if all(g["rows"] for g in result["markets"].values()) else "部分或全部市场暂停"
    return result


def headline(data):
    if data["halted"] is None:
        return "模拟盘熔断状态未知，暂停列出候选"
    if data["halted"]:
        return "模拟盘已熔断，暂停列出候选"
    if data["candidates"]:
        return "研究候选 · " + "、".join(data["candidates"])
    if not any(g["rows"] for g in data["markets"].values()):
        return "数据不足，暂停排名"
    return "今日没有符合条件的研究候选"


def attach_replay(data, path):
    if path is not None:
        from prism_trader.paper.decision_brief import read
        data["research"] = read(path, stamp(data["as_of"]).date())


def lines(data):
    yield headline(data)
    yield data["state"] + "。评分尚未通过完整前瞻验证，仅供研究。"
    if research := data.get("research"):
        yield research["title"]
        yield from research["items"]
        yield research["note"]
    for market, g in data["markets"].items():
        yield NAMES[market] + " · " + g.get("session", g["status"])
        for r in g["rows"]:
            strengths = "、".join(r["strengths"]) or "无明显优势"
            risks = "、".join(r["risks"]) or "仍需核对行业与财报口径"
            yield f"  #{r['rank']} {r['symbol']} {r['score']:.2f} 分 · {strengths} · {risks}"

def page(data):
    parts = []
    if research := data.get("research"):
        parts.append(f'<h2>{escape(research["title"])}</h2>')
        parts.extend(f'<article>{escape(item)}</article>' for item in research["items"])
        parts.append(f'<p class="risk">{escape(research["note"])}</p>')
    for market, group in data["markets"].items():
        title = NAMES[market]
        if not group["rows"]:
            parts.append(f'<h2>{title}</h2><p>{escape(group["status"])}</p>')
            continue
        parts.append(f'<h2>{title} <small>{group["session"]} 收盘 · {group["size"]} 只</small></h2>')
        for row in group["rows"]:
            f = row["factors"]
            metrics = "".join(f"<div>{label}<b>{f[k]:.2%}</b></div>" for k, label in LABELS.items())
            why = "、".join(row["strengths"]) or "无明显优势"
            risk = "、".join(row["risks"]) or "仍需核对行业与财报口径"
            badge = "研究候选" if row["candidate"] else "观察"
            parts.append(f"""<article><header>#{row['rank']}　{escape(row['symbol'])}
                <em>{badge}</em><strong>{row['score']:.2f} 分</strong></header>
                <section>{metrics}</section><p>相对优势　{escape(why)}</p>
                <p class="risk">需留意　{escape(risk)}</p><p>事件　{escape(row["event"])}</p><small>财年末 {escape(row['fiscal_end'])}</small></article>""")
    signals = "未载入盯盘前瞻账本" if data["signals"] is None else f"盯盘前瞻账本已记录 {data['signals']} 条信号"
    if data["settlement_issues"]:
        signals += f"，{data['settlement_issues']} 条结算异常"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>Prism · 每日研究简报</title><style>
*{{box-sizing:border-box}}body{{margin:auto;max-width:840px;background:#f2f5f4;color:#173339;
font:15px/1.6 system-ui,sans-serif;padding:24px 15px;font-variant-numeric:tabular-nums}}
main,article{{border-radius:14px;padding:18px 22px}}main{{background:#113c40;color:white}}
h1{{font-size:clamp(21px,4vw,30px);margin:14px 0 5px}}h2{{margin:26px 4px 9px}}
small{{font-size:13px;font-weight:400;opacity:.8}}article{{background:white;margin-bottom:12px}}
header{{font-size:18px;font-weight:650}}strong{{float:right;color:#11655d}}
em{{color:#11655d;background:#e2f2ed;font:12px system-ui;padding:3px 6px;margin-left:8px}}
section{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:12px 0;
padding:12px 0;border-block:1px solid #dae5e1;color:#516668;font-size:12px}}
b{{display:block;font-size:17px;color:#173339}}p{{margin:6px 0}}.risk{{color:#8b401f}}
footer{{font-size:13px;margin:22px 4px}}@media(max-width:440px){{article{{padding:14px}}
section{{grid-template-columns:repeat(2,1fr)}}header{{font-size:15px}}}}
</style><body><main><small>PRISM　/　每日研究简报　{data['as_of'][:16].replace('T',' ')} 北京时间</small>
<h1>{escape(headline(data))}</h1><p>{escape(data['state'])}。六因子排名尚未完成前瞻验证。</p></main>
{''.join(parts)}<footer><p>{escape(signals)}。低吸和突破信号的表现不可用于推算排名胜率。</p>
<p>仅列各市场前三名，保留并列。组内第一且 20 日及 60 日涨幅、净利润、经营现金流均为正，才列为研究候选。
分数仅比较同组股票，行业和财年不同会影响可比性。静态快照不随行情更新，不生成交易指令。</p></footer></body></html>"""


def latest(folder):
    return max((p for p in folder.glob("*.json") if p.stem.endswith("Z") and
                p.stem.replace("T", "").removesuffix("Z").isdigit()), default=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, help="只读 shadow 回放 JSON")
    parser.add_argument("--screen", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()
    report = build(args.screen or latest(Path("results/screens")), datetime.now(timezone.utc), data_dir=args.data)
    attach_replay(report, args.replay)
    with args.out.open("x", encoding="utf8") as f:
        f.write(page(report))
    print(json.dumps(report, allow_nan=False))
    return int(report["state"] != "已复核")


if __name__ == "__main__":
    raise SystemExit(main())
