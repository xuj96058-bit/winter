"""Research task ledger; all source-dependent content lives in managed runs.

The small index contains IDs, counters and fixed status codes only. Existing
KnowledgeStore source deletion/revision transactions revoke the managed body.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
import re
import uuid

from memory_training import memory_agent as memory
from .knowledge_chat import _valid_snapshot


class TaskStopped(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def clean(value, secrets=()):
    """Never persist a credential echoed by an input, tool or model."""
    if isinstance(value, str):
        for secret in secrets:
            if isinstance(secret, str) and secret:
                value = value.replace(secret, "[憑證已移除]")
        value = re.sub(r"\bsk-[A-Za-z0-9_-]{16,}", "[憑證已移除]", value)
        return value
    if isinstance(value, dict):
        return {str(key): clean(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(item, secrets) for item in value]
    return value


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class TaskLedger:
    def __init__(self, knowledge):
        self.knowledge = knowledge
        with closing(knowledge._open()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS knowledge_research_tasks (
              id TEXT PRIMARY KEY, run_id INTEGER NOT NULL UNIQUE REFERENCES runs(id),
              status TEXT NOT NULL, generation TEXT NOT NULL,
              owner_pid INTEGER NOT NULL DEFAULT 0, owner_token TEXT NOT NULL DEFAULT '',
              owner_identity TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL, model TEXT NOT NULL,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              steps_used INTEGER NOT NULL DEFAULT 0, search_calls INTEGER NOT NULL DEFAULT 0,
              max_steps INTEGER NOT NULL, max_search_calls INTEGER NOT NULL,
              timeout_seconds INTEGER NOT NULL, elapsed_seconds REAL NOT NULL DEFAULT 0,
              error_code TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS knowledge_task_chats (
              task_id TEXT PRIMARY KEY REFERENCES knowledge_research_tasks(id) ON DELETE CASCADE,
              chat_id TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS knowledge_task_chat_lookup ON knowledge_task_chats(chat_id);
            """)

    def create(self, body, *, provider, model, max_steps, max_search_calls, timeout_seconds, chat_id=None):
        identifier, timestamp = uuid.uuid4().hex, now()
        body = clean(deepcopy(body))
        with closing(self.knowledge._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if body.get("snapshot") is not None and not _valid_snapshot(db, body["snapshot"]):
                raise ValueError("研究來源已變更，請重新選擇。")
            run_id = memory.log(db, "research_task", body)
            # Explicit binding also covers a source whose first tool has not run.
            db.executemany("INSERT OR IGNORE INTO knowledge_run_sources VALUES(?,?)",
                           [(run_id, sid) for sid in body.get("source_ids", [])])
            db.execute("""INSERT INTO knowledge_research_tasks
              (id,run_id,status,generation,provider,model,created_at,updated_at,
               max_steps,max_search_calls,timeout_seconds)
              VALUES(?,?,'queued',?,?,?,?,?,?,?,?)""",
              (identifier, run_id, uuid.uuid4().hex, provider, model, timestamp, timestamp,
               max_steps, max_search_calls, timeout_seconds))
            if chat_id:
                db.execute("INSERT INTO knowledge_task_chats(task_id,chat_id) VALUES(?,?)", (identifier, chat_id))
        return identifier

    def chat_tasks(self, chat_id):
        with closing(self.knowledge._open()) as db:
            return [dict(row) for row in db.execute("""
                SELECT t.id,t.created_at,t.status FROM knowledge_task_chats link
                JOIN knowledge_research_tasks t ON t.id=link.task_id
                WHERE link.chat_id=? ORDER BY t.created_at DESC""", (chat_id,))]

    def _read(self, db, identifier):
        row = db.execute("SELECT * FROM knowledge_research_tasks WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("找不到這個研究任務。")
        record = dict(row)
        link = db.execute("SELECT chat_id FROM knowledge_task_chats WHERE task_id=?", (identifier,)).fetchone()
        record["chat_id"] = link["chat_id"] if link else None
        run = db.execute("SELECT kind,body FROM runs WHERE id=?", (record["run_id"],)).fetchone()
        try:
            body = json.loads(run["body"]) if run and run["kind"] == "research_task" else {}
        except (ValueError, TypeError):
            body = {}
        valid = isinstance(body, dict) and body.get("version") == 1
        if valid and body.get("snapshot") is not None:
            valid = _valid_snapshot(db, body["snapshot"])
        if not valid:
            record.update(status="stale", error_code="source_changed", updated_at=now())
            db.execute("UPDATE knowledge_research_tasks SET status='stale',error_code='source_changed',updated_at=? WHERE id=?",
                       (record["updated_at"], identifier))
            db.execute("UPDATE runs SET body=? WHERE id=?", (dump({"memory_changed": True,
                "reason": "research_task_sources_changed", "changed_at": record["updated_at"]}), record["run_id"]))
            body = {}
        return record, body

    def load(self, identifier):
        with closing(self.knowledge._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self._read(db, identifier)

    def identifiers(self):
        with closing(self.knowledge._open()) as db:
            return [row[0] for row in db.execute(
                "SELECT id FROM knowledge_research_tasks ORDER BY created_at DESC LIMIT 100")]

    def mutate(self, identifier, operation, *, generation=None, statuses=None):
        with closing(self.knowledge._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            record, body = self._read(db, identifier)
            if (record["status"] == "stale" or
                    (generation is not None and record["generation"] != generation) or
                    (statuses is not None and record["status"] not in statuses)):
                # Commit any revocation performed by _read before signalling stop.
                db.commit()
                raise TaskStopped("任務已停止或資料已變更。")
            operation(record, body)
            body = clean(body)
            encoded = dump(body)
            if len(encoded) > 1500000:
                raise ValueError("研究上下文已達保存上限。")
            record["updated_at"] = now()
            db.execute("UPDATE runs SET body=? WHERE id=?", (encoded, record["run_id"]))
            columns = ("status", "generation", "owner_pid", "owner_token", "owner_identity",
                       "steps_used", "search_calls", "elapsed_seconds", "error_code", "updated_at")
            db.execute("UPDATE knowledge_research_tasks SET " + ",".join(key + "=?" for key in columns) + " WHERE id=?",
                       [record[key] for key in columns] + [identifier])
            return record, body

    def revoke(self, identifier):
        with closing(self.knowledge._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT run_id FROM knowledge_research_tasks WHERE id=?", (identifier,)).fetchone()
            if row:
                db.execute("UPDATE runs SET body=? WHERE id=?", (dump({"memory_changed": True,
                    "reason": "research_evidence_changed", "changed_at": now()}), row[0]))
                db.execute("UPDATE knowledge_research_tasks SET status='stale',error_code='source_changed',updated_at=? WHERE id=?",
                           (now(), identifier))
