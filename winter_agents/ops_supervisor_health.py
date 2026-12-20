"""Inspect status only. No load-time application imports, writes or third-party requests."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import sqlite3
import zlib

from .ops_supervisor_backup import STORES, within, HK

SECTIONS = {
    "macro": "宏觀交易",
    "macro_news": "宏觀新聞",
    "macro_research": "宏觀研究",
    "vibe_factor": "因子交易",
    "ndxbots": "趨勢交易",
    "paper": "本機模擬",
    "strategy": "策略交接",
    "news": "新聞",
    "quant": "量化研究",
}


def _age(now, stamp):
    moment = datetime.fromisoformat(stamp)
    if moment.utcoffset() is None:
        raise ValueError("Missing time zone")
    return (now - moment).total_seconds()


def _late(now, stamp, seconds):
    return bool(stamp and _age(now, stamp) > seconds)


def _daily(db, now, issue):
    row = {k: json.loads(v) for k, v in db.execute("SELECT name,value FROM settings")}
    if not row.get("enabled"):
        return
    if row.get("last_error") or row.get("collection_error"):
        issue("news_error", "每日新聞收集或處理失敗，請核對重試進度。")
    if any(_late(now, row.get(k), 1200) for k in ("next_process_at", "next_collection_at")):
        issue("news_overdue", "每日新聞已超過預定工作時間 20 分鐘。")
    hk = now.astimezone(HK)
    if hk.hour >= 9 and (not row.get("last_collection_at") or
            datetime.fromisoformat(row["last_collection_at"]).astimezone(HK) < hk.replace(
                hour=8, minute=0, second=0, microsecond=0)):
        issue("news_missed", "未見今天香港時間上午八時後的新聞採集紀錄。")
    count = row.get("collection") or {}
    if count.get("partial") or count.get("unavailable"):
        issue("source_partial", "部分新聞來源未能完整採集。", "warning")


def _intents(db, now, issue):
    row = db.execute("SELECT value FROM auto_control WHERE id=1").fetchone()
    if not row:
        return
    data = json.loads(row[0])
    if not data.get("enabled"):
        return
    if data.get("state") == "running":
        if not data.get("heartbeat_at") or _late(now, data["heartbeat_at"], 1200):
            issue("proposal_stalled", "新聞擬單逾 20 分鐘沒有進度。")
    elif _late(now, data.get("next_due_at"), 1200):
        issue("proposal_overdue", "新聞擬單已逾期 20 分鐘。")
    if data.get("last_error"):
        issue("proposal_error", "新聞擬單未能完成。")
    elif data.get("state") == "partial":
        issue("proposal_partial", "本輪新聞擬單資料不完整。", "warning")


def _automation(db, now, issue):
    rows = db.execute("SELECT name,updated_at,state FROM heartbeat").fetchall()
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "local_jobs" in tables:
        job = db.execute("SELECT body FROM local_jobs WHERE name='quant'").fetchone()
        if job and json.loads(job[0]).get("state") in ("failed","interrupted"):
            issue("quant_needs_review","量化工作已中斷或失敗，請核對最後一輪紀錄再決定是否繼續。","warning")
    if "books" in tables and "journal" in tables:
        for account, raw in db.execute("SELECT account,body FROM books"):
            book = json.loads(raw)
            if book.get("halt"):
                issue("paper_halted","有模擬帳戶已暫停開倉，請在帳本核對回撤或公司行動。")
            if book.get("last_review"):
                review = db.execute("SELECT kind FROM journal WHERE account=? AND event=?",
                                    (account,"day:"+book["last_review"])).fetchone()
                if not review or review[0] != "reconciled":
                    issue("paper_unverified_close","有帳戶缺少最新日結或收市價，請檢查帳本。","warning")
    if not rows:
        issue("automation_empty", "尚未收到自動化程序的心跳。", "warning")
    missing = {"paper", "news", "strategy", "quant"} - {row[0] for row in rows}
    if missing and rows:
        issue("automation_incomplete", "部分自動化工作未登記心跳，請檢查工作者。", "warning")
    for name, stamp, state in rows:
        key = name if name in SECTIONS else "other"
        label = SECTIONS.get(name, "自動化")
        if state in ("disabled", "inactive", "paused", "off"):
            continue
        threshold = 1800 if name == "quant" and state == "running" else 300
        if not stamp or not -120 <= _age(now, stamp) <= threshold:
            issue(key + "_stale", label + "心跳已超時或時鐘異常。")
        if state in ("failed", "error", "blocked", "degraded", "missed", "stalled"):
            issue(key + "_blocked", label + "任務受阻，請核對工作紀錄。")


def _queue(db, now, issue):
    rows = db.execute("SELECT name,due,lease,failures,result FROM jobs WHERE enabled=1").fetchall()
    if not rows:
        return
    beat = db.execute("SELECT max(time) FROM heartbeat").fetchone()[0]
    if not beat or now.timestamp() - beat > 300:
        issue("research_stale", "研究工作心跳已超過五分鐘。")
    for _, due, lease, failures, raw in rows:
        result = json.loads(raw or "{}")
        if failures or result.get("incomplete"):
            issue("research_partial", "研究維護工作失敗或回報資料缺口。", "warning")
        if result.get("missed") or result.get("overdue"):
            issue("research_missed", "前瞻研究有漏跑或過期決策，請查核帳本。")
        if now.timestamp() > max(due, lease) + 600:
            issue("research_overdue", "研究維護排程逾期，請檢查工作佇列。")


def _paper(db, now, issue, tables, active_macro):
    # Only current claims, excluding deleted, paused and historical accounts.
    if "realtime_accounts" not in tables:
        return
    for key, packed, digest in db.execute(
            "SELECT d.id,d.body,d.digest FROM desks d JOIN realtime_accounts r ON d.id=r.desk_id"):
        raw = zlib.decompress(packed)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Paper digest mismatch")
        record = json.loads(raw)
        if record.get("mode") != "forward_paper" or record.get("deleted_at"):
            continue
        if record.get("state") != "active":
            if (record.get("account") or {}).get("positions"):
                issue("paused_holding", "暫停的模擬帳戶仍有持倉，請確認保護狀態。")
            continue
        if "forward_monitor_status" in tables:
            status = db.execute("SELECT last_success_at,error IS NOT NULL FROM forward_monitor_status WHERE account_id=?",
                                (key,)).fetchone()
            if status and status[1]:
                issue("forward_error", "模擬更新失敗，請查核成交及報價。")
            if record.get("strategy_kind") == "macro" and (not status or not status[0] or _late(now, status[0], 300)):
                issue("macro_execution_stale", "宏觀帳戶更新已超時。")
        pending = record.get("pending") or {}
        if _late(now, (record.get("local_mandate") or {}).get("expires"), 0):
            issue("mandate_expired", "本機模擬委託授權已過期，未自動續期。", "warning")
        if any(order.get("status") == "awaiting_confirmation" for order in pending.get("orders", [])):
            issue("manual_order", "仍有模擬委託等候逐筆確認。", "warning")
        if (pending.get("engine") or {}).get("status") == "blocked":
            issue("execution_blocked", "執行計劃未完整完成，請核對當日紀錄。")
        if record.get("strategy_kind") == "macro":
            active_macro.add(key)
            from .macro_coverage import warnings
            for code, reason in warnings(db, key, now, tables, record):
                issue(code, reason)
            if "macro_daily" in tables:
                last = db.execute("SELECT outcome FROM macro_daily WHERE account_id=? ORDER BY session DESC LIMIT 1",
                                  (key,)).fetchone()
                if last and last[0] in {"missed", "failed", "degraded", "blocked"}:
                    issue("macro_close", "最新宏觀交易日有漏跑、阻擋或結算異常。")
            if "macro_incidents" in tables:
                last = db.execute("SELECT MAX(last_at) FROM macro_incidents WHERE account_id=?", (key,)).fetchone()[0]
                if last and _age(now, last) < 3600:
                    issue("macro_gap", "宏觀監察最近一小時有異常，請核對風險事件。")


def _macro(db, now, issue, active_macro):
    for key in active_macro:
        row = db.execute("SELECT result FROM macro_status WHERE account_id=?", (key,)).fetchone()
        data = json.loads(row[0]) if row else {}
        if not data.get("updated_at") or _late(now, data["updated_at"], 600):
            issue("macro_research_stale", "宏觀研究逾十分鐘未更新。")
        if data.get("state") in {"waiting_cloud", "waiting_budget"}:
            issue("macro_authorization", "宏觀研究等候模型授權或預算，請查核設定。", "warning")
        if data.get("state") in {"review_failed", "error"}:
            issue("macro_review_failed", "宏觀研究未完成，請檢查研究紀錄。")


def inspect(root, now, health):
    issues = {}
    def issue(code, message, level="error"):
        issues[code] = dict(code=code, level=level, message=message)
    if health.get("daily_news_worker") is False:
        issue("news_offline", "新聞工作者已離線。")
    workers = health.get("forward_workers") or {}
    for key in SECTIONS:
        item = workers.get(key)
        if isinstance(item, dict):
            if not item.get("online") or item.get("error"):
                issue("worker_" + key, SECTIONS[key] + "工作者離線或更新失敗。")
            elif item.get("delayed"):
                issue("slow_" + key, SECTIONS[key] + "工作者延遲超過三分鐘。", "warning")
    active_macro = set()
    jobs = {
        "paper": ("desks", lambda db, t, i: _paper(db, t, i, tables, active_macro)),
        "research": ("macro_status", lambda db, t, i: _macro(db, t, i, active_macro)),
        "automation": ("heartbeat", _automation),
        "intents": ("auto_control", _intents),
        "news_schedule": ("settings", _daily),
        "queue": ("jobs", _queue),
    }
    for key, (table, check) in jobs.items():
        try:
            path = within(root, STORES.get(key, "data/evidence_ops/queue.sqlite3"))
            if not path.is_file():
                if key == "research" and active_macro:
                    issue("macro_no_status", "尚未收到宏觀研究紀錄。", "warning")
                continue
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                db.execute("PRAGMA query_only=ON")
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if table in tables:
                    check(db, now, issue)
                elif key == "automation":
                    issue("automation_missing", "找不到自動化工作心跳。")
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, zlib.error, AttributeError, OverflowError, RecursionError):
            # Never copy raw provider/SQLite errors or authentication data into alerts.
            issue("unreadable_" + key, "工作紀錄無法讀取或驗證，請核對 " + key + " 資料庫。")
    return issues
