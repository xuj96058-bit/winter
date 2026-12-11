"""Explicit, durable whole-book learning with bounded background workers.

The ledger contains identifiers, counters, hashes and safe status messages only.
Keys live in the worker closure; original text and validated understanding stay
in KnowledgeStore. Rendering/polling never starts or resumes model requests.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import threading
import uuid

from memory_training import memory_agent as memory
from memory_training.knowledge_store import KnowledgeStore
from . import chat, knowledge_learning as learning


MAX_CALLS = 10000
_OWNER_TOKEN = uuid.uuid4().hex
_WORKERS = {}
_LOCK = threading.RLock()
_USAGE_FIELDS = {"prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"}
_ERRORS = {
    "model_error": "模型請求或理解格式未通過，已保留完成部分；請檢查連線後手動續跑。",
    "budget_exhausted": "本次學習已達請求上限；已完成內容保留，不會自動增加額度或重送。",
    "paused": "已停止後續請求；進行中的請求可能已計費，其晚到結果不會寫回。",
    "source_changed": "來源或記憶已變更，已停止此工作；可在來源仍有效時重新確認並續跑。",
    "interrupted": "先前的執行程序已結束；完成部分已保存，請手動續跑。",
    "unexpected_error": "學習程序未完成；已保留完成部分，沒有自動重試。",
}


def _dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _schema(store):
    with closing(store._open()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS knowledge_book_learning (
          job_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,guard_job_id TEXT NOT NULL,
          provider TEXT NOT NULL,model TEXT NOT NULL,include_derived INTEGER NOT NULL,
          status TEXT NOT NULL,phase TEXT NOT NULL,max_calls INTEGER NOT NULL,
          selection_json TEXT NOT NULL,completed_json TEXT NOT NULL,
          initial_pending_count INTEGER NOT NULL,current_memory_id INTEGER,
          generation TEXT NOT NULL,owner_pid INTEGER NOT NULL,owner_token TEXT NOT NULL,
          owner_identity TEXT NOT NULL,error_code TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS knowledge_book_learning_active_source
          ON knowledge_book_learning(source_id) WHERE status='running';
        CREATE TABLE IF NOT EXISTS knowledge_book_learning_calls (
          id INTEGER PRIMARY KEY,job_id TEXT NOT NULL,generation TEXT NOT NULL,
          phase TEXT NOT NULL,memory_id INTEGER,request_hash TEXT NOT NULL,
          status TEXT NOT NULL,usage_json TEXT NOT NULL DEFAULT '{}',
          error_code TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS knowledge_book_learning_tickets (
          job_id TEXT PRIMARY KEY,generation TEXT NOT NULL,kind TEXT NOT NULL,
          note_id INTEGER,token TEXT NOT NULL);
        """)
        db.commit()


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_book_learning'").fetchone() is not None


