"""CEO status from local receipts. No worker, model, account or credential APIs."""
from contextlib import closing, contextmanager
from datetime import date, datetime
from hashlib import sha256
import json
import math
import sqlite3
import zlib

from runtime import storage_root
from .ops_supervisor import STALE
from .ops_supervisor_backup import HK, UTC, STORES, within
from .research_budget import DAILY_LIMIT_USD

_WORKERS = ("paper", "strategy", "news", "quant")
_UNREADABLE = (OSError, sqlite3.Error, TypeError, ValueError, KeyError, OverflowError, zlib.error, RecursionError)
_LEVELS = {"error": 0, "warning": 1, "info": 2}


def _moment(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("Missing timezone")
    return instant.astimezone(UTC)


@contextmanager
def _read(root, name):
    path = within(root, STORES[name])
    if not path.is_file():
        raise FileNotFoundError(name)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def _receipt(root, relative):
    path = within(root, "data/ops/" + relative)
    if path.stat().st_size > 256 * 1024:
        raise ValueError("Oversized receipt")
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("Invalid receipt")
    return obj


def _money(amount):
    value = float(amount)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid ledger amount")
    return value


def _budget(root, now, data, issue):
    # The normal budget summary tries to create its schema. Only project today's
    # ledger here, applying the same expiry rules without sweeping any leases.
    spent = reserved = estimated = 0.0
    with _read(root, "commander") as db:
        rows = db.execute("""SELECT state,reserved_usd,charged_usd,conservative_estimate,lease_until
                             FROM daily_budget_ledger WHERE hk_date=?""", (now.astimezone(HK).date().isoformat(),))
        for state, amount, charge, estimate, expiry in rows:
            if state == "released":
                continue
            if state in ("reserved_unsubmitted", "in_flight"):
                if _moment(expiry) > now:
                    reserved += _money(amount)
                    continue
                if state == "reserved_unsubmitted":
                    continue
                state, charge = "expired_uncertain", amount
            if state not in ("settled", "expired_uncertain"):
                raise ValueError("Unexpected charge state")
            value = _money(amount if charge is None else charge)
            spent += value
            if estimate or state == "expired_uncertain" or charge is None:
                estimated += value
    spent, reserved = round(_money(spent), 6), round(_money(reserved), 6)
    available = max(0.0, round(DAILY_LIMIT_USD - spent - reserved, 6))
    data["budget"].update(spent=spent, reserved=reserved, available=available, estimated=round(estimated, 6))
    if not available:
        issue("budget_full", "warning", "settings", "今日 API 額度已用完或預留，請核對預算。",
              "Today's API budget is spent or reserved. Review the budget.")
    if estimated:
        issue("budget_estimated", "info", "settings", "已用額含保守估算，請核對 API 用量。",
              "Spending includes conservative estimates. Check API usage.")


def _supervisor(root, now, data, issue):
    status = _receipt(root, "status.json")
    mode = status["mode"]
    if mode not in ("managed", "observing", "starting", "locked", "backoff", "stopped", "failed", "offline"):
        raise ValueError("Unknown supervisor mode")
    stamp = _moment(status["observed_at"])
    data["supervisor_at"] = stamp.isoformat()
    if not -60 <= (now - stamp).total_seconds() <= STALE and mode not in ("stopped", "failed"):
        data["supervisor"] = "offline"
        issue("supervisor_stale", "warning", "automation", "獨立監察未有近期回報，請檢查監察器。",
              "No recent supervisor report. Check the supervisor.")
        return
    data["supervisor"] = mode
    if mode in ("stopped", "failed", "offline"):
        issue("supervisor_offline", "error" if mode == "failed" else "warning", "automation",
              "獨立監察已停止或離線，請核對重啟保障。", "The supervisor is offline or stopped. Check restart coverage.")
        return
    if mode in ("locked", "backoff") or status.get("misses"):
        issue("service_waiting", "warning", "automation", "監察器正在等待服務回應或重啟，請檢查運行狀態。",
              "The supervisor is awaiting a service response or restart. Check service health.")
    alerts = status.get("alerts") or []
    # Omit messages, untrusted identifiers and diagnostic details.
    if alerts:
        errors = any(isinstance(a, dict) and a.get("level") == "error" for a in alerts)
        issue("supervisor_alerts", "error" if errors else "warning", "automation",
              "監察器仍有未解除的告警，請查看運行狀態。", "Open supervisor alerts need review in automation health.")


def _workers(root, now, data, issue):
    with _read(root, "automation") as db:
        rows = {name: (stamp, state) for name, stamp, state in db.execute(
            "SELECT name,updated_at,state FROM heartbeat") if name in _WORKERS}
    if not rows:
        raise ValueError("No reports")
    good = 0
    for name, (stamp, state) in rows.items():
        if state not in ("ok", "running"):
            continue
        try:
            age = (now - _moment(stamp)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            continue
        threshold = 1800 if name == "quant" and state == "running" else 300
        good += -120 <= age <= threshold
    data["workers_ok"] = good
    if good < len(_WORKERS):
        issue("worker_health", "warning", "automation", "部分自動化工作未正常回報，請檢查心跳及工作狀態。",
              "Some automation workers need attention. Review heartbeats and worker status.")


def _backup(root, now, data, issue):
    receipt = _receipt(root, "backups/latest.json")
    checked, day = _moment(receipt["verified_at"]), date.fromisoformat(receipt["day"])
    covered = receipt["covered"]
    slot = f"winter-{day.toordinal() % 7}.zip"
    if (checked > now or day > checked.astimezone(HK).date() or not isinstance(covered, list)
            or not covered or not set(covered) <= STORES.keys() or len(set(covered)) != receipt["stores"]
            or receipt["file"] != slot or not within(root, "data/ops/backups/" + slot).is_file()):
        raise ValueError("Unconfirmed backup")
    data.update(backup_at=checked.isoformat(), backup_stores=len(set(covered)))
    if day < now.astimezone(HK).date():
        issue("backup_pending", "warning", "automation", "尚未收到今天的備份還原驗證，請核對備份。",
              "No restore check recorded for today's backup. Review backups.")


def _daily(root, now, data, issue):
    """The daily news collector owns this schedule, independently of proposal generation."""
    with _read(root, "news_schedule") as db:
        settings = {k: json.loads(v) for k, v in db.execute(
            """SELECT name,value FROM settings WHERE name IN
               ('enabled','state','next_process_at','next_collection_at','last_error','collection_error')""")}
    enabled = settings.get("enabled")
    if type(enabled) is not bool:
        raise ValueError("Missing daily news setting")
    if not enabled:
        data.update(daily_enabled=False, daily_state="paused")
        return
    state = settings.get("state", "queued")
    if state not in ("queued", "collecting", "processing", "pending", "busy", "complete", "empty",
                     "failed", "unavailable"):
        raise ValueError("Unknown daily news state")
    if state in ("failed", "unavailable") or settings.get("last_error") or settings.get("collection_error"):
        state = "failed"
        issue("daily_failed", "warning", "news", "每日新聞收集或整理未完成，請查看重試進度。",
              "Daily news collection or processing was incomplete. Check retry progress.")
    elif state not in ("collecting", "processing"):
        due = min((_moment(settings[k]) for k in ("next_process_at", "next_collection_at")
                   if settings.get(k)), default=None)
        if due and (now - due).total_seconds() > 1200:
            state = "stalled"
            issue("daily_overdue", "warning", "news", "每日新聞整理已逾期超過 20 分鐘。",
                  "Daily news processing is more than 20 minutes overdue.")
    data.update(daily_enabled=True, daily_state=state)


def _proposals(root, now, data, issue):
    """Optional legacy news proposals. Never use these flags for the daily collector."""
    if not within(root, STORES["intents"]).is_file():
        return
    with _read(root, "intents") as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='auto_control'").fetchone():
            return
        row = db.execute("""SELECT json_type(value,'$.enabled'),json_extract(value,'$.state'),
            json_extract(value,'$.next_due_at'),json_extract(value,'$.heartbeat_at'),
            nullif(json_extract(value,'$.last_error'),'') IS NOT NULL
            FROM auto_control WHERE id=1""").fetchone()
    if not row:
        return
    if row[0] not in ("true", "false"):
        raise ValueError("Missing news schedule")
    enabled, state, due, beat, failed = row
    data["auto_enabled"] = enabled == "true"
    if state not in ("running", "queued", "completed", "partial", "failed", "manual", "idle"):
        raise ValueError("Unknown news state")
    data["auto_state"] = state
    if not data["auto_enabled"]:
        return
    if failed or state == "failed":
        issue("auto_failed", "error", "auto-run", "新聞擬單未完成，請核對上輪紀錄。",
              "News proposal generation failed. Review the last cycle.")
    elif state == "partial":
        issue("auto_partial", "warning", "auto-run", "上輪新聞擬單只完成部分工作，請查看行情及來源。",
              "The last news proposal cycle was incomplete. Review prices and sources.")
    # During a run the persisted due time is the start of this cycle, not the next one.
    if state == "running":
        if not beat or not -120 <= (now - _moment(beat)).total_seconds() <= 1200:
            issue("auto_stalled", "error", "auto-run", "新聞擬單未有近期進度，請核對本輪心跳。",
                  "News proposals have no recent progress. Check the cycle heartbeat.")
    else:
        due = _moment(due)
        data["next_at"] = due.isoformat()
        if (now - due).total_seconds() > 1200:
            issue("auto_overdue", "warning", "auto-run", "新聞擬單已逾期超過 20 分鐘，請檢查排程。",
                  "News proposals are more than 20 minutes overdue. Check the schedule.")


_MACRO_ALERTS = {
    "waiting_cloud": ("warning", "automation", "宏觀研究等待雲端連線，請核對研究授權。",
                      "Macro research is waiting for a cloud connection. Check research access."),
    "waiting_budget": ("warning", "settings", "宏觀研究等待可用預算，請核對額度。",
                       "Macro research is waiting for budget. Check spending limits."),
    "waiting_market": ("warning", "execution", "宏觀研究等待可驗證行情，請查看模擬帳戶。",
                       "Macro research is waiting for verified prices. Review the paper account."),
    "waiting_news": ("info", "news", "宏觀研究等待新的合資格事件，可查看新聞收集進度。",
                     "Macro research awaits eligible events. Review news collection."),
    "review_failed": ("error", "execution", "宏觀研究未完成，請查看模擬帳戶的覆核紀錄。",
                      "Macro research did not complete. Review the paper account's research history."),
}


def _macro(root, now, data, issue):
    # Only current, active forward accounts. The normal status API fabricates
    # a waiting_cloud default when a record does not exist.
    active = {}
    with _read(root, "paper") as db:
        for key, body, digest in db.execute("""SELECT d.id,d.body,d.digest FROM realtime_accounts AS r
                                             JOIN desks AS d ON d.id=r.desk_id"""):
            payload = zlib.decompress(body)
            if sha256(payload).hexdigest() != digest:
                raise ValueError("Invalid account receipt")
            record = json.loads(payload)
            if not isinstance(record, dict) or record.get("id") != key:
                raise ValueError("Invalid account")
            if (record.get("strategy_kind") == "macro" and record.get("mode") == "forward_paper"
                    and record.get("state") == "active" and not record.get("deleted_at")):
                active[key] = record.get("resume_at") or record.get("authorized_at")
    if not active:
        return
    reports = []
    with _read(root, "research") as db:
        for key, activation in active.items():
            row = db.execute("""SELECT json_extract(result,'$.state'),json_extract(result,'$.updated_at')
                                FROM macro_status WHERE account_id=?""", (key,)).fetchone()
            if not row or not row[1]:
                continue
            state, at = row[0], _moment(row[1])
            if not -120 <= (now - at).total_seconds() <= 600 or (activation and at < _moment(activation)):
                continue
            if state == "error":
                state = "review_failed"
            if state in _MACRO_ALERTS:
                issue("macro_" + state, *_MACRO_ALERTS[state])
            elif state not in ("queued", "researching", "planning", "watching", "plan_ready", "paused", "idle"):
                continue
            reports.append((at, state))
    if len(reports) != len(active):
        issue("macro_stale", "warning", "execution", "部分宏觀模擬帳戶缺少近期研究紀錄，請查看實時測試。",
              "An active macro account lacks a current research report. Check real-time testing.")
    if reports:
        at, state = max(reports)
        data.update(macro_at=at.isoformat(), macro_state=state)


def snapshot(now):
    """Return safe display fields only. Unknown data stays unknown, independently by source."""
    if now.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    now, root = now.astimezone(UTC), storage_root()
    data = dict(budget=dict(spent=None, reserved=None, available=None, limit=DAILY_LIMIT_USD, estimated=None),
                supervisor=None, supervisor_at=None, workers_ok=None, workers_total=len(_WORKERS),
                backup_at=None, backup_stores=None, auto_enabled=None, auto_state=None, next_at=None,
                daily_enabled=None, daily_state=None, macro_state=None, macro_at=None, alerts=[])

    def issue(code, level, target, zh, en):
        if not any(a["code"] == code for a in data["alerts"]):
            data["alerts"].append(dict(code=code, level=level, zh=zh, en=en, target=target))

    for reader, code, target, zh, en in (
        (_budget, "budget", "settings", "今日 API 帳本", "Today's API ledger"),
        (_supervisor, "supervisor", "automation", "獨立監察狀態", "Supervisor status"),
        (_workers, "workers", "automation", "自動化工作心跳", "Automation heartbeats"),
        (_backup, "backup", "automation", "本機備份驗證", "Local backup verification"),
        (_daily, "daily", "news", "每日新聞整理排程", "Daily news processing schedule"),
        (_proposals, "auto", "auto-run", "新聞擬單排程", "News proposal schedule"),
        (_macro, "macro", "execution", "宏觀模擬帳戶狀態", "Macro paper account status"),
    ):
        try:
            reader(root, now, data, issue)
        except _UNREADABLE:
            issue(code + "_unknown", "warning", target, f"未能確認{zh}，請核對本機紀錄。",
                  f"{en} unavailable. Check local records.")
    data["alerts"].sort(key=lambda a: _LEVELS[a["level"]])
    return data
