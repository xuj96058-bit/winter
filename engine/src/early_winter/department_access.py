"""Explicit department-reading exceptions for existing Winter knowledge sources."""
from contextlib import closing
from pathlib import Path
import sqlite3


_TABLE = "winter_department_source_access"
_DEFAULT = {"scope": "departments", "conversation_id": ""}


def has_access_table(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone() is not None


def blocked_sources(db, conversation_id=None):
    """Return current source IDs and content hashes unavailable in this topic."""
    if not has_access_table(db):
        return {}
    return dict(db.execute("""SELECT s.id,s.content_hash FROM winter_department_source_access a
        JOIN knowledge_sources s ON s.id=a.source_id AND s.status='ready'
        WHERE NOT (a.scope='conversation' AND a.conversation_id=?)""", (conversation_id or "",)))


def _source_exists(db, source_id):
    if not db.execute("SELECT 1 FROM knowledge_sources WHERE id=? AND status='ready'", (source_id,)).fetchone():
        raise ValueError("找不到這份資料。")


def allowed_source_ids(store_path, source_ids, *, conversation_id=None):
    requested = set(source_ids)
    path = Path(store_path)
    if not requested or not path.is_file():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        restricted = blocked_sources(db, conversation_id)
        return {key for (key,) in db.execute("SELECT id FROM knowledge_sources WHERE status='ready'")
                if key in requested and key not in restricted}


def blocked_dependencies(store_path, conversation_id=None):
    """Identifiers unavailable for citation, including deleted source versions."""
    if not store_path or not Path(store_path).is_file():
        return set()
    with closing(sqlite3.connect(Path(store_path).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        blocked = blocked_sources(db, conversation_id)
        ids = set(blocked) | set(blocked.values())
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_sources'").fetchone():
            for key, digest in db.execute("SELECT id,content_hash FROM knowledge_sources WHERE status!='ready'"):
                ids.update((key, digest))
        return ids


def get_access(store_path, source_id):
    with closing(sqlite3.connect(Path(store_path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        _source_exists(db, source_id)
        row = None
        if has_access_table(db):
            row = db.execute("SELECT scope,conversation_id FROM winter_department_source_access WHERE source_id=?",
                             (source_id,)).fetchone()
        return dict(scope=row[0], conversation_id=row[1]) if row else _DEFAULT.copy()


def set_access(store_path, source_id, scope, *, conversation_id=""):
    if scope not in {"departments", "private", "conversation"}:
        raise ValueError("未知的資料存取範圍。")
    if scope == "conversation":
        if not isinstance(conversation_id, str) or not conversation_id.strip() or len(conversation_id) > 160:
            raise ValueError("請指定研究對話。")
    elif conversation_id:
        raise ValueError("只有限指定研究的資料需要對話編號。")
    with closing(sqlite3.connect(Path(store_path).resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _source_exists(db, source_id)
        if scope == "departments":
            if has_access_table(db):
                db.execute("DELETE FROM winter_department_source_access WHERE source_id=?", (source_id,))
            return
        db.execute("""CREATE TABLE IF NOT EXISTS winter_department_source_access (
            source_id TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK(scope IN ('private','conversation')),
            conversation_id TEXT NOT NULL)""")
        db.execute("""INSERT INTO winter_department_source_access VALUES (?,?,?)
            ON CONFLICT(source_id) DO UPDATE SET scope=excluded.scope,conversation_id=excluded.conversation_id""",
                   (source_id, scope, conversation_id))
