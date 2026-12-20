"""Let a running desktop load the new UI while its independent background service stays up."""
from contextlib import closing
from functools import wraps
from importlib import reload
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import RLock
import time

_lock = RLock()
_active = set()
CLOUD_TURN = True
STRATEGY_EDITS = True
_VISUAL_TTL = 30 * 60
_FAILED = "雲端圖文研究未完成。請先核對已用額度，系統不會自動重送。"


def ensure_visual_ui():
    with _lock:
        for name, marker in (("early_winter.task_documents", "VISUAL_TYPES"),
                             ("winter_agents.chat_ui", "VISUAL_COMPOSER")):
            module = sys.modules.get(name)
            if module is not None and not hasattr(module, marker):
                reload(module)


def _open_visual_chat():
    # Rebind the new attachment types before switching an already-open session.
    ensure_visual_ui()
    from early_winter.workbench.navigation import HOME, navigate_main
    navigate_main(HOME)


def reading_shortcut():
    import streamlit as st
    from early_winter.workbench.i18n import tr
    if "agent_conversation_mode" in st.session_state:
        st.button(tr("在助手對話逐頁研究 PPTX 或 PDF", "Study PPTX or PDF page by page in Assistant"),
                  key="winter_visual_shortcut", icon=":material/image:", type="tertiary",
                  on_click=_open_visual_chat)


def legacy_gateway(api, cloud=False, *, strategy=False):
    """Only use the in-process compatibility path on this installation's original service."""
    if not os.environ.get("WINTER_BUDGET_DB"):
        return False
    info = api("/api/health")
    version = info.get("visual_reading")
    if type(version) is int and version >= (3 if strategy else 2 if cloud else 1):
        return False
    if (info.get("service") != "winter-commander" or not info.get("installation") or
            Path(info["installation"]).resolve() != Path(__file__).resolve().parents[1]):
        raise ValueError("無法核對本機工作台版本，請重新啟動 Winter。")
    return True


def _ledger():
    path = Path(os.environ.get("WINTER_BUDGET_DB", "")).resolve()
    if not path.is_file() or path.name != "winter_a5.sqlite3":
        raise ValueError("無法定位本機對話紀錄，請重新啟動 Winter。")
    return path


def _one_turn(function):
    """Cover concurrent tabs during CPU extraction, which has no pending DB row."""
    @wraps(function)
    def guarded(store, cid, *args, **kwargs):
        slot = (_ledger(), cid)
        with _lock:
            if slot in _active:
                raise ValueError("此對話有其他工作進行中，請待完成後再試。")
            _active.add(slot)
        try:
            return function(store, cid, *args, **kwargs)
        finally:
            with _lock:
                _active.discard(slot)
    return guarded


def _check_idle(db, cid):
    """Only expire UI claims. Never change a job owned by the gateway queue."""
    from .coordinator import Coordinator, _now
    if not db.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
        raise ValueError("找不到本機對話。")
    stale = db.execute("""SELECT id FROM jobs WHERE conversation_id=? AND status='visual_processing'
                         AND COALESCE(lease_until, strftime('%s',started_at)+?) <= ?""",
                       (cid, _VISUAL_TTL, time.time())).fetchall()
    for jid, in stale:
        # A suspended session must not be able to reserve another model call.
        # Leave all existing charges and uncertain reservations untouched.
        db.execute("""UPDATE jobs SET status='interrupted', finished_at=?, error=?, lease_until=NULL,
                      options=json_set(options,'$.allow_paid',json('false')) WHERE id=?""",
                   (_now(), _FAILED, jid))
        Coordinator._message(db, cid, jid, "assistant", "A5", _FAILED)
        Coordinator._event(db, jid, "A5", "interrupted", _FAILED)
    if db.execute("""SELECT 1 FROM jobs WHERE conversation_id=?
                    AND status IN ('queued','running','visual_processing')""", (cid,)).fetchone():
        raise ValueError("此對話有其他工作進行中，請待完成後再試。")


