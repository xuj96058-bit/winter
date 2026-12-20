"""One serializable calendar for A3, the multi-timeframe simulator and the research lab.

History is never discarded. A hold is an exclusive pre-registration, not an observation.
Only a never-opened hold can be released. A crash after the first read burns that role.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import json
import re
import sqlite3

from runtime import storage_root
from .. import intraday_store
from ..strategy_rsi import journal


def _symbol(value):
    clean = str(value).upper().removeprefix("US.").removesuffix(".US").replace(".", "-")
    return clean if re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", clean) else ""


def _window(lo, hi):
    if date.fromisoformat(lo) > date.fromisoformat(hi):
        raise ValueError("研究期間不成立。")
    return lo, hi


def _append(db, run, symbol, lo, hi, role):
    sym = _symbol(symbol)
    if sym:
        db.execute("INSERT OR IGNORE INTO a3_external VALUES (?,?,?,?,?)",
                   (run, sym, *_window(lo, hi), role))


def sync(db):
    """Backfill the old ledgers in the caller's transaction, without reading scores."""
    from ..quant_science import exposures
    root=storage_root()
    for record in (*exposures.factor_windows(root),*exposures.archived(root)):
        _append(db,*record)
    path = intraday_store._location()
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=8)) as old:
            if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research'").fetchone():
                columns = {r[1] for r in old.execute("PRAGMA table_info(research)")}
                sql = """
                     SELECT id,symbol,first_day,last_day,json_extract(CAST(result AS TEXT),'$.splits')
                     FROM research""" if {"id","result"}<=columns else (
                     "SELECT rowid,symbol,first_day,last_day,NULL FROM research")
                for rid, sym, lo, hi, parts in old.execute(sql):
                    rid = "intraday-"+str(rid)
                    _append(db, rid, sym, lo, hi, "old_final")
                    for role, span in json.loads(parts or "{}").items():
                        if role in ("train", "validation"):
                            _append(db, rid, sym, span["start"], span["end"], "old_"+role)
    path = storage_root()/"data"/"commander"/"winter_lab.sqlite3"
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=8)) as old:
            if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='periods'").fetchone():
                for job, s, a, b in old.execute("SELECT job,ticker,start,end FROM periods"):
                    _append(db, "lab-"+job, s, a, b, "lab_final")


def rows(db):
    return [dict(r) for r in db.execute("""
        SELECT run,symbol,lo,hi,role FROM seen UNION ALL
        SELECT run,symbol,lo,hi,role FROM a3_external UNION ALL
        SELECT run,symbol,lo,hi,'reserved_'||role AS role FROM a3_holds""")]


def snapshot():
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        sync(db)
        return rows(db)


def _hits(db, symbol, lo, hi):
    return db.execute("""SELECT run,role FROM (
         SELECT run,symbol,lo,hi,role FROM seen UNION ALL
         SELECT run,symbol,lo,hi,role FROM a3_external UNION ALL
         SELECT run,symbol,lo,hi,'reserved_'||role AS role FROM a3_holds)
         WHERE symbol=? AND lo<=? AND hi>=?""", (_symbol(symbol), hi, lo)).fetchall()


def check(db, rid, symbol, span, role):
    lo, hi = _window(span["start"], span["end"])
    locked = db.execute("SELECT 1 FROM a3_holds WHERE run=? LIMIT 1", (rid,)).fetchone()
    if locked and not db.execute("""SELECT 1 FROM a3_holds WHERE run=? AND symbol=? AND lo=? AND hi=? AND role=?""",
                                 (rid, _symbol(symbol), lo, hi, role)).fetchone():
        return "實際研究與事先保留的樣本不符。"
    for owner, used in _hits(db, symbol, lo, hi):
        if owner == rid and used == "reserved_"+role:
            continue
        if used.startswith("reserved_"):
            return f"{symbol} 與另一項研究預留區間重疊，不能開啟。"
        if role in ("final", "forward") or (locked and role in ("validation", "witness") and
                                             (owner != rid or used != role)):
            return f"{symbol} 的獨立樣本與過往用途重疊，保留紀錄，未重開。"
        if locked and used in ("factor_lab","quant_lab") and owner!=rid:
            return f"{symbol} 的研究日期已在其他因子或量化部門使用。"
        if used in ("final", "old_final", "lab_final", "witness", "forward") and owner != rid:
            return f"{symbol} 含先前封存的最終期，不回流給策略生成器。請另選期間。"
        if role == "train" and used in ("validation", "old_validation", "lab_validation") and locked:
            return f"{symbol} 曾作驗證，不能回流長期研究。"
    return ""


