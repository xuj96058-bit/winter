"""Local, separate storage for personal organization and research conversations.

This database never changes historical artifacts and has no credential fields.
The caller passes only message text and the evidence snapshot used for a reply.
"""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Callable, Iterable
from uuid import uuid4


ANNOTATION_STATUSES = ("未整理", "觀察中", "待驗證", "已封存")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: str, name: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"{name} 無效或超過長度限制。")
    return value


def _upload_sources(source_ids: Iterable[str]) -> list[str]:
    if isinstance(source_ids, str):
        raise ValueError("文件來源必須是識別碼清單。")
    identifiers = list(dict.fromkeys(_text(s, "文件來源識別碼", 128, required=True) for s in source_ids))
    if len(identifiers) > 8:
        raise ValueError("每次對話最多可附上八份文件。")
    return identifiers


class WorkbenchStore:
    """Short-lived SQLite transactions work safely across Streamlit reruns."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS annotations (
                    experiment_id TEXT PRIMARY KEY, favorite INTEGER NOT NULL DEFAULT 0,
                    tags TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT '未整理',
                    note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, experiment_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_uploads (
                    id INTEGER PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    source_id TEXT NOT NULL,
                    UNIQUE(chat_id,source_id)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                    context TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                    FOREIGN KEY(chat_id) REFERENCES chats(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS messages_chat_order ON messages(chat_id,id);
            """)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_annotations(self) -> dict[str, dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM annotations ORDER BY updated_at DESC").fetchall()
        result = {}
        for row in rows:
            item = dict(row)
            item["favorite"] = bool(item["favorite"])
            item["tags"] = json.loads(item["tags"])
            result[item["experiment_id"]] = item
        return result

    def get_annotation(self, experiment_id: str) -> dict:
        return self.get_annotations().get(experiment_id, {
            "experiment_id": experiment_id, "favorite": False, "tags": [],
            "status": ANNOTATION_STATUSES[0], "note": "", "updated_at": None})

    def save_annotation(self, experiment_id: str, favorite: bool = False,
                        tags: Iterable[str] = (), status: str = "未整理", note: str = "") -> None:
        experiment_id = _text(experiment_id, "實驗識別碼", 300, required=True)
        note = _text(note, "筆記", 40000)
        if status not in ANNOTATION_STATUSES:
            raise ValueError("研究狀態無效。")
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.replace("，", ",").split(",")]
        normalized = list(dict.fromkeys(_text(t.strip(), "標籤", 40) for t in tags if t.strip()))
        if len(normalized) > 20:
            raise ValueError("每個實驗最多 20 個標籤。")
        with self._connect() as conn:
            conn.execute("""INSERT INTO annotations VALUES(?,?,?,?,?,?)
                ON CONFLICT(experiment_id) DO UPDATE SET favorite=excluded.favorite,
                tags=excluded.tags,status=excluded.status,note=excluded.note,updated_at=excluded.updated_at""",
                (experiment_id, int(bool(favorite)), json.dumps(normalized, ensure_ascii=False), status, note, _now()))

    def create_chat(self, title: str = "新對話", experiment_id: str = "", *,
                    upload_source_ids: Iterable[str] = ()) -> str:
        title = _text(title, "對話標題", 200, required=True)
        experiment_id = _text(experiment_id, "實驗識別碼", 300)
        identifier, now = uuid4().hex, _now()
        uploads = _upload_sources(upload_source_ids)
        with self._connect() as conn:
            conn.execute("INSERT INTO chats VALUES(?,?,?,?,?)", (identifier, title, experiment_id, now, now))
            conn.executemany("INSERT INTO chat_uploads(chat_id,source_id) VALUES(?,?)",
                             ((identifier, source_id) for source_id in uploads))
        return identifier

    def get_chat_uploads(self, chat_id: str) -> list[str]:
        """Ordered references only. Resolve against live knowledge sources before use."""
        with self._connect() as conn:
            return [row[0] for row in conn.execute("SELECT source_id FROM chat_uploads WHERE chat_id=? ORDER BY id", (chat_id,))]

    def add_chat_uploads(self, chat_id: str, source_ids: Iterable[str], *,
                         eligible_source_ids: Callable[[], Iterable[str]] | None = None) -> list[str]:
        """Merge uploads in order. Recheck source eligibility while holding the chat write lock."""
        uploads = _upload_sources(source_ids)
        with self._connect() as conn:
            if not conn.execute("UPDATE chats SET updated_at=? WHERE id=?", (_now(), chat_id)).rowcount:
                raise ValueError("找不到這個對話。")
            previous = [row[0] for row in conn.execute(
                "SELECT source_id FROM chat_uploads WHERE chat_id=? ORDER BY id", (chat_id,))]
            if eligible_source_ids is not None:
                eligible = set(eligible_source_ids())
                if not eligible.issuperset(uploads):
                    raise ValueError("剛選取的文件已移除，請重新選擇文件。")
                conn.executemany("DELETE FROM chat_uploads WHERE chat_id=? AND source_id=?",
                                 ((chat_id, source_id) for source_id in previous if source_id not in eligible))
                previous = [source_id for source_id in previous if source_id in eligible]
            merged = _upload_sources([*previous, *uploads])
            conn.executemany("INSERT INTO chat_uploads(chat_id,source_id) VALUES(?,?)",
                             ((chat_id, source_id) for source_id in merged if source_id not in previous))
            return merged

    def remove_chat_upload(self, chat_id: str, source_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chat_uploads WHERE chat_id=? AND source_id=?", (chat_id, source_id))

    def list_chats(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("""SELECT c.*,COUNT(m.id) AS message_count FROM chats c
                LEFT JOIN messages m ON m.chat_id=c.id GROUP BY c.id ORDER BY c.updated_at DESC""").fetchall()
        return [dict(row) for row in rows]

    def get_messages(self, chat_id: str, limit: int = 1000) -> list[dict]:
        if not 1 <= limit <= 10000:
            raise ValueError("訊息數量上限無效。")
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (chat_id, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def add_message(self, chat_id: str, role: str, content: str, provider: str = "", model: str = "", context: str = "") -> int:
        if role not in {"user", "assistant"}:
            raise ValueError("訊息角色無效。")
        content = _text(content, "訊息", 100000, required=True)
        provider = _text(provider, "服務商", 80)
        model = _text(model, "模型", 200)
        context = _text(context, "上下文", 50000)
        now = _now()
        with self._connect() as conn:
            if conn.execute("SELECT id FROM chats WHERE id=?", (chat_id,)).fetchone() is None:
                raise ValueError("找不到這個對話。")
            cursor = conn.execute("""INSERT INTO messages(chat_id,role,content,provider,model,context,created_at)
                VALUES(?,?,?,?,?,?,?)""", (chat_id, role, content, provider, model, context, now))
            conn.execute("UPDATE chats SET updated_at=? WHERE id=?", (now, chat_id))
            return int(cursor.lastrowid)

    def get_exchange(self, chat_id: str, message_id: int) -> tuple[dict, dict] | None:
        """Read the original research question and this exact saved assistant reply."""
        with self._connect() as conn:
            reply = conn.execute("SELECT * FROM messages WHERE chat_id=? AND id=? AND role='assistant'",
                                 (chat_id, message_id)).fetchone()
            question = conn.execute("SELECT * FROM messages WHERE chat_id=? AND id<? AND role='user' "
                                    "ORDER BY id DESC LIMIT 1", (chat_id, message_id)).fetchone()
        return (dict(question), dict(reply)) if reply and question else None

    def rename_chat(self, chat_id: str, title: str) -> None:
        title = _text(title, "對話標題", 200, required=True)
        with self._connect() as conn:
            if conn.execute("UPDATE chats SET title=?,updated_at=? WHERE id=?", (title, _now(), chat_id)).rowcount != 1:
                raise ValueError("找不到這個對話。")

    def delete_chat(self, chat_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chats WHERE id=?", (chat_id,))
