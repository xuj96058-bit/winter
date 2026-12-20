"""Durable job/experience journal and irreversible holdout consumption registry."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from runtime import try_file_lock
from .. import intraday_store
from ..lab_data_sources import canonical, digest, _write
from . import mandate, sources

TERMINAL = ("completed","cancelled","failed","expired","blocked")
CATEGORIES = ("objective","strategy","experiment","failure","success","method")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _id(rid):
    if not isinstance(rid,str) or not re.fullmatch("sr-[0-9a-f]{32}",rid):
        raise ValueError("研究編號無效。")
    return rid


def folder(rid):
    return sources.root() / "runs" / _id(rid)


@contextmanager
def connection():
    parent = sources.root()
    parent.mkdir(exist_ok=True,parents=True)
    with closing(sqlite3.connect(parent/"research.sqlite3",timeout=15)) as db,db:
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
          id TEXT PRIMARY KEY, created TEXT NOT NULL, updated TEXT NOT NULL, state TEXT NOT NULL,
          mode TEXT NOT NULL, goal TEXT NOT NULL, phase TEXT NOT NULL, stage INTEGER NOT NULL,
          limit_n INTEGER NOT NULL, request TEXT NOT NULL DEFAULT '', result TEXT, doc BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events(
          seq INTEGER PRIMARY KEY, id TEXT, ts TEXT, phase TEXT, note TEXT
        );
        CREATE TABLE IF NOT EXISTS seen(
          run TEXT,symbol TEXT,lo TEXT,hi TEXT,role TEXT,frozen TEXT,ts TEXT,
          PRIMARY KEY(run,symbol,lo,hi,role)
        );
        CREATE INDEX IF NOT EXISTS check_overlap ON seen(symbol,lo,hi);
        CREATE TABLE IF NOT EXISTS a3_holds(
          run TEXT, symbol TEXT, lo TEXT, hi TEXT, role TEXT, ts TEXT,
          PRIMARY KEY(run,symbol,lo,hi,role)
        );
        CREATE INDEX IF NOT EXISTS a3_overlap ON a3_holds(symbol,lo,hi);
        CREATE TABLE IF NOT EXISTS a3_external(
          run TEXT, symbol TEXT, lo TEXT, hi TEXT, role TEXT,
          PRIMARY KEY(run,symbol,lo,hi,role)
        );
        CREATE INDEX IF NOT EXISTS a3_ext_overlap ON a3_external(symbol,lo,hi);
        CREATE TABLE IF NOT EXISTS memories(
          run TEXT, category TEXT, key TEXT, payload BLOB, ts TEXT,
          PRIMARY KEY(run,category,key)
        );
        CREATE TABLE IF NOT EXISTS methods(
          id TEXT PRIMARY KEY, scope TEXT, parent TEXT, origin TEXT, state TEXT, weights BLOB,
          born TEXT, changed TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS live_method ON methods(scope) WHERE state='active';
        CREATE TABLE IF NOT EXISTS challenges(
          method TEXT, run TEXT, contrast REAL, overlap TEXT, tested TEXT,
          PRIMARY KEY(method,run)
        );
        """)
        yield db


@contextmanager
def research_slot():
    """One resource-intensive study at a time across the workbench and the A3 service."""
    parent=sources.root()/"continuous"
    parent.mkdir(exist_ok=True,parents=True)
    with try_file_lock(parent/"compute.lock") as acquired:
        yield acquired


@contextmanager
def lock(rid):
    where = folder(rid)
    where.mkdir(exist_ok=True,parents=True)
    with try_file_lock(where/"job.lock") as acquired:
        yield acquired