def span_for(periods,role,warmup):
    part=periods["validation" if role=="witness" else role]
    if not warmup or role=="train":
        return part
    from datetime import date,timedelta
    # Only already-closed observations can bridge the gap. There are no entries, labels or P&L in it.
    if role=="witness":
        start=periods["train"]["start"]
    else:
        prior=periods["train" if role=="validation" else "validation"]["end"]
        start=str(date.fromisoformat(prior)+timedelta(days=1))
    return dict(start=start,end=part["end"])


def reserve(db, rid, periods, symbols, witnesses, *, fresh=True,warmup=False):
    """Under BEGIN IMMEDIATE. Temporal freshness is measured separately from symbol disjointness."""
    sync(db)
    prior = rows(db)
    if set(symbols) & set(witnesses) or not symbols or not witnesses:
        raise ValueError("需要獨立於開發股票池的交叉驗證標的。")
    if not periods["train"]["end"] < periods["validation"]["start"] <= periods["validation"]["end"] < periods["final"]["start"]:
        raise ValueError("分段重疊，拒絕預留。")
    records = []
    for role in ("train", "validation", "final", "witness"):
        part = span_for(periods,role,warmup)
        lo, hi = _window(part["start"], part["end"])
        for s in witnesses if role == "witness" else symbols:
            if not _symbol(s):
                raise ValueError("研究只允許已核對的美股代號。")
            used = _hits(db, s, lo, hi)
            if used and (fresh or role != "train" or any(r[1]!="train" for r in used)):
                raise ValueError(f"{s} 與已用或預留的樣本重疊，需要另選。")
            records.append((rid, _symbol(s), lo, hi, role, journal.utc()))
    db.executemany("INSERT INTO a3_holds VALUES(?,?,?,?,?,?)", records)
    return {role: not any(r["lo"]<=p["end"] and r["hi"]>=p["start"] for r in prior)
            for role, p in periods.items()}


def lab(root, run, symbols, periods):
    """Do not merge a detached lab or a different installation's research history."""
    from pathlib import Path
    from .. import research_budget
    if root is None:
        return False
    folder=Path(root).resolve()
    if folder not in {(storage_root()/"data"/"commander").resolve(),research_budget._file(None).resolve().parent}:
        return False
    return legacy(run,symbols,periods,replay=True)


def legacy(run, symbols, periods, *, replay=False):
    """Guard legacy engines *before* feature work. Legacy replays stay explicitly labelled."""
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        sync(db)
        overlap = False
        for s in symbols:
            if not _symbol(s):
                continue
            for role, (lo, hi) in periods.items():
                for owner, seen in _hits(db, s, lo, hi):
                    if owner==run and seen==role and not role.endswith("_final"):
                        continue
                    if seen.startswith("reserved_") or seen in ("final", "witness", "forward"):
                        raise ValueError(f"{s} 涉及 A3 已保留或封存樣本，不允許重播。")
                    if seen in ("lab_final","old_final") and not replay:
                        raise ValueError(f"{s} 已作獨立測試，不可用作開發。")
                    if role.endswith("_final"):
                        overlap = True
                _append(db, run, s, lo, hi, role)
        return overlap


def audit(rid):
    doc = journal.load(rid)
    prior = [r for r in snapshot() if r["run"] != rid and r["symbol"] in doc["plan"]["symbols"]]
    return {k: [r for r in prior if r["lo"] <= v["end"] and r["hi"] >= v["start"]]
            for k, v in doc.get("periods", {}).items()}
