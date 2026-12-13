"""冻结核验后的完整排名。研究候选、对照与无法评分的样本分开记录。"""
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import timedelta

from prism_trader import brief


def archive(path, snapshot, report, watch=()):
    raw = snapshot.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if report.get("sha256") != digest or not report["markets"]:
        raise ValueError("unverified snapshot")
    packet = json.loads(raw)
    now = brief.stamp(report["as_of"])
    cutoff = brief.stamp(packet["cutoff"])
    if not cutoff <= brief.stamp(packet["generated"]) <= now or now-cutoff > timedelta(hours=36):
        raise ValueError("invalid snapshot time")
    rows = []
    covered = set()
    for market, group in packet["markets"].items():
        covered.update(group["universe"])
        if report["markets"][market]["status"] != "ok":
            for sym in group["universe"]:
                reason = group.get("excluded", {}).get(sym, "market_paused")
                rows.append((digest, sym, None, "unscored", json.dumps(dict(reason=reason))))
            continue
        session, ranking = brief.rebuild(group, market, cutoff, now)
        for i, row in enumerate(ranking):
            sym = row["symbol"]
            if i == 0 or ranking[i-1]["score"] != row["score"]:
                rank = i+1
            card = brief.describe(row, group["evidence"][sym], rank)
            role = "candidate" if card["candidate"] else "control"
            if report["halted"]:
                role = "halted"
            evidence = dict(rank=rank, score=row["score"], factors=row["factors"], batch=card["batch"],
                            points=row["points"], risks=card["risks"])
            rows.append((digest, sym, session, role, json.dumps(evidence, allow_nan=False)))
    if not rows:
        raise ValueError("empty cohort")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                digest TEXT PRIMARY KEY, model TEXT, cutoff TEXT, generated TEXT, recorded TEXT);
            CREATE TABLE IF NOT EXISTS members(
                digest TEXT, symbol TEXT, session TEXT, role TEXT, evidence TEXT,
                PRIMARY KEY(digest,symbol));
            CREATE INDEX IF NOT EXISTS by_session ON members(symbol,session);
        """)
        for table in ("runs", "members"):
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS prevent_{table}_{op}
                    BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'append only'); END""")
        inserted = db.execute("INSERT INTO runs VALUES(?,?,?,?,?) ON CONFLICT(digest) DO NOTHING",
                              (digest, packet["model"], packet["cutoff"], packet["generated"], report["as_of"])).rowcount
        if inserted:
            db.executemany("INSERT INTO members VALUES(?,?,?,?,?)", rows)
        counts = Counter(r[0] for r in db.execute("SELECT role FROM members WHERE digest=?", (digest,)))
    return dict(digest=digest, inserted=bool(inserted), counts=dict(counts),
                watch_outside_screen=sorted(set(watch)-covered))
