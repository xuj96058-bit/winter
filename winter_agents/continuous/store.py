"""Crash-safe control plane. The A3 task, plan, sample leases and queue claim share a transaction."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import time

from ..strategy_rsi import journal, mandate, sources

HK = timezone(timedelta(hours=8))
DEFAULTS = dict(goal="在不同市場環境尋找扣除交易成本後仍穩健的美股多頭策略，主動挑戰舊假設。",
                objective="robust", max_dd=10., daily=2., monthly=50., rounds=8, network=False,
                min_gap=15, disk_gb=5, network_mb=160, cloud=False, model="gpt-6.2-sol",
                science=True, paper_search=False, zoo_enabled=True)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS cr_control (
  id INTEGER PRIMARY KEY CHECK(id=1), intent TEXT NOT NULL DEFAULT 'off', phase TEXT NOT NULL DEFAULT 'idle',
  detail TEXT NOT NULL DEFAULT '', current TEXT, since INTEGER, heartbeat REAL NOT NULL DEFAULT 0,
  pid INTEGER NOT NULL DEFAULT 0, wake REAL NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
  config TEXT NOT NULL, grant_id TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
  resource TEXT NOT NULL DEFAULT '{}', updated INTEGER NOT NULL DEFAULT 0, catalog TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cr_log (
  seq INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL, run TEXT
);
CREATE TABLE IF NOT EXISTS cr_topics (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, lane TEXT NOT NULL, parent TEXT,
  status TEXT NOT NULL, score REAL NOT NULL, plan TEXT NOT NULL, created INTEGER NOT NULL,
  updated INTEGER NOT NULL, run TEXT UNIQUE, reason TEXT NOT NULL DEFAULT '', catalog TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS cr_rank ON cr_topics(status, lane, score DESC);
CREATE TABLE IF NOT EXISTS cr_jobs (
  n INTEGER PRIMARY KEY, run TEXT UNIQUE NOT NULL, topic INTEGER NOT NULL UNIQUE,
  started INTEGER NOT NULL, finished INTEGER, assignment TEXT NOT NULL, seal TEXT NOT NULL,
  status TEXT NOT NULL, grant_id TEXT NOT NULL DEFAULT '', attempt INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS cr_single ON cr_jobs((1)) WHERE finished IS NULL;
CREATE TABLE IF NOT EXISTS cr_reviews (
  run TEXT PRIMARY KEY, at INTEGER NOT NULL, report TEXT NOT NULL, lessons TEXT NOT NULL, legacy INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_notes(
  id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, added INTEGER NOT NULL, active INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_reports(
  day TEXT PRIMARY KEY, at INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_data(
  key TEXT PRIMARY KEY, status TEXT NOT NULL, at INTEGER NOT NULL, metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_transfers(
  id INTEGER PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL, bytes INTEGER NOT NULL, outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_forward(
  run TEXT PRIMARY KEY, status TEXT NOT NULL, after_day TEXT NOT NULL, at INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_trials(
  run TEXT NOT NULL, stage TEXT NOT NULL, at INTEGER NOT NULL, kind TEXT NOT NULL,
  PRIMARY KEY(run,stage)
);
CREATE TABLE IF NOT EXISTS cr_paper_queries(
  id INTEGER PRIMARY KEY, hk_day TEXT NOT NULL, at REAL NOT NULL, key TEXT NOT NULL,
  state TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS cr_papers_cache ON cr_paper_queries(key,at DESC);
CREATE TABLE IF NOT EXISTS cr_papers(
  id TEXT PRIMARY KEY, added INTEGER NOT NULL, source TEXT NOT NULL, body TEXT NOT NULL, seal TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_formula_trials(
  run TEXT NOT NULL, version INTEGER NOT NULL, identity TEXT NOT NULL,
  category TEXT NOT NULL, lo TEXT NOT NULL, hi TEXT NOT NULL, body TEXT NOT NULL, seal TEXT NOT NULL,
  PRIMARY KEY(run,version)
);
CREATE INDEX IF NOT EXISTS cr_formula_lineage ON cr_formula_trials(identity,lo,hi);
CREATE TABLE IF NOT EXISTS cr_model_status(
  identity TEXT PRIMARY KEY, state TEXT NOT NULL, at INTEGER NOT NULL, body TEXT NOT NULL, seal TEXT NOT NULL
);
"""