def _process_identity(pid):
    """Return process creation identity, None if dead, '?' if access is denied."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None if ctypes.get_last_error() in (87, 1168) else "?"
        try:
            exit_code = wintypes.DWORD()
            if kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            return "?"
        finally:
            kernel.CloseHandle(handle)
    stat = Path(f"/proc/{pid}/stat")
    try:
        if stat.exists():
            return stat.read_text().rsplit(")", 1)[1].split()[19]
        os.kill(pid, 0)  # POSIX signal 0 only checks process existence.
        return "?"
    except ProcessLookupError:
        return None
    except (OSError, ValueError, IndexError):
        return "?"


def _worker_key(store, job_id):
    return str(store.path.resolve()), job_id


def _owner_alive(store, row):
    if row["owner_pid"] == os.getpid():
        if row["owner_token"] != _OWNER_TOKEN:
            return False
        worker = _WORKERS.get(_worker_key(store, row["job_id"]))
        return bool(worker and worker[0] == row["generation"] and worker[1].is_alive())
    identity = _process_identity(row["owner_pid"])
    return identity is not None and (identity == "?" or row["owner_identity"] == "?" or identity == row["owner_identity"])


def _selection(store, source_id, include_derived):
    detail = store.source_detail(source_id)
    if detail["source"]["status"] != "ready":
        raise ValueError("來源已刪除，不能開始或續跑學習。")
    rows = [item for item in detail["memories"] if item["status"] == "active"
            and (include_derived or item["kind"] in ("source_excerpt", "user_added"))]
    if not rows:
        raise ValueError("此來源沒有目前有效且符合範圍的記憶。")
    return rows


class _Stopped(chat.ChatError):
    pass


class _Budget(chat.ChatError):
    pass


def _row(db, job_id):
    row = db.execute("SELECT * FROM knowledge_book_learning WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError("找不到這次整本學習工作。")
    return row


def _scope_matches(db, row):
    current = [(item[0], item[1]) for item in db.execute(
        "SELECT n.id,m.revision FROM knowledge_memory_sources s JOIN notes n ON n.id=s.note_id "
        "JOIN knowledge_memory_state m ON m.note_id=n.id JOIN knowledge_memories k ON k.note_id=n.id "
        "WHERE s.source_id=? AND n.deleted_at IS NULL AND m.stale=0 AND (? OR k.kind IN ('source_excerpt','user_added')) ORDER BY n.id",
        (row["source_id"], row["include_derived"]))]
    expected = sorted((item["id"], item["revision"]) for item in json.loads(row["selection_json"]))
    return current == expected


def _guard(db, row, generation):
    guard = db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (row["guard_job_id"],)).fetchone()
    source = db.execute("SELECT status FROM knowledge_sources WHERE id=?", (row["source_id"],)).fetchone()
    if (row["generation"] != generation or row["status"] != "running"
            or not guard or guard[0] != "running" or not source or source[0] != "ready" or not _scope_matches(db, row)):
        raise _Stopped(_ERRORS["source_changed"])


def _check(store, job_id, generation):
    with closing(store._open()) as db:
        row = _row(db, job_id)
        _guard(db, row, generation)
        return dict(row)


def _fence_ticket(db, row):
    """Stop the owned commit ticket, without cancelling a newer manual update."""
    ticket = db.execute("SELECT * FROM knowledge_book_learning_tickets WHERE job_id=? AND generation=?",
                        (row["job_id"], row["generation"])).fetchone()
    if ticket:
        table, column, ident = (("knowledge_memory_learning", "note_id", ticket["note_id"])
                                if ticket["kind"] == "memory" else
                                ("knowledge_source_learning", "source_id", row["source_id"]))
        db.execute(f"UPDATE {table} SET status=CASE WHEN body='{{}}' THEN 'pending' ELSE 'stale' END,token='',error='',updated_at=? WHERE {column}=? AND token=? AND status='updating'",
                   (memory.utc_now(), ident, ticket["token"]))
    db.execute("DELETE FROM knowledge_book_learning_tickets WHERE job_id=? AND generation=?", (row["job_id"], row["generation"]))


def _finish(store, job_id, generation, status, error_code=""):
    with closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, job_id)
        if row["generation"] != generation or row["status"] != "running":
            return
        guard = db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (row["guard_job_id"],)).fetchone()
        source = db.execute("SELECT status FROM knowledge_sources WHERE id=?", (row["source_id"],)).fetchone()
        if not guard or guard[0] != "running" or not source or source[0] != "ready" or not _scope_matches(db, row):
            status, error_code = "cancelled", "source_changed"
        _fence_ticket(db, row)
        db.execute("UPDATE knowledge_book_learning SET status=?,error_code=?,current_memory_id=NULL,updated_at=? WHERE job_id=?",
                   (status, error_code, memory.utc_now(), job_id))
        db.execute("UPDATE knowledge_jobs SET status=?,completed_at=? WHERE id=? AND status='running'",
                   ("complete" if status == "complete" else "cancelled", memory.utc_now(), row["guard_job_id"]))


def _state(store, job_id):
    with _LOCK, closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, job_id)
        source = store._source(db, row["source_id"])
        guard = db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (row["guard_job_id"],)).fetchone()
        if row["status"] == "running":
            status = code = None
            if not guard or guard[0] != "running" or source["status"] != "ready" or not _scope_matches(db, row):
                status, code = "cancelled", "source_changed"
            elif not _owner_alive(store, row):
                status, code = "interrupted", "interrupted"
            if status:
                _fence_ticket(db, row)
                db.execute("UPDATE knowledge_book_learning SET status=?,error_code=?,current_memory_id=NULL,updated_at=? WHERE job_id=?",
                           (status, code, memory.utc_now(), job_id))
                db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE id=? AND status='running'",
                           (memory.utc_now(), row["guard_job_id"]))
                row = _row(db, job_id)
        calls = [dict(value) for value in db.execute("SELECT status,usage_json FROM knowledge_book_learning_calls WHERE job_id=? ORDER BY id", (job_id,))]
        selection = json.loads(row["selection_json"])
        completed = json.loads(row["completed_json"])
        usage = {}
        for call in calls:
            for name, count in json.loads(call["usage_json"]).items():
                usage[name] = usage.get(name, 0) + count
        # Counts refer to the current source/scope; completed_count is this run.
        items = [store._memory(db, item[0]) for item in db.execute("SELECT note_id FROM knowledge_memory_sources WHERE source_id=?", (row["source_id"],))]
        items = [item for item in items if item["status"] == "active" and
                 (row["include_derived"] or item["kind"] in ("source_excerpt", "user_added"))]
        ready = sum(item["learning"]["status"] == "ready" for item in items)
        current_ready = {(item["id"], item["revision"]) for item in items if item["learning"]["status"] == "ready"}
        completed_pairs = {(item["id"], item["revision"]) for item in completed if isinstance(item, dict)}
        remaining = max(0, row["max_calls"] - len(calls))
        return {"job_id": row["job_id"], "source_id": row["source_id"], "source_status": source["status"],
                "provider": row["provider"], "model": row["model"], "include_derived": bool(row["include_derived"]),
                "status": row["status"], "phase": row["phase"], "total_count": len(items), "ready_count": ready,
                "pending_count": len(items) - ready, "scope_total_count": len(selection),
                "initial_pending_count": row["initial_pending_count"], "completed_count": len(completed_pairs & current_ready),
                "current_memory_id": row["current_memory_id"], "max_calls": row["max_calls"],
                "calls_reserved": len(calls), "calls_completed": sum(call["status"] == "complete" for call in calls),
                "calls_failed": sum(call["status"] == "failed" for call in calls), "remaining_calls": remaining,
                "calls_discarded": sum(call["status"] == "discarded" for call in calls),
                "usage": usage, "error_code": row["error_code"], "error": _ERRORS.get(row["error_code"], ""),
                "created_at": row["created_at"], "updated_at": row["updated_at"],
                "can_stop": row["status"] == "running",
                "can_resume": row["status"] in ("paused", "failed", "interrupted", "cancelled")
                              and source["status"] == "ready" and remaining > 0}


def get_learning(store, source_id):
    """Inspect durable progress; reclaim an orphan, but never start requests."""
    with closing(store._open()) as db:
        if not _exists(db):
            return None
        row = db.execute("SELECT job_id FROM knowledge_book_learning WHERE source_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (source_id,)).fetchone()
    return _state(store, row[0]) if row else None


def _set_phase(store, job_id, generation, phase, memory_id=None, completed=None):
    with closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, job_id)
        _guard(db, row, generation)
        values = json.loads(row["completed_json"])
        if completed is not None and completed not in values:
            values.append(completed)
        db.execute("DELETE FROM knowledge_book_learning_tickets WHERE job_id=? AND generation=?", (job_id, generation))
        db.execute("UPDATE knowledge_book_learning SET phase=?,current_memory_id=?,completed_json=?,updated_at=? WHERE job_id=?",
                   (phase, memory_id, _dump(values), memory.utc_now(), job_id))


def _requester(store, job_id, generation, api_key, request):
    def send(provider_id, model, key, instruction, data, *, images=None):
        content = _dump(data)
        if len(content) > learning.MAX_INPUT_CHARS:
            raise chat.ChatError(_ERRORS["model_error"])
        request_hash = hashlib.sha256(_dump({"provider": provider_id, "model": model, "instruction": instruction, "data": data}).encode()).hexdigest()
        with closing(store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = _row(db, job_id)
            _guard(db, row, generation)
            calls = db.execute("SELECT count(*) FROM knowledge_book_learning_calls WHERE job_id=?", (job_id,)).fetchone()[0]
            if calls >= row["max_calls"]:
                raise _Budget(_ERRORS["budget_exhausted"])
            kind = "memory" if row["phase"] == "memories" else "source"
            ticket = (db.execute("SELECT token FROM knowledge_memory_learning WHERE note_id=? AND status='updating'", (row["current_memory_id"],)).fetchone()
                      if kind == "memory" else db.execute("SELECT token FROM knowledge_source_learning WHERE source_id=? AND status='updating'", (row["source_id"],)).fetchone())
            if not ticket:
                raise _Stopped(_ERRORS["source_changed"])
            db.execute("INSERT OR REPLACE INTO knowledge_book_learning_tickets VALUES(?,?,?,?,?)", (job_id, generation, kind, row["current_memory_id"], ticket[0]))
            ident = db.execute("INSERT INTO knowledge_book_learning_calls(job_id,generation,phase,memory_id,request_hash,status,created_at) VALUES(?,?,?,?,?,'reserved',?)",
                               (job_id, generation, row["phase"], row["current_memory_id"], request_hash, memory.utc_now())).lastrowid
        try:
            _check(store, job_id, generation)
            if images:
                value, metadata = request(provider_id, model, key, instruction, data, images=images)
            else:
                value, metadata = request(provider_id, model, key, instruction, data)
            value = json.loads(_dump(value).replace(api_key, "[API Key 已隱藏]"))
            _check(store, job_id, generation)
            usage = {name: count for name, count in metadata.get("usage", {}).items()
                     if name in _USAGE_FIELDS and type(count) is int and count >= 0}
            with closing(store._open()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                _guard(db, _row(db, job_id), generation)
                db.execute("UPDATE knowledge_book_learning_calls SET status='complete',usage_json=? WHERE id=?", (_dump(usage), ident))
            saved_metadata = {"provider": provider_id, "model": model, "usage": usage}
            if images:
                saved_metadata.update(image_count=len(images), image_ids=[item["id"] for item in images])
            return value, saved_metadata
        except Exception as error:
            code = "source_changed" if isinstance(error, _Stopped) else "model_error"
            with closing(store._open()) as db, db:
                db.execute("UPDATE knowledge_book_learning_calls SET status=?,error_code=? WHERE id=? AND status='reserved'",
                           ("discarded" if isinstance(error, _Stopped) else "failed", code, ident))
            if isinstance(error, _Stopped):
                raise
            raise chat.ChatError(_ERRORS["model_error"]) from None
    return send


def _work(path, job_id, generation, provider, model, api_key, request, output_language):
    store = None
    try:
        store = KnowledgeStore(path)
        row = _check(store, job_id, generation)
        send = _requester(store, job_id, generation, api_key, request or learning.learning_request(output_language))
        for selected in json.loads(row["selection_json"]):
            _check(store, job_id, generation)
            item = store.memory_detail(selected["id"])["memory"]
            if item["status"] != "active" or item["revision"] != selected["revision"]:
                raise _Stopped(_ERRORS["source_changed"])
            if item["learning"]["status"] == "ready":
                continue
            _set_phase(store, job_id, generation, "memories", item["id"])
            learning._learn_one(store, item["id"], provider, model, api_key, requester=send)
            _set_phase(store, job_id, generation, "memories", completed={"id": item["id"], "revision": item["revision"]})
        _set_phase(store, job_id, generation, "summary")
        source = store.source_detail(row["source_id"])["source"]
        if source["learning"]["status"] != "ready":
            result = learning.refresh_source_summary(store, row["source_id"], provider, model, api_key, requester=send, output_language=output_language)
            if result["error"]:
                _check(store, job_id, generation)
                # refresh_source_summary returns safe errors; do not persist raw
                # provider/callback text or infer successful whole-book learning.
                if result["error"] == _ERRORS["budget_exhausted"]:
                    raise _Budget(_ERRORS["budget_exhausted"])
                raise chat.ChatError(_ERRORS["model_error"])
        _check(store, job_id, generation)
        _finish(store, job_id, generation, "complete")
    except Exception as error:
        code = "budget_exhausted" if isinstance(error, _Budget) else "source_changed" if isinstance(error, _Stopped) else "model_error" if isinstance(error, chat.ChatError) else "unexpected_error"
        if store is not None:
            _finish(store, job_id, generation, "cancelled" if isinstance(error, _Stopped) else "failed", code)
    finally:
        with _LOCK:
            key = str(Path(path).resolve()), job_id
            if key in _WORKERS and _WORKERS[key][0] == generation:
                del _WORKERS[key]


def _launch(store, job_id, generation, provider, model, api_key, requester, background, output_language):
    args = (store.path, job_id, generation, provider, model, api_key, requester, output_language)
    worker = threading.Thread(target=_work, args=args, name="early-winter-book-learning", daemon=True) if background else threading.current_thread()
    with _LOCK:
        _WORKERS[_worker_key(store, job_id)] = (generation, worker)
        if background:
            worker.start()
    if not background:
        _work(*args)


def _cap(value, minimum=1):
    if type(value) is not int or not minimum <= value <= MAX_CALLS:
        raise ValueError(f"請求總上限必須介於 {minimum} 至 {MAX_CALLS}。")
    return value


def _research_running(db, source_id):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_book_runs'").fetchone():
        return db.execute("SELECT 1 FROM knowledge_book_runs r JOIN knowledge_jobs j ON j.id=r.job_id WHERE r.source_id=? AND r.status='running' AND j.status='running'", (source_id,)).fetchone() is not None
    return False


def start_learning(store, source_id, provider_id, model, api_key, *, include_derived=False,
                   max_calls=None, requester=None, background=True, output_language="zh-Hant"):
    """Start an explicit worker; duplicate clicks return the existing source job."""
    _, model, api_key = learning._configuration(provider_id, model, api_key)
    if type(include_derived) is not bool or type(background) is not bool:
        raise ValueError("學習範圍與背景執行設定無效。")
    _schema(store)
    previous = get_learning(store, source_id)
    if previous and previous["status"] == "running":
        return previous
    selected = _selection(store, source_id, include_derived)
    pending = sum(item["learning"]["status"] != "ready" for item in selected)
    cap = _cap(pending + learning.MAX_SUMMARY_CALLS if max_calls is None else max_calls)
    guard = store.begin_job(memory_ids=[item["id"] for item in selected], source_ids=[source_id])
    job_id, generation = str(uuid.uuid4()), uuid.uuid4().hex
    now = memory.utc_now()
    with _LOCK:
        with closing(store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT job_id FROM knowledge_book_learning WHERE source_id=? AND status='running'", (source_id,)).fetchone()
            if existing or _research_running(db, source_id):
                db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE id=?", (now, guard["id"]))
                db.commit()
                if existing:
                    return _state(store, existing[0])
                raise ValueError("本書已有執行中的策略研究，請完成或停止後再學習整本。")
            if db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (guard["id"],)).fetchone()[0] != "running":
                raise ValueError("來源或記憶已變更，請重新開始。")
            current = [store._memory(db, item["id"]) for item in selected]
            if any(item["status"] != "active" for item in current):
                raise ValueError("來源或記憶已變更，請重新開始。")
            db.execute("INSERT INTO knowledge_book_learning VALUES(?,?,?,?,?,?,'running','memories',?,?,?, ?,NULL,?,?,?,?, '',?,?)",
                       (job_id, source_id, guard["id"], provider_id, model, int(include_derived), cap,
                        _dump([{"id": item["id"], "revision": item["revision"]} for item in current]), "[]", pending,
                        generation, os.getpid(), _OWNER_TOKEN, _process_identity(os.getpid()) or "?", now, now))
        _launch(store, job_id, generation, provider_id, model, api_key, requester, background, output_language)
    return _state(store, job_id)


def stop_learning(store, job_id):
    """Stop future calls and fence a response already in flight; retain progress."""
    with closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, job_id)
        if row["status"] == "running":
            _fence_ticket(db, row)
            db.execute("UPDATE knowledge_book_learning SET status='paused',error_code='paused',updated_at=? WHERE job_id=?", (memory.utc_now(), job_id))
            db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE id=? AND status='running'", (memory.utc_now(), row["guard_job_id"]))
    return _state(store, job_id)


def resume_learning(store, job_id, provider_id, model, api_key, *, requester=None, background=True, max_calls=None, output_language="zh-Hant"):
    """Explicitly resume current pending versions without retrying completed notes.

