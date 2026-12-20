"""Append-only local research history. Independent of trading permissions and the A5 ledger."""
from __future__ import annotations
from contextlib import closing
import hashlib
import json
import sqlite3
from runtime import storage_root


def _location():
    return storage_root() / "data" / "intraday_research" / "runs.sqlite3"


def encode(document):
    return json.dumps(document,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":")).encode("utf8")


def save(report):
    if report.get("execution_authorized") is not False or report.get("engine")!="winter-intraday-v1" or not report.get("final"):
        raise ValueError("沒有完整、可儲存的研究結果。")
    doc = dict(report)
    bars = doc["data"]
    holdout = doc["splits"]["holdout"]
    key = hashlib.sha256(encode([doc["engine"],doc.get("draft_id"),bars["symbol"],bars["fingerprint"],
                                 doc["original_spec"],doc["freeze_hash"]])).hexdigest()
    path = _location()
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS research(
                   id TEXT PRIMARY KEY, draft TEXT, created TEXT, symbol TEXT,
                   first_day TEXT, last_day TEXT, decision TEXT, result BLOB)""")
        found = db.execute("SELECT result FROM research WHERE id=?",(key,)).fetchone()
        if found:
            return json.loads(found[0])
        used = db.execute("""SELECT 1 FROM research WHERE symbol=? AND first_day<=? AND last_day>=? LIMIT 1""",
                          (bars["symbol"],holdout["end"],holdout["start"])).fetchone()
        doc["id"] = key
        doc["warnings"] = list(doc["warnings"])
        if used or doc.get("previously_seen"):
            doc["previously_seen"] = True
            doc["warnings"].insert(0,"此標的的最終測試時段已曾用於研究。只可視為重播，請另備新時段驗證。")
            if doc["status"]=="passed":
                doc.update(status="replay",reasons=[doc["warnings"][0]])
        db.execute("INSERT INTO research VALUES(?,?,?,?,?,?,?,?)",
                   (key,doc.get("draft_id",""),doc["created_at"],bars["symbol"],holdout["start"],holdout["end"],
                    doc["status"],encode(doc)))
    return doc


def history(draft=None):
    path = _location()
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory=sqlite3.Row
        return [dict(row) for row in db.execute("""SELECT id,created,symbol,decision,first_day,last_day
                 FROM research WHERE (? IS NULL OR draft=?) ORDER BY created DESC LIMIT 100""",(draft,draft))]


def read(identifier):
    with closing(sqlite3.connect(_location().as_uri()+"?mode=ro",uri=True)) as db:
        rec=db.execute("SELECT result FROM research WHERE id=?",(identifier,)).fetchone()
        if not rec:
            raise ValueError("找不到這項驗證。")
        return json.loads(rec[0])
