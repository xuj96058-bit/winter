"""Save a strategy revision in a running, pre-revision desktop without queuing its old worker."""
from contextlib import closing, contextmanager
import re
import sqlite3
import time

from . import research_budget, visual_upgrade
from .coordinator import Coordinator, _dump, _identifier, _now


_OPTIONS = {"allow_paid", "output_language", "research_provider", "research_model",
            "max_usd", "autonomous_research", "continue_result_id"}
_FAILED = "未能完成圖文策略改稿。已停止，請核對任務紀錄及本題費用。"


@contextmanager
def _transaction(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db


def _validate(cid, draft, key):
    from early_winter.workbench.research_api import RATES
    if (not isinstance(draft, dict) or draft.get("conversation_id", cid) != cid
            or set(draft) - {"conversation_id", "question", "route", "request_id", "options"}):
        raise ValueError("請在原對話修改這份策略。")
    question, route, rid, opts = (draft.get(k) for k in ("question", "route", "request_id", "options"))
    if (not all(isinstance(v, str) and v.strip() for v in (cid, question, rid))
            or route not in ("auto", "a3") or not isinstance(opts, dict) or set(opts) - _OPTIONS
            or any(type(opts.get(k, False)) is not bool for k in ("allow_paid", "autonomous_research"))
            or opts.get("output_language", "zh-Hant") not in ("zh-Hant", "en")
            or opts.get("research_provider", "openai") != "openai"
            or ("research_model" in opts and
                (not isinstance(opts["research_model"], str) or opts["research_model"] not in RATES))
            or ("continue_result_id" in opts and
                (not isinstance(opts["continue_result_id"], str) or not opts["continue_result_id"]))):
        raise ValueError("請在助手對話單獨提出圖文策略修改要求。")
    if "max_usd" in opts:
        research_budget.checked(opts["max_usd"])
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key)
                            or key in question or key in rid or _dump(key)[1:-1] in _dump(opts)):
        raise ValueError("請檢查連線並移除敏感資訊後再送出。")
    return question.strip(), route, rid, opts


@visual_upgrade._one_turn
def run(store, cid, draft, key=None):
    """Commit consent before preparation, then publish only a non-executable draft."""
    from . import visual_strategy
    path = visual_upgrade._ledger()
    question, route, rid, opts = _validate(cid, draft, key)
    requested = _dump(opts)
    with _transaction(path) as db:
        visual_upgrade._check_idle(db, cid)
        previous = db.execute("""SELECT question,requested_route,requested_options,id,status,route
                                 FROM jobs WHERE conversation_id=? AND request_id=?""", (cid, rid)).fetchone()
        if previous:
            if previous[:3] != (question, route, requested) or previous["route"] != "strategy_draft":
                raise ValueError("這個請求已送出，內容不同。")
            if previous["status"] != "completed":
                raise ValueError(_FAILED)
            return previous["id"]
        db.execute(research_budget.SETTINGS_SCHEMA)
        cap = research_budget.checked(research_budget.current_limit(db))
        if "max_usd" in opts:
            cap = min(cap, opts["max_usd"])
        spoken = research_budget.requested_limit(question)
        if spoken is not None:
            cap = min(cap, spoken)
        options = dict(opts, task_budget_usd=cap, max_usd=cap,
                       allow_paid=cap > 0 and research_budget.is_paid_allowed(opts))
        routing = visual_strategy.dispatch(db, cid, question, route, options, cutoff=None)
        if not routing or not routing.get("visual_source_job_id") or routing.get("intent") != "strategy_draft":
            raise ValueError("找不到這段對話中可延續的圖文策略。請指定原來的圖文研究。")
        options = visual_strategy.authorize(routing, options, question, key)
        cloud = options.get("visual_revision_cloud") is True
        if cloud and (not key or not research_budget.is_paid_allowed(opts) or not research_budget.is_paid_allowed(options)
                      or cap <= 0 or options.get("max_usd") != cap or options.get("task_budget_usd") != cap):
            raise ValueError("請重新確認本題雲端改稿授權與預算。")
        jid, start = _identifier("job"), _now()
        job = dict(id=jid, conversation_id=cid, question=question, route="strategy_draft", options=options,
                   routing=routing, as_of=routing.get("as_of") or start[:10])
        db.execute("""INSERT INTO jobs (id,trace_id,conversation_id,request_id,question,requested_route,
                      route,options,requested_options,as_of,routing,status,created_at,started_at,lease_until)
                      VALUES (?,?,?,?,?,?,'strategy_draft',?,?,?,?,'visual_processing',?,?,?)""",
                   (jid, _identifier("trace"), cid, rid, question, route, _dump(options), requested, job["as_of"],
                    _dump(routing), start, start, time.time() + visual_upgrade._VISUAL_TTL))
        Coordinator._message(db, cid, jid, "user", "user", question)
        Coordinator._event(db, jid, "A3", "dispatched", "正在修改圖文策略草稿。", method="strategy.review")
        db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (start, cid))

    # Never hold a SQLite writer while preparing the draft or settling its own model ledger.
    artifact, encoded = None, "{}"
    try:
        reply = visual_strategy.prepare(job, path, key if cloud else None, research_budget.DAILY_LIMIT_USD)
        if (not isinstance(reply, dict) or reply.get("type") != "strategy_draft" or reply.get("status") != "clarify"
                or reply.get("draft_job_id") != jid or reply.get("revision") != routing["revision"]
                or reply.get("visual_source_job_id") != routing["visual_source_job_id"]
                or reply.get("previous_draft_id") != routing.get("previous_draft_id")
                or reply.get("spec") is not None or reply.get("execution_authorized")
                or not all(isinstance(reply.get(k), str) and reply[k].strip() for k in ("summary", "markdown"))):
            raise ValueError(_FAILED)
        encoded = _dump(dict(strategy_draft=reply))
        if key and _dump(key)[1:-1] in encoded:
            raise ValueError(_FAILED)
        artifact = reply
    except Exception:
        raise ValueError(_FAILED) from None
    finally:
        now = _now()
        with _transaction(path) as db:
            changed = db.execute("""UPDATE jobs SET status=?,result=?,error=?,finished_at=?,lease_until=NULL
                                    WHERE id=? AND status='visual_processing'""",
                                 ("completed" if artifact else "failed", encoded if artifact else "{}",
                                  None if artifact else _FAILED, now, jid))
            if changed.rowcount != 1:
                raise ValueError(_FAILED)
            Coordinator._message(db, cid, jid, "assistant", "A3", artifact["summary"] if artifact else _FAILED, artifact)
            Coordinator._event(db, jid, "A3", "step_completed" if artifact else "failed",
                               "圖文策略草稿已保存。" if artifact else _FAILED)
            db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
    return jid