max_calls, when supplied, is an explicit replacement *total* budget. Past failed
or interrupted requests remain counted; there are no automatic refunds.
"""
    _, model, api_key = learning._configuration(provider_id, model, api_key)
    if type(background) is not bool:
        raise ValueError("背景執行設定無效。")
    previous = _state(store, job_id)
    if previous["status"] in ("running", "complete"):
        return previous
    selected = _selection(store, previous["source_id"], previous["include_derived"])
    cap = _cap(previous["max_calls"] if max_calls is None else max_calls, previous["calls_reserved"] + 1)
    guard = store.begin_job(memory_ids=[item["id"] for item in selected], source_ids=[previous["source_id"]])
    generation = uuid.uuid4().hex
    with _LOCK:
        with closing(store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = _row(db, job_id)
            existing = db.execute("SELECT job_id FROM knowledge_book_learning WHERE source_id=? AND status='running'", (row["source_id"],)).fetchone()
            if existing or _research_running(db, row["source_id"]):
                db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE id=?", (memory.utc_now(), guard["id"]))
                db.commit()
                if existing:
                    return _state(store, existing[0])
                raise ValueError("本書已有執行中的策略研究，請完成或停止後續跑。")
            if db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (guard["id"],)).fetchone()[0] != "running":
                raise ValueError("來源或記憶已變更，請重新續跑。")
            current = [store._memory(db, item["id"]) for item in selected]
            db.execute("UPDATE knowledge_book_learning SET guard_job_id=?,provider=?,model=?,status='running',phase='memories',max_calls=?,selection_json=?,current_memory_id=NULL,generation=?,owner_pid=?,owner_token=?,owner_identity=?,error_code='',updated_at=? WHERE job_id=?",
                       (guard["id"], provider_id, model, cap,
                        _dump([{"id": item["id"], "revision": item["revision"]} for item in current]), generation,
                        os.getpid(), _OWNER_TOKEN, _process_identity(os.getpid()) or "?", memory.utc_now(), job_id))
        _launch(store, job_id, generation, provider_id, model, api_key, requester, background, output_language)
    return _state(store, job_id)
