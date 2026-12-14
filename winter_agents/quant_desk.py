"""Versioned research-only ledger, one-use archive gate and bounded offline rounds."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib

import pandas as pd

from . import a1, quant_agents as agents, quant_committee as c


@contextmanager
def _db(path):
    file = Path(path) if path else a1.PRIVATE/"quant_research_v1.sqlite3"
    file.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(file, timeout=20)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS journal(
            seq INTEGER PRIMARY KEY, ts TEXT, action TEXT, slot TEXT UNIQUE, body BLOB, digest TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS head (id INTEGER PRIMARY KEY, n INTEGER, digest TEXT)")
        db.execute("INSERT OR IGNORE INTO head VALUES(1,0,'')")
        yield db


def _hash(prev, n, ts, action, slot, body):
    return c.digest([prev, n, ts, action, slot, sha256(body).hexdigest()])


def _read(db):
    entries, prev = [], ""
    for n, ts, action, slot, body, mac in db.execute("SELECT * FROM journal ORDER BY seq"):
        if n != len(entries)+1 or mac != _hash(prev, n, ts, action, slot, body):
            raise ValueError("研究日誌指紋不符，已停止使用。")
        entries.append(dict(seq=n, time=ts, action=action, slot=slot, sha256=mac, data=json.loads(zlib.decompress(body))))
        prev = mac
    if db.execute("SELECT n,digest FROM head WHERE id=1").fetchone() != (len(entries), prev):
        raise ValueError("研究日誌不完整。")
    return entries


def _append(db, action, slot, data):
    n, prev = db.execute("SELECT n,digest FROM head WHERE id=1").fetchone()
    ts = datetime.now(timezone.utc).isoformat()
    body = zlib.compress(c.encode(data))
    mac = _hash(prev, n+1, ts, action, slot, body)
    db.execute("INSERT INTO journal VALUES(?,?,?,?,?,?)", (n+1, ts, action, slot, body, mac))
    db.execute("UPDATE head SET n=?,digest=? WHERE id=1", (n+1, mac))
    return mac


def history(path=None):
    with _db(path) as db:
        return _read(db)


def _slot():
    return "family-"+c.digest(c.protocol())


def current(entries):
    return next((e["data"] for e in entries if e["slot"] == _slot()), None)


def trials(entries, doc):
    key = c.digest(doc)
    return [e["data"] for e in entries if e["action"]=="trial" and e["data"]["parent_sha256"]==key]


def research(path=None, progress=None):
    doc = c.run(progress)
    key = _slot()
    with _db(path) as db:
        entries = _read(db)
        old = current(entries)
        if old is None:
            _append(db, "family", key, doc)
        elif c.digest(old) != c.digest(doc):
            raise ValueError("同一版本未能重現研究。")
        else:
            _append(db, "replication", None, dict(family=key, digest=c.digest(doc)))
    return doc


def _reservation(entries):
    # Fix the market and calendar independently of researcher, code or rule names.
    return next((e for e in entries if e["slot"]=="archive-2025-01-01"), None)


def gate(entries):
    if _reservation(entries):
        return "consumed", []
    doc = current(entries)
    if doc is None:
        return "missing", []
    if any(e["action"]=="start" and e["data"]["family"]==_slot() for e in entries):
        return "adaptive", []
    names = [k for k,v in doc["strategies"].items() if v["decision"]=="eligible_for_holdout"]
    return ("eligible" if names else "blocked"), names


def unlock(path=None):
    # Commit consumption before reading results. Failure never issues a second ticket.
    with _db(path) as db:
        entries = _read(db)
        status, names = gate(entries)
        if status != "eligible":
            raise ValueError("歷史留出不可開封 · "+status)
        doc = current(entries)
        ticket = _append(db, "seal", "archive-2025-01-01", dict(names=names, digest=c.digest(doc)))
    try:
        result = c.open_archive(doc, names)
    except Exception:
        with _db(path) as db:
            _read(db)
            _append(db, "failed", None, dict(ticket=ticket, reason="archive_unavailable"))
        raise
    with _db(path) as db:
        _read(db)
        _append(db, "archive", ticket, result)
    return result


def next_kind(entries, doc):
    seen = trials(entries, doc)
    order = list(c.RULES)
    counts = {k:sum(r["kind"]==k for r in seen) for k in order}
    possible = [k for k in order if counts[k] < (3 if k=="rotation" else 4)]
    if not possible:
        return None
    return min(possible, key=lambda k:(counts[k], doc["strategies"][k]["decision"]=="reject", order.index(k)))


def _selection(doc, past, result):
    panel = pd.DataFrame(doc["returns"], index=pd.to_datetime(doc["dates"]))
    for i, record in enumerate([*past, result]):
        panel["additional_"+str(i)] = record["candidate_returns"]
    count = len(panel.columns)
    distinct = panel.T.drop_duplicates().T
    selected = panel.columns[-1]
    if selected not in distinct:
        return dict(status="duplicate", passes=False, total_trials=count)
    out = c.stats.assess(distinct, total_trials=count, selected=selected)
    return {k:v for k,v in out.items() if k not in ("walk_forward","strategies")}


def experiment(kind=None, *, mode="rules", key=None, path=None):
    with _db(path) as db:
        entries = _read(db)
        doc = current(entries)
        if doc is None:
            raise ValueError("請先重建策略庫。")
        kind = kind or next_kind(entries, doc)
        if kind not in c.RULES:
            raise ValueError("已完成此版研究假設。")
        done = {e["slot"] for e in entries if e["action"] in ("trial","failed")}
        now = datetime.now(timezone.utc)
        if any(e["action"]=="start" and e["data"]["family"]==_slot() and e["sha256"] not in done
               and (now-datetime.fromisoformat(e["time"])).total_seconds()<900 for e in entries):
            raise ValueError("已有一輪研究進行中。")
        past = trials(entries, doc)
        ticket = _append(db, "start", None, dict(family=_slot(), kind=kind, engine=mode))
    try:
        result = agents.challenge(doc, kind, mode=mode, key=key, previous=past)
        with _db(path) as db:
            seen = trials(_read(db), doc)
            if any(r["researcher"]["tool"]==result["researcher"]["tool"] and r["kind"]==kind for r in seen):
                raise ValueError("此研究已完成。")
            result["statistics"] = _selection(doc, seen, result)
            result["ticket"] = ticket
            result["trial_count"] = len(doc["returns"])+len(seen)+1
            _append(db, "trial", ticket, result)
    except Exception as error:
        with _db(path) as db:
            _read(db)
            _append(db, "failed", ticket, dict(kind=kind, reason=type(error).__name__))
        raise
    return result


def cycle(*, mode="rules", path=None, batch=24):
    """One resumable quantum per tick. An unattended invocation cannot use a paid model."""
    if mode not in ("rules", "local") or type(batch) is not int or not 1 <= batch <= 48:
        raise ValueError("只允許本機有限研究。")
    from . import quant_factor_lab as factors
    entries = history(path)
    doc = current(entries)
    if doc is None:
        doc = research(path)
        entries = history(path)
    cache = {"output_dir":Path(path).parent/"quant_factor_lab"} if path else {}
    factor = factors.report(**cache)
    if factor["pending"]:
        factor = factors.run_batch(limit=batch, **cache)
    kind = next_kind(entries, doc)
    result = experiment(kind, mode=mode, path=path) if kind else {}
    summary = dict(complete=not factor["pending"] and next_kind(history(path), doc) is None,
                   kind=kind, decision=result.get("decision"), remaining_factors=factor["pending"],
                   evaluated=factor["evaluated"], eligible=factor["eligible"], run_id=factor["run_id"],
                   trial_count=len(doc["returns"])+len(trials(history(path),doc)), cloud_usd=0,
                   execution_authorized=False)
    with _db(path) as db:
        _read(db)
        _append(db, "round", None, summary)
    return summary