def create(plan,uploads=None,*,bind=None):
    plan = mandate.create(**plan)
    if plan["source"]=="csv" and (not isinstance(uploads,dict) or set(uploads)!=set(plan["symbols"])):
        raise ValueError("每隻股票需要一個 CSV，每檔至多 20 MiB。")
    if plan["source"]!="csv" and uploads:
        raise ValueError("資料來源與檔案不符。")
    rid = "sr-"+uuid4().hex
    stamp = utc()
    doc = dict(id=rid,created=stamp,plan=plan,plan_hash=mandate.fingerprint(plan),state="ready",
               execution_authorized=False,elapsed=0.,phase="等待開始",attempts=[],validations=[],
               final=None,decision=None,files={},uploads={})
    for s,raw in (uploads or {}).items():
        if not isinstance(raw,bytes) or not 0<len(raw)<=20*1024*1024:
            raise ValueError("CSV 超過 20 MiB 或為空。")
        doc["uploads"][s] = digest(raw)
        _write(folder(rid)/"inputs"/(s+".csv"),raw)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if bind is not None:
            bind(db,doc)
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,'',NULL,?)",
                   (rid,stamp,stamp,"ready",plan["mode"],plan["goal"],doc["phase"],0,plan["max_rounds"],canonical(doc)))
        db.execute("INSERT INTO events(id,ts,phase,note) VALUES(?,?,?,?)",
                   (rid,stamp,"目標",mandate.scope(plan)))
        db.execute("INSERT INTO memories VALUES(?,?,?,?,?)",
                   (rid,"objective","mandate",canonical(dict(goal=plan["goal"],scope=mandate.scope(plan),
                                                               plan_hash=doc["plan_hash"])),stamp))
    return rid


