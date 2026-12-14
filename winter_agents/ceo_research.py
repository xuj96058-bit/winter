"""Read-only department activity. Times in the API are UTC, the reporting day is Hong Kong.

Department counters use the main route of assistant jobs. A combined research/backtest
job belongs to strategy, its final deliverable. Active and queued are current stocks.
Done and failed use today's completion time. An active job with an expired lease is
reported separately. Article processing, versions and reviews have different units.

The results feed counts completed work with usable output, once per job, plus saved
daily briefs with evidence, weekly reports and closed macro decisions. The macro
archive records the run's start time only. A saved brief can be rules-based.
No prompts, report bodies, account balances, keys or error details leave this module.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib

from runtime import storage_root


_HK = timezone(timedelta(hours=8))
_UTC = timezone.utc
_DEPARTMENTS = ("news", "research", "strategy", "risk", "execution")
_ROUTES = {
    "news": ("news", "新聞研究", "News research"),
    "a1": ("research", "投資研報", "Investment research"),
    "strategy_draft": ("strategy", "策略草稿", "Strategy draft"),
    "a3": ("strategy", "策略回測", "Strategy backtest"),
    "a1_a3": ("strategy", "研究與回測", "Research and backtest"),
    "risk": ("risk", "風控分析", "Risk analysis"),
    "execution": ("execution", "執行分析", "Execution analysis"),
}
_ERRORS = (OSError, sqlite3.Error, TypeError, ValueError, KeyError, OverflowError, zlib.error)


def _time(value):
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError("timezone_required")
    return dt.astimezone(_UTC)


def _iso(dt):
    return dt.isoformat(timespec="microseconds") if dt else None


def _read(path, reader):
    if not path.is_file():
        raise FileNotFoundError()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return reader(db)


def _event(kind, key, department, at, zh, en, **fields):
    return dict(kind=kind, id=key, department=department, at=_iso(at), title=zh, title_en=en,
                job_id=None, conversation_id=None, **fields)


def _jobs(db, start, now):
    groups = {d: dict(active=0, queued=0, done=0, failed=0, stalled=0, latest_at=None)
              for d in _DEPARTMENTS}
    results, tasks = [], []
    # Keep large result JSON out of the history scan. Only inspect today's
    # completed jobs and only project short, displayable stage metadata.
    rows = db.execute("""
        SELECT id, conversation_id, route, status, created_at, started_at, finished_at, lease_until
        FROM jobs WHERE route IN ('news','a1','a3','a1_a3','strategy_draft','risk','execution')
    """)
    for row in rows:
        route, state = row["route"], row["status"]
        dept, zh, en = _ROUTES[route]
        group = groups[dept]
        finished = state in ("completed", "failed")
        stamp = row["finished_at"] if finished else (row["started_at"] or row["created_at"])
        if not stamp:
            raise ValueError("missing_job_time")
        at = _time(stamp)
        if at > now:
            continue
        group["latest_at"] = max(group["latest_at"] or "", _iso(at))
        if finished and at < start:
            continue
        if state == "running" and row["lease_until"] is not None and row["lease_until"] <= now.timestamp():
            state = "stalled"
        key = {"running": "active", "queued": "queued", "completed": "done",
               "failed": "failed", "stalled": "stalled"}.get(state)
        if key is None:
            continue
        group[key] += 1
        suffix = " · " + row["id"][-8:]
        item = _event("job", row["id"], dept, at, zh + suffix, en + suffix, route=route, status=state)
        item.update(job_id=row["id"], conversation_id=row["conversation_id"])
        if state != "completed":
            tasks.append(item)
            continue
        stage = "$." + ("a3" if route == "a1_a3" else route)
        artifact = db.execute("""
            SELECT json_type(result, ?1), json_extract(result, ?1 || '.status'),
                   substr(json_extract(result, ?1 || '.title'),1,120),
                   substr(json_extract(result, ?1 || '.type'),1,60)
            FROM jobs WHERE id=?2 AND json_valid(result)
        """, (stage, row["id"])).fetchone()
        if not artifact or artifact[0] != "object":
            continue
        _, status, title, artifact_type = artifact
        if title and title.strip():
            item.update(title=title.strip(), title_en=title.strip())
        if status not in (None, "completed", "ready", "approved", "passed", "ok"):
            if status in ("incomplete", "clarify", "insufficient_evidence", "partial_evidence"):
                tasks.append(dict(item, status=status))
            continue
        if artifact_type or title:
            results.append(item)
    return groups, results, tasks


def _saved(db, start, now, kind):
    # Results are counted by the saved record's own date, never a simulated as-of.
    if kind == "daily":
        query = """SELECT id,created stamp,day, json_extract(summary,'$.model_status') model_status
                   FROM briefs WHERE CAST(json_extract(summary,'$.evidence_count') AS INTEGER)>0
                   AND coalesce(json_extract(summary,'$.model_status'),'') != 'failed'"""
    elif kind == "weekly":
        query = "SELECT id,created_at stamp,substr(title,1,120) title FROM weekly_reports"
    else:
        query = """SELECT id,created_at stamp,account_id,json_extract(report,'$.reason') reason
                   FROM macro_runs WHERE done=1 AND json_extract(report,'$.reason')
                   IN ('research_hold','strategy_hold','paper_plan_registered')"""
    out = []
    for row in db.execute(query):
        at = _time(row["stamp"])
        if not start <= at <= now:
            continue
        if kind == "daily":
            day = row["day"]
            item = _event(kind, row["id"], "news", at, f"每日研究簡報 · {day}",
                          f"Daily research brief · {day}", model_status=row["model_status"])
        elif kind == "weekly":
            item = _event(kind, row["id"], "research", at, row["title"] or "每週研報",
                          row["title"] or "Weekly report")
        else:
            plan = row["reason"] == "paper_plan_registered"
            item = _event(kind, row["id"], "research", at,
                          "宏觀研究 · 已登記模擬計畫" if plan else "宏觀研究 · 維持觀望",
                          "Macro review · paper plan registered" if plan else "Macro review · hold",
                          account_id=row["account_id"], time_basis="run_started")
        out.append(item)
    return out


def _news(db, start, now):
    # Daily version processing is a distinct queue from the legacy article analyzer.
    processed = pending = 0
    last = None
    for available, finished in db.execute("SELECT available_at,processed_at FROM daily_news_versions"):
        if _time(available) > now:
            continue
        if not finished:
            pending += 1
            continue
        stamp = _time(finished)
        if stamp <= now:
            last = max(last or stamp, stamp)
            processed += stamp >= start
    return processed, pending, _iso(last)


def _strategies(db, removed, now):
    has_reviews = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='strategy_paper_reviews'").fetchone()
    reviewed = {r[0] for r in db.execute("SELECT DISTINCT version_id FROM strategy_paper_reviews")} if has_reviews else set()
    versions = available = pending = 0
    for key, state, created in db.execute("SELECT id,state,created_at FROM versions"):
        if _time(created) > now:
            continue
        versions += 1
        if key in removed:
            continue
        available += 1
        if state == "selected" and key not in reviewed:
            pending += 1
    return versions, available, pending


def _vibe(db):
    count = 0
    for key, blob, digest in db.execute("SELECT id,body,digest FROM desks"):
        raw = zlib.decompress(blob)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("desk_checksum")
        record = json.loads(raw)
        if record["id"] != key:
            raise ValueError("desk_identity")
        if (not record.get("deleted_at") and record.get("strategy_kind", "vibe_factor") == "vibe_factor"
                and record["state"] == "proposed" and record.get("risk_supervision", True) is True):
            count += 1
    return count


def snapshot(now, *, root=None):
    """Read independent stores without initializing them. A missing counter stays None."""
    now = _time(now)
    start = now.astimezone(_HK).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(_UTC)
    base = Path(root) if root is not None else storage_root()
    commander = base / "data/commander"
    private = base / "engine/memory_training/private"
    issues = []

    def source(name, path, read):
        try:
            return _read(path, read)
        except FileNotFoundError:
            issues.append(name + "_missing")
        except _ERRORS:
            issues.append(name + "_unavailable")
        return None

    jobs = source("jobs", commander / "winter_a5.sqlite3", lambda db: _jobs(db, start, now))
    if jobs is not None:
        departments, results, tasks = jobs
    else:
        departments = {d: dict(active=None, queued=None, done=None, failed=None, stalled=None, latest_at=None)
                       for d in _DEPARTMENTS}
        results, tasks = [], []
    known_results = jobs is not None
    for kind, filename in (("daily", "vibe_daily.sqlite3"), ("weekly", "weekly_market.sqlite3"),
                           ("macro", "macro_research.sqlite3")):
        saved = source(kind, private / filename, lambda db: _saved(db, start, now, kind))
        if saved is not None:
            results.extend(saved)
            known_results = True

    news = source("daily_news", base / "engine/modules/news/data/news.sqlite3",
                  lambda db: _news(db, start, now))
    processed, pending, last = news if news is not None else (None, None, None)
    library = private / "department_strategy_library.sqlite3"
    # Winter creates this exclusion list lazily. Absent means nothing has been removed.
    removed = source("library", library, lambda db: {r[0] for r in db.execute(
        "SELECT id FROM removed WHERE kind='strategy'")}) if library.is_file() else set()
    strategy = source("strategy", commander / "departments.sqlite3",
                      lambda db: _strategies(db, removed, now)) if removed is not None else None
    versions, available, strategy_pending = strategy if strategy is not None else (None, None, None)
    vibe_pending = source("vibe_reviews", private / "vibe_paper_desk.sqlite3", _vibe)
    reviews = None if None in (vibe_pending, strategy_pending) else vibe_pending + strategy_pending
    results.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    tasks.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    return dict(departments=departments, today_count=len(results) if known_results else None,
                results=results[:12], tasks=tasks[:12], task_count=len(tasks) if jobs is not None else None,
                news_processed=processed, news_pending=pending, news_latest_at=last,
                strategy_versions=versions, strategy_available=available, pending_reviews=reviews, pending_vibe=vibe_pending,
                pending_strategy=strategy_pending, issues=issues)