def now():
    return int(time.time())


def day(at=None):
    return datetime.fromtimestamp(now() if at is None else at, HK).date().isoformat()


def next_day(at=None, month=False):
    dt = datetime.fromtimestamp(now() if at is None else at, HK)
    if month:
        dt = (dt.replace(day=1)+timedelta(days=32)).replace(day=1)
    else:
        dt += timedelta(days=1)
    return int(dt.replace(hour=0, minute=0, second=5, microsecond=0).timestamp())


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",",":"))


def folder():
    return sources.root()/"continuous"


def validate(cfg):
    if not isinstance(cfg,dict) or set(cfg)-set(DEFAULTS):
        raise ValueError("有不支援的設定。")
    cfg = {**DEFAULTS, **cfg}
    cfg["goal"] = mandate._text(cfg["goal"], 500)
    if not cfg["goal"] or cfg["objective"] not in mandate.OBJECTIVES:
        raise ValueError("請提供研究使命和評估目標。")
    for k, lo, hi in (("max_dd",1,30), ("daily",.1,5), ("monthly",.1,150),
                      ("rounds",8,12), ("min_gap",1,1440), ("disk_gb",2,100),
                      ("network_mb",16,512)):
        v = cfg[k]
        if (type(v) not in (int,float) or not lo<=v<=hi or
                (k not in ("max_dd","daily","monthly") and type(v) is not int)):
            raise ValueError("上限或研究輪數超出可用範圍。")
    if any(type(cfg[k]) is not bool for k in ("cloud","network","science","paper_search","zoo_enabled")):
        raise ValueError("連線選項無效。")
    from early_winter.workbench.research_api import RATES
    if cfg["model"] not in RATES:
        raise ValueError("模型缺少已核准費率。")
    return cfg


@contextmanager
def connect(write=False):
    with journal.connection() as db:
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('cr_control','cr_trials','cr_paper_queries','cr_papers','cr_formula_trials','cr_model_status')").fetchone()[0]!=6:
            db.executescript(_SCHEMA)
        if not db.execute("SELECT 1 FROM cr_control WHERE id=1").fetchone():
            db.execute("INSERT OR IGNORE INTO cr_control(id,config) VALUES(1,?)",(encode(DEFAULTS),))
            db.commit()
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def control(db):
    record = dict(db.execute("SELECT * FROM cr_control WHERE id=1").fetchone())
    record["config"] = validate(json.loads(record["config"]))
    record["resource"] = json.loads(record["resource"])
    return record


def status():
    with connect() as db:
        return control(db)


def log(db, kind, note, run=None):
    db.execute("INSERT INTO cr_log(at,kind,note,run) VALUES(?,?,?,?)",
               (now(),kind,str(note)[:700],run))


def configure(cfg, *, expected=None):
    cfg = validate(cfg)
    with connect(True) as db:
        s = control(db)
        if expected is not None and s["revision"]!=expected:
            raise ValueError("設定剛有變更，請重新載入。")
        if cfg["cloud"] and (not s["grant_id"] or cfg["model"]!=s["config"]["model"]
                             or any(cfg[k]>s["config"][k] for k in ("daily","monthly"))):
            raise ValueError("提升費用上限或切換模型需要重新確認 A3 獨立授權。")
        if s["current"] and any(cfg[k]!=s["config"][k] for k in ("cloud","model")):
            raise ValueError("請先停止當前研究，再切換模型或運作方式。")
        if (cfg["goal"],cfg["objective"]) != (s["config"]["goal"],s["config"]["objective"]):
            db.execute("""UPDATE cr_topics SET status='retired',updated=?,reason='使命已修改，按新目標重新規劃。'
                          WHERE status IN ('queued','shelved')""", (now(),))
        elif cfg["network"] and not s["config"]["network"]:
            db.execute("""UPDATE cr_topics SET catalog='',reason='公開學術來源已獲准，將重新檢查。'
                          WHERE status='shelved' AND run IS NULL""")
        db.execute("UPDATE cr_control SET config=?,revision=revision+1,wake=0,updated=? WHERE id=1",
                   (encode(cfg),now()))
        log(db,"settings","設定已保存。資料下載及費用限制即時生效，研究目標和風險從下一題適用。")