def save(doc, phase, note="", *, state="running", memories=()):
    rid = _id(doc["id"])
    doc.update(phase=phase,state=state,updated=utc())
    if (mandate.fingerprint(doc["plan"])!=doc["plan_hash"] or doc.get("execution_authorized") is not False):
        raise ValueError("已鎖定的任務被改動。")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""UPDATE tasks SET updated=?,state=?,phase=?,stage=?,result=?,doc=?
                   WHERE id=? AND state NOT IN ('completed','cancelled','expired','blocked','failed')""",
                   (doc["updated"],state,phase,len(doc["attempts"]),(doc.get("decision") or {}).get("status"),
                    canonical(doc),rid))
        if changed.rowcount!=1:
            raise ValueError("研究紀錄已結束或不存在。")
        if note:
            db.execute("INSERT INTO events(id,ts,phase,note) VALUES(?,?,?,?)",(rid,doc["updated"],phase,note))
        for category,key,value in memories:
            if category not in CATEGORIES:
                raise ValueError("未知研究記憶。")
            db.execute("INSERT OR IGNORE INTO memories VALUES(?,?,?,?,?)",(rid,category,key,canonical(value),utc()))


def artifact(doc,name,raw):
    if not re.fullmatch(r"(?:train|validation|final|program|method)-[a-z0-9_-]{1,40}\.(?:json|py)",name):
        raise ValueError("研究檔案名稱無效。")
    binary = raw if isinstance(raw,bytes) else canonical(raw)
    _write(folder(doc["id"])/name,binary)
    doc["files"][name] = digest(binary)


def read_file(doc,name):
    if name not in doc["files"] or not re.fullmatch(r"[a-z0-9_-]+\.(?:py|json)",name):
        raise ValueError("研究檔案未登記。")
    data = (folder(doc["id"])/name).read_bytes()
    if digest(data)!=doc["files"][name]:
        raise ValueError("研究檔案指紋不符。")
    return data


def load(rid):
    with connection() as db:
        row = db.execute("SELECT doc FROM tasks WHERE id=?",(_id(rid),)).fetchone()
    if not row:
        raise ValueError("找不到研究紀錄。")
    doc = json.loads(row[0])
    if (doc["id"]!=rid or doc["execution_authorized"] is not False or
            mandate.fingerprint(doc["plan"])!=doc["plan_hash"] or mandate.create(**doc["plan"])!=doc["plan"]):
        raise ValueError("研究紀錄損壞或目標已變更。")
    return doc


def events(rid):
    with connection() as db:
        return [dict(r) for r in db.execute("SELECT ts,phase,note FROM events WHERE id=? ORDER BY seq",(_id(rid),))]


def recent_chan_draft():
    """A reference for explicit reuse. Never restore consent, code, or a previous result."""
    with connection() as db:
        row=db.execute("""WITH saved AS (
              SELECT id,rowid AS seq,CAST(doc AS TEXT) AS data FROM tasks WHERE state='completed')
              SELECT id FROM saved WHERE json_extract(data,'$.plan.basis')='chan'
              AND length(json_extract(data,'$.plan.draft_id'))>0
              AND length(json_extract(data,'$.plan.draft_text'))>0 ORDER BY seq DESC LIMIT 1""").fetchone()
    if not row:
        return None
    p=load(row[0])["plan"]
    return {name:p[name] for name in ("draft_id","draft_text","draft_hash")}


def history(limit=50):
    with connection() as db:
        return [dict(r) for r in db.execute("""SELECT id,created,updated,state,mode,goal,phase,stage,
                   limit_n,request,result FROM tasks ORDER BY rowid DESC LIMIT ?""",(limit,))]


def memories(rid):
    with connection() as db:
        return [dict(category=c,key=k,value=json.loads(v),ts=t) for c,k,v,t in db.execute(
            "SELECT category,key,payload,ts FROM memories WHERE run=? ORDER BY rowid",(_id(rid),))]


def request(rid,action=None):
    if action not in (None,"pause","cancel","resume"):
        raise ValueError("不支援的控制。")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state,request FROM tasks WHERE id=?",(_id(rid),)).fetchone()
        if not row:
            raise ValueError("找不到研究紀錄。")
        state,prior = row
        if not action:
            return prior
        if state in TERMINAL or prior=="cancel":
            return prior
        if action=="resume" and state not in ("paused","ready","running"):
            raise ValueError("此研究不能恢復。")
        db.execute("UPDATE tasks SET request=? WHERE id=?",("" if action=="resume" else action,rid))
        return action


def exposed(symbols,start="",end=""):
    """Preflight closed or previously explored windows, without reading any performance."""
    symbols=tuple(set(symbols))
    if not symbols or len(symbols)>sources.SOURCE_CAP:
        return []
    with connection() as db:
        from ..continuous import samples
        samples.sync(db)
        rows=db.execute("""SELECT symbol,lo,hi,role FROM (
                        SELECT symbol,lo,hi,role FROM seen WHERE role IN ('explored','final','witness','forward')
                        UNION ALL SELECT symbol,lo,hi,role FROM a3_external
                        UNION ALL SELECT symbol,lo,hi,'reserved' FROM a3_holds)
                        WHERE lo<=? AND hi>=?
                        AND symbol IN ("""+",".join("?" for _ in symbols)+") ORDER BY symbol,lo",
                        (end or "9999-12-31",start or "0001-01-01",*symbols))
        return [dict(r) for r in rows]


def _old_exposure(symbol,span):
    path = intraday_store._location()
    if not path.exists():
        return False
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
        return bool(db.execute("SELECT 1 FROM research WHERE symbol=? AND first_day<=? AND last_day>=? LIMIT 1",
                               (symbol,span["end"],span["start"])).fetchone())


def register(rid,symbols,span,role,commit=""):
    """Reserve before evaluation. A crash cannot make exposed data pristine again."""
    if role not in ("train","validation","final","explored","witness","forward") or (role=="final" and not re.fullmatch("[0-9a-f]{64}",commit)):
        raise ValueError("樣本用途或封存指紋不符。")
    if role!="explored":
        _id(rid)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        from ..continuous import samples
        samples.sync(db)
        for symbol in symbols:
            conflict = samples.check(db,rid,symbol,span,role)
            if conflict:
                if role=="final":
                    return conflict
                raise ValueError(conflict)
        if role=="final":
            if db.execute("SELECT 1 FROM seen WHERE run=? AND role='final'",(rid,)).fetchone():
                return "此任務的最終期已開啟，不能再次驗證。"
            for s in symbols:
                if db.execute("SELECT 1 FROM seen WHERE symbol=? AND lo<=? AND hi>=? LIMIT 1",
                              (s,span["end"],span["start"])).fetchone() or _old_exposure(s,span):
                    return f"{s} 的最終期與已用樣本重疊，保留研究紀錄，未重開。"
        if role in ("train","validation"):
            for s in symbols:
                if db.execute("SELECT 1 FROM seen WHERE role='final' AND symbol=? AND lo<=? AND hi>=? LIMIT 1",
                              (s,span["end"],span["start"])).fetchone():
                    raise ValueError(f"{s} 含先前封存的最終期，不回流給策略生成器。請另選期間。")
        db.executemany("INSERT OR IGNORE INTO seen VALUES(?,?,?,?,?,?,?)",
                       [(rid,s,span["start"],span["end"],role,commit,utc()) for s in symbols])
    return ""
