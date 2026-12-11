"""Immutable local research evidence. Separate from approved strategy records."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3

from . import a1


def _db():
    return a1.PRIVATE / "vibe_research.sqlite3"


def save(report):
    key = "VF-" + a1._digest(report)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary = {k: report[k] for k in ("start", "end", "factor_id", "scenario")}
    summary.update(id=key, created_at=stamp, direction=report["direction"])
    with closing(sqlite3.connect(_db(), timeout=15)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, summary TEXT, evidence TEXT)")
        conn.execute("INSERT OR IGNORE INTO reports VALUES (?,?,?)",
                     (key, json.dumps(summary), json.dumps(report, allow_nan=False)))
    return load(key)


def history():
    if not _db().is_file():
        return []
    with closing(sqlite3.connect(_db().as_uri() + "?mode=ro", uri=True)) as conn:
        return [json.loads(row[0]) for row in conn.execute("SELECT summary FROM reports ORDER BY rowid DESC")]


def load(key):
    if not _db().is_file():
        raise ValueError("找不到因子研究紀錄。 / No saved factor comparison.")
    with closing(sqlite3.connect(_db().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT summary,evidence FROM reports WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("找不到指定紀錄。 / Report not found.")
    summary, report = map(json.loads, row)
    if "VF-" + a1._digest(report) != key or summary["id"] != key:
        raise ValueError("因子研究紀錄已改變。 / Report content mismatch.")
    return dict(report, id=key, created_at=summary["created_at"])
