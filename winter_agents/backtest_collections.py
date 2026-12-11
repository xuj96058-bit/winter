"""Department filing for saved backtests, including the original archive collections."""
from contextlib import closing, contextmanager
from uuid import uuid4
import sqlite3

from . import a1


UNCATEGORIZED = "unfiled"


def source_category(name):
    return "source:" + name


@contextmanager
def _store(write=False):
    path = a1.PRIVATE / "backtest_collections.sqlite3"
    if not write and not path.exists():
        yield None
        return
    location = str(path) if write else path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(location, uri=not write, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write:
            db.execute("CREATE TABLE IF NOT EXISTS categories (id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS retired_sources (id TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS filing (
                record TEXT PRIMARY KEY, category TEXT, deleted INTEGER NOT NULL DEFAULT 0)""")
        elif not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filing'").fetchone():
            yield None
            return
        yield db


def _categories(db, source_names):
    categories = {source_category(name): name for name in sorted(source_names)}
    if db is not None:
        for identifier, in db.execute("SELECT id FROM retired_sources"):
            categories.pop(identifier, None)
        categories.update(db.execute("SELECT id, name FROM categories ORDER BY name"))
    return categories


def index(records):
    """Return categories, the effective category of every visible source, and trash membership."""
    with _store() as db:
        categories = _categories(db, {r["kind"] for r in records})
        filing = {key: (category, deleted) for key, category, deleted in
                  db.execute("SELECT record, category, deleted FROM filing")} if db else {}
    assignments, deleted_ids = {}, set()
    for row in records:
        key = row["id"]
        override, deleted = filing.get(key, (None, False))
        category = override or source_category(row["kind"])
        assignments[key] = category if category in categories else UNCATEGORIZED
        if deleted:
            deleted_ids.add(key)
    return categories, assignments, deleted_ids


def add_category(name, source_names):
    name = name.strip()
    if not 1 <= len(name) <= 60 or any(ord(c) < 32 for c in name):
        raise ValueError("請輸入 1 至 60 字的類別名稱。 / Enter a category name of 1–60 characters.")
    with _store(write=True) as db:
        reserved = ["全部回測", "未分類", "已刪除", "All backtests", "Uncategorized", "Deleted"]
        names = [*_categories(db, source_names).values(), *reserved]
        if name.casefold() in {value.casefold() for value in names}:
            raise ValueError("這個類別名稱已在使用。 / This category name is in use.")
        key = "custom:" + uuid4().hex
        db.execute("INSERT INTO categories VALUES (?,?)", (key, name))
        return key


def delete_category(key, source_names):
    with _store(write=True) as db:
        if key not in _categories(db, source_names):
            raise ValueError("這個類別已不存在。 / This category is unavailable.")
        if key.startswith("source:"):
            db.execute("INSERT INTO retired_sources VALUES (?)", (key,))
        else:
            db.execute("DELETE FROM categories WHERE id=?", (key,))
        db.execute("UPDATE filing SET category=? WHERE category=?", (UNCATEGORIZED, key))


def file_record(identifier, category, source_names, *, new_run=False):
    """A completed run stays accessible if another session deleted its destination."""
    with _store(write=True) as db:
        if category is not None and category != UNCATEGORIZED and category not in _categories(db, source_names):
            if not new_run:
                raise ValueError("所選類別已刪除，請重新選擇。 / Choose an available category.")
            category = UNCATEGORIZED
        db.execute("""INSERT INTO filing(record, category) VALUES (?,?)
                      ON CONFLICT(record) DO UPDATE SET category=excluded.category,
                      deleted=CASE WHEN ? THEN 0 ELSE filing.deleted END""", (identifier, category, new_run))


def set_deleted(identifier, deleted):
    with _store(write=True) as db:
        db.execute("""INSERT INTO filing(record, deleted) VALUES (?,?)
                      ON CONFLICT(record) DO UPDATE SET deleted=excluded.deleted""", (identifier, int(deleted)))