@_one_turn
def local_turn(store, cid, draft, progress):
    """An old gateway cannot dispatch visual jobs. Save a completed local chat atomically.

    The gateway still owns the queue. No queued/leased rows are created here. Idempotent,
    conflict-checked appends use the same message and event serializers as the gateway.
    """
    from .coordinator import Coordinator, _dump, _identifier, _now
    from . import visual_chat
    path = _ledger()
    options, question, rid = draft["options"], draft["question"], draft["request_id"]
    if "visual_cloud" in options or options.get("allow_paid") is not False:
        raise ValueError("本機閱讀不接受雲端授權。")
    visual_chat.validate(options, draft["route"], store, cid)
    encoded = _dump(options)
    def snapshot(db):
        _check_idle(db, cid)
        existing = db.execute("SELECT question,requested_options FROM jobs WHERE conversation_id=? AND request_id=?",
                              (cid, rid)).fetchone()
        if existing is not None and existing != (question, encoded):
            raise ValueError("這個請求已送出，內容不同。")
        return existing, db.execute("SELECT max(id) FROM messages WHERE conversation_id=?", (cid,)).fetchone()[0]
    path_uri = path.as_uri() + "?mode=rw"
    with closing(sqlite3.connect(path_uri, uri=True, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        done, before = snapshot(db)
        if done:
            return
    start, jid = _now(), _identifier("job")
    answer = visual_chat.read(dict(draft, conversation_id=cid), store, progress)
    with closing(sqlite3.connect(path_uri, uri=True, timeout=10)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        done, after = snapshot(db)
        if done:
            return
        if after != before:
            raise ValueError("對話已更新，請重新送出問題。")
        now = _now()
        db.execute("""INSERT INTO jobs (id,trace_id,conversation_id,request_id,question,requested_route,
                      route,options,requested_options,as_of,routing,status,result,created_at,started_at,finished_at)
                      VALUES (?,?,?,?,?,'chat','chat',?,?,?,?,'completed',?,?,?,?)""",
                   (jid, _identifier("trace"), cid, rid, question, encoded, encoded, start[:10],
                    _dump(dict(intent="visual_reading", source="rule")), _dump(dict(chat=answer)), start, start, now))
        Coordinator._message(db, cid, jid, "user", "user", question)
        Coordinator._message(db, cid, jid, "assistant", "A5", answer["summary"], answer)
        Coordinator._event(db, jid, "A5", "step_completed", "本機圖文閱讀完成。")
        db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))


@_one_turn
def cloud_turn(store, cid, draft, progress, key):
    """Persist consent before the first call. Only this stream owns the claim.

    The old coordinator never leases visual_processing. A replay cannot resume
    spending, even if the first tab disconnected after a provider accepted a call.
    """
    from . import research_budget, visual_chat, visual_research
    from .coordinator import Coordinator, _dump, _identifier, _now

    path = _ledger()
    uri = path.as_uri() + "?mode=rw"
    options, question, rid = draft["options"], draft["question"], draft["request_id"]
    if (not all(isinstance(v, str) and v.strip() for v in (cid, question, rid))
            or not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key)
            or not isinstance(options, dict) or options.get("visual_cloud") is not True
            or not research_budget.is_paid_allowed(options) or options.get("research_provider") != "openai"):
        raise ValueError("請檢查本次雲端讀圖授權及 OpenAI 連線。")
    visual_chat.validate(options, draft["route"], store, cid)
    requested = _dump(options)
    secret = _dump(key)[1:-1]
    if key in question or key in rid or secret in requested:
        raise ValueError("請移除敏感資訊後再送出。")
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        _check_idle(db, cid)
        existing = db.execute("""SELECT question,requested_options,status FROM jobs
                               WHERE conversation_id=? AND request_id=?""", (cid, rid)).fetchone()
        if existing:
            if existing[:2] != (question, requested):
                raise ValueError("這個請求已送出，內容不同。")
            if existing[2] != "completed":
                raise ValueError(_FAILED)
            return
        db.execute(research_budget.SETTINGS_SCHEMA)
        cap = min(research_budget.checked(research_budget.current_limit(db)),
                  research_budget.checked(options.get("max_usd")))
        spoken = research_budget.requested_limit(question)
        if spoken is not None:
            cap = min(cap, spoken)
        if cap <= 0:
            raise ValueError("本題研究預算為零，未發送雲端請求。")
        jid, start = _identifier("job"), _now()
        job = dict(id=jid, conversation_id=cid, question=question, route="chat",
                   routing=dict(intent="visual_reading", source="rule"),
                   options=dict(options, max_usd=cap, task_budget_usd=cap))
        db.execute("""INSERT INTO jobs (id,trace_id,conversation_id,request_id,question,requested_route,
                      route,options,requested_options,as_of,routing,status,created_at,started_at,lease_until)
                      VALUES (?,?,?,?,?,'chat','chat',?,?,?,?,'visual_processing',?,?,?)""",
                   (jid, _identifier("trace"), cid, rid, question, _dump(job["options"]), requested,
                    start[:10], _dump(job["routing"]), start, start, time.time() + _VISUAL_TTL))
        Coordinator._message(db, cid, jid, "user", "user", question)
        Coordinator._event(db, jid, "A5", "started", "已確認本題雲端圖文研究授權。")
        db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (start, cid))

    def heartbeat(stage, text):
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
            changed = db.execute("""UPDATE jobs SET lease_until=? WHERE id=? AND status='visual_processing'
                                    AND json_type(options,'$.allow_paid')='true'""",
                                 (time.time() + _VISUAL_TTL, jid))
            if changed.rowcount != 1:
                raise ValueError(_FAILED)
        if key not in text and key not in stage:
            progress(stage, text)

    # No transaction is held during parsing, inference or budget settlement.
    # Commit a single terminal record even when Streamlit stops the script.
    answer = None
    try:
        reply = visual_research.read(job, store, heartbeat, key, path, research_budget.DAILY_LIMIT_USD)
        if (not isinstance(reply, dict) or not isinstance(reply.get("summary"), str)
                or not reply["summary"].strip() or secret in _dump(reply)):
            raise ValueError(_FAILED)
        answer = reply
    except Exception:
        raise ValueError(_FAILED) from None
    finally:
        failed = answer is None
        now = _now()
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE jobs SET status=?, result=?, error=?, finished_at=?, lease_until=NULL
                                    WHERE id=? AND status='visual_processing'""",
                                 ("failed" if failed else "completed", _dump({} if failed else dict(chat=answer)),
                                  _FAILED if failed else None, now, jid))
            if changed.rowcount == 1:
                Coordinator._message(db, cid, jid, "assistant", "A5",
                                     _FAILED if failed else answer["summary"], answer)
                Coordinator._event(db, jid, "A5", "failed" if failed else "step_completed",
                                   _FAILED if failed else "雲端圖文研究已結束。")
                db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
    if changed.rowcount != 1:
        raise ValueError(_FAILED)
