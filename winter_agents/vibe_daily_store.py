"""Local news briefs and daily schedule state. No strategy or account writes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
import sqlite3

from . import a1


SCHEMA = """
CREATE TABLE IF NOT EXISTS briefs (
 id TEXT PRIMARY KEY, day TEXT NOT NULL, mode TEXT NOT NULL, cutoff TEXT NOT NULL,
 created TEXT NOT NULL, summary TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scheduled (day TEXT PRIMARY KEY, brief_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS links (brief TEXT NOT NULL, factor_report TEXT NOT NULL, sector TEXT NOT NULL,
 created TEXT NOT NULL, PRIMARY KEY (brief, factor_report, sector));
CREATE TABLE IF NOT EXISTS reviews (seq INTEGER PRIMARY KEY,brief TEXT NOT NULL, source TEXT NOT NULL,
 reviewed_topic TEXT, created TEXT NOT NULL);
"""


def _path():
    return a1.PRIVATE / "vibe_daily.sqlite3"


@contextmanager
def db(*, write=False):
    path = _path()
    if not write and not path.is_file():
        yield None
        return
    if write:
        conn = sqlite3.connect(path, timeout=10)
    else:
        conn = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", timeout=10, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        if write:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.commit()
    finally:
        conn.close()


def config():
    with db() as c:
        return {} if c is None else {row["k"]:json.loads(row["v"]) for row in c.execute("SELECT * FROM config")}


def set_keys(c, **changes):
    c.executemany("INSERT OR REPLACE INTO config VALUES (?,?)",
                  [(k,json.dumps(v, ensure_ascii=False, allow_nan=False)) for k,v in changes.items()])


def save(report):
    key = "VN-" + a1._digest(report)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary = dict(id=key, day=report["day"], mode=report["mode"], as_of=report["as_of"],
                   cutoff_kind=report["cutoff_kind"], created_at=stamp, evidence_count=len(report["evidence"]),
                   candidate_count=len(report["candidates"]), model_status=report["model"]["status"])
    with db(write=True) as c:
        c.execute("INSERT OR IGNORE INTO briefs VALUES (?,?,?,?,?,?,?)",
                  (key, report["day"], report["mode"], report["as_of"], stamp,
                   json.dumps(summary), json.dumps(report,ensure_ascii=False,allow_nan=False)))
    return load(key)


def load(key):
    if not isinstance(key, str) or not re.fullmatch("VN-[0-9a-f]{64}", key):
        raise ValueError("研究紀錄編號無效。 / Invalid research ID.")
    with db() as c:
        row = c.execute("SELECT evidence,created FROM briefs WHERE id=?", (key,)).fetchone() if c else None
    if row is None:
        raise ValueError("找不到研究紀錄。 / Research brief not found.")
    item = json.loads(row["evidence"])
    if "VN-"+a1._digest(item) != key:
        raise ValueError("研究紀錄校驗失敗。 / Research record integrity check failed.")
    return dict(item,id=key,created_at=row["created"])


def history(limit=40):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Invalid history limit")
    with db() as c:
        return [] if c is None else [json.loads(row[0]) for row in c.execute(
            "SELECT summary FROM briefs ORDER BY created DESC,rowid DESC LIMIT ?", (limit,))]


def linked(brief_id):
    with db() as c:
        return [] if c is None else [dict(r) for r in c.execute(
            "SELECT * FROM links WHERE brief=? ORDER BY created DESC", (brief_id,))]


def review_topic(brief_id, evidence_id, topic):
    from .vibe_local_model import TOPICS
    brief = load(brief_id)
    if ((topic is not None and topic not in TOPICS)
            or not any(l["evidence_id"]==evidence_id for l in brief["model"].get("labels",[]))):
        raise ValueError("無法核對來源或類別。 / Invalid source or review topic.")
    with db(write=True) as c:
        c.execute("INSERT INTO reviews(brief,source,reviewed_topic,created) VALUES (?,?,?,?)",
                  (brief_id,evidence_id,topic,datetime.now(timezone.utc).isoformat()))


def reviewed(brief_id):
    with db() as c:
        if c is None or not c.execute("SELECT 1 FROM sqlite_master WHERE name='reviews' AND type='table'").fetchone():
            return {}
        return {r["source"]:r["reviewed_topic"] for r in c.execute(
            "SELECT source,reviewed_topic FROM reviews WHERE brief=? ORDER BY seq",(brief_id,))}