def command(action):
    if action not in ("start","resume","pause","stop","skip","check"):
        raise ValueError("不支援的控制。")
    with connect(True) as db:
        s = control(db)
        rid = s["current"]
        if action in ("start","resume"):
            if s["intent"]=="stop":
                raise ValueError("正在結束上一題。")
            if s["intent"]=="run":
                return False
            if s["config"]["cloud"] and not s["grant_id"]:
                raise ValueError("請先設定 A3 授權，或選本機模式。")
            intent, phase, note = "run","starting","準備恢復已保存的進度。" if rid else "已接收獨立啟動指令。"
            if rid:
                db.execute("UPDATE tasks SET request='' WHERE id=? AND request='pause'",(rid,))
        elif action=="check":
            if s["intent"]!="run":
                return False
            intent, phase, note = "run","checking","提前核對可用資料及額度。"
        elif action=="pause":
            if s["intent"]!="run":
                return False
            intent, phase, note = "pause","pausing" if rid else "paused","已要求暫停，保留本題。"
            if rid:
                db.execute("UPDATE tasks SET request='pause' WHERE id=? AND request<>'cancel'",(rid,))
        elif action=="skip":
            if not rid or s["intent"]!="run":
                return False
            intent, phase, note = "run","cancelling","放棄當前題目，保留已發生的費用和已登記樣本。"
            db.execute("UPDATE tasks SET request='cancel' WHERE id=?",(rid,))
        else:
            if s["intent"]=="off" and not rid:
                return False
            intent,phase,note = ("stop","stopping","正在停止，已完成的研究會保留。") if rid else ("off","idle","已停止長期研究。")
            if rid:
                db.execute("UPDATE tasks SET request='cancel' WHERE id=?",(rid,))
        db.execute("""UPDATE cr_control SET intent=?,phase=?,detail=?,updated=?,wake=0,errors=0,
                   since=CASE WHEN ?='run' AND since IS NULL THEN ? ELSE since END WHERE id=1""",
                   (intent,phase,note,now(),intent,now()))
        log(db,"control",note,rid)
        return True


def beat(resource=None):
    with connect(True) as db:
        db.execute("UPDATE cr_control SET heartbeat=?,pid=?,resource=COALESCE(?,resource) WHERE id=1",
                   (time.time(),os.getpid(),encode(resource) if resource else None))


def phase(name, note, wake=0, *, errors=0, expected="run"):
    with connect(True) as db:
        s = control(db)
        if expected and s["intent"]!=expected:
            return
        if (s["phase"],s["detail"])!=(name,note):
            log(db,name,note,s["current"])
        db.execute("UPDATE cr_control SET phase=?,detail=?,wake=?,errors=?,updated=? WHERE id=1",
                   (name,note,wake,errors,now()))


def assignment(rid):
    with connect() as db:
        job = db.execute("SELECT assignment,seal FROM cr_jobs WHERE run=?",(journal._id(rid),)).fetchone()
    doc = json.loads(job[0]) if job else None
    if not job or job[1]!=mandate.fingerprint(doc):
        raise ValueError("研究課題與事先登記的內容不符。")
    return doc


def trial(rid, stage, kind):
    with connect(True) as db:
        db.execute("INSERT OR IGNORE INTO cr_trials VALUES(?,?,?,?)",(rid,stage,now(),kind))


def active():
    path = sources.root()/"research.sqlite3"
    if not path.exists():
        return False
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cr_control'").fetchone():
            return False
        return bool(db.execute("SELECT 1 FROM cr_control WHERE intent IN ('run','stop')").fetchone())
