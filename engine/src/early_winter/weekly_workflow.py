"""Create and resume the weekly market publication without requiring a model connection."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import math
from uuid import uuid4

from .weekly_language import language_text
from .weekly_archive import ROOT, archive_path, closed_friday, connection, list_reports, load_report, save_report


def saved_news(week_end, *, news_db=None):
    """Read only contemporaneous versions from the news inbox. Later edits cannot enter earlier weeks."""
    path = Path(news_db or Path(os.environ.get("NEWS_DATA_DIR", ROOT / "modules/news/data")) / "news.sqlite3")
    if not path.is_file():
        return []
    week = date.fromisoformat(week_end)
    start = (week - timedelta(days=6)).isoformat()
    stop = (week + timedelta(days=1)).isoformat()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='articles'").fetchone():
            return []
        records = db.execute("""SELECT id, canonical_url, metadata_json, published_sort
             FROM articles WHERE julianday(published_sort)>=julianday(?) AND julianday(published_sort)<julianday(?)
             AND julianday(first_seen)<julianday(?) AND julianday(updated_at)<julianday(?)
             ORDER BY published_sort DESC, id LIMIT 500""", (start, stop, stop, stop))
        result, seen, per_source = [], set(), {}
        for identifier, url, metadata, published in records:
            item = json.loads(metadata)
            title = str(item.get("title") or "").strip()
            identity = " ".join(title.casefold().split())
            publisher = item.get("publisher") or item.get("institution") or item.get("source_id") or "新聞庫"
            if not identity or identity in seen or per_source.get(publisher, 0) >= 8:
                continue
            seen.add(identity)
            per_source[publisher] = per_source.get(publisher, 0) + 1
            recorded = dict(id="N" + hashlib.sha256(identifier.encode()).hexdigest()[:12],
                            title=title, url=url, published_at=published, publisher=publisher,
                            summary=str(item.get("summary") or item.get("content") or "")[:1800])
            result.append(recorded)
            if len(result) >= 40:
                break
        return result


def generate_week(week_end, *, db_path=None, news_db=None, allow_network=True, collector=None, sources=None, output_language="zh-Hant"):
    from .weekly_market_data import collect_week
    from .weekly_research import build_weekly_report

    language_text(output_language)
    week = date.fromisoformat(week_end)
    if week.weekday() != 4 or week > closed_friday():
        raise ValueError("請選已截稿的週五。截稿時間為香港時間週六早上八時。")
    packet = (collector or collect_week)(week_end, allow_network=allow_network)
    if packet.get("week_end") != week_end:
        raise ValueError("市場數據的週末日期與所選日期不符。")
    try:
        items = saved_news(week_end, news_db=news_db) if sources is None else sources
    except sqlite3.Error:
        items = []
        packet.setdefault("gaps", []).append("本機新聞庫暫時無法讀取。")
    if sources is None:
        from .weekly_public_releases import collect_releases
        official, diagnostics = collect_releases(week_end, allow_network=allow_network)
        items = [*official, *items]
        packet.setdefault("gaps", []).extend(diagnostics)
    if not packet.get("observations") and not items:
        raise ValueError("該週未取得可用的市場數據或同期新聞。可啟用公開行情，或選擇有歷史快取的一週。")
    previous_week = (week - timedelta(days=7)).isoformat()
    previous = list_reports(db_path=db_path, limit=1, as_of=previous_week)
    prior = load_report(previous[0]["id"], db_path=db_path) if previous and previous[0]["week_end"] == previous_week else None
    report = build_weekly_report(packet, prior, sources=items, output_language=output_language)
    report["packet"] = packet
    report["previous_report_id"] = prior["id"] if prior else None
    identifier = save_report(report, db_path=db_path)
    return load_report(identifier, db_path=db_path)


class WeeklyResearchError(RuntimeError):
    """A failed stage and the immutable edition available for manual recovery."""

    def __init__(self, stage, report, code):
        self.stage = stage
        self.report = report
        self.code = code
        super().__init__(code)


def generate_researched_week(week_end, *, api_key, focus="", max_usd=0.8, db_path=None,
                             allow_network=True, report=None, archived_only=False, writer=None, output_language="zh-Hant"):
    """Collect a baseline, investigate the week, and publish one cost-capped model edition.

    An explicit archived edition can be used verbatim for a follow-up or after a
    failed submission. The date and limits are checked before any network work.
    """
    from .weekly_editor import run_analyst
    from .weekly_investigation import enrich_weekly_report

    language_text(output_language)
    week = date.fromisoformat(week_end)
    if week.weekday() != 4 or week > closed_friday():
        raise ValueError("請選已截稿的週五。截稿時間為香港時間週六早上八時。")
    if not isinstance(max_usd, (float, int)) or not math.isfinite(max_usd) or not 0.05 <= max_usd <= 3:
        raise ValueError("每篇研究費用上限需介乎 0.05 至 3 美元。")
    if not isinstance(focus, str) or len(focus) > 320:
        raise ValueError("專題問題過長。")
    language_args = {"output_language": output_language} if output_language == "en" else {}
    if report is None:
        if archived_only:
            raise ValueError("請選擇已保存的週報版本。")
        report = generate_week(week_end, db_path=db_path, allow_network=allow_network, **language_args)
    elif report["week_end"] != week_end:
        raise ValueError("所選版本與研究週末不相符。")
    if not archived_only:
        try:
            report = enrich_weekly_report(report, db_path=db_path, allow_network=allow_network, focus=focus)
        except Exception as exc:
            raise WeeklyResearchError("research", report, type(exc).__name__) from exc
    if not api_key:
        raise WeeklyResearchError("credentials", report, "missing_openai_key")
    try:
        return (writer or run_analyst)(report, api_key=api_key, focus=focus, max_usd=max_usd, db_path=db_path, **language_args)
    except Exception as exc:
        raise WeeklyResearchError("writing", report, getattr(exc, "code", type(exc).__name__)) from exc


def schedule_enabled(*, db_path=None):
    if not archive_path(db_path).exists():
        return False
    with connection(db_path) as db:
        row = db.execute("SELECT enabled FROM weekly_schedule WHERE id=1").fetchone()
    return bool(row and row[0])


def _schedule_language(db):
    row = db.execute("SELECT language FROM weekly_publication_language WHERE id=1").fetchone()
    return row[0] if row else "zh-Hant"


def _save_schedule_language(db, output_language):
    if output_language is not None:
        language_text(output_language)
        db.execute("INSERT OR REPLACE INTO weekly_publication_language VALUES(1,?)", (output_language,))


def set_schedule(enabled, *, db_path=None, output_language=None):
    with connection(db_path) as db:
        _save_schedule_language(db, output_language)
        db.execute("INSERT INTO weekly_schedule VALUES(1,?) ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled",
                   (int(bool(enabled)),))


def generate_due(*, db_path=None, now=None, generator=None):
    """A durable lease prevents duplicate scheduled work across servers; stale leases expire."""
    if not schedule_enabled(db_path=db_path):
        return "disabled"
    now = now or datetime.now(timezone.utc)
    stamp, week = now.timestamp(), closed_friday(now).isoformat()
    token = uuid4().hex
    with connection(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        output_language = _schedule_language(db)
        if db.execute("SELECT 1 FROM weekly_reports WHERE week_end=? AND "
                      "COALESCE(json_extract(body,'$.output_language'),'zh-Hant')=?", (week, output_language)).fetchone():
            return "published"
        row = db.execute("SELECT retry_after,state FROM weekly_jobs WHERE week_end=?", (week,)).fetchone()
        if row and row["state"] != "published" and row["retry_after"] > stamp:
            return "waiting"
        db.execute("INSERT INTO weekly_jobs VALUES(?,?,?,?) ON CONFLICT(week_end) DO UPDATE SET "
                   "retry_after=excluded.retry_after,token=excluded.token,state=excluded.state",
                   (week, stamp + 1800, token, "collecting"))
    try:
        language_args = {"output_language": output_language} if output_language == "en" else {}
        (generator or generate_week)(week, db_path=db_path, **language_args)
        state = "published"
    except Exception:
        state = "retry"
    with connection(db_path) as db:
        db.execute("UPDATE weekly_jobs SET state=?,retry_after=? WHERE week_end=? AND token=?",
                   (state, stamp + 1800, week, token))
    return state


def ai_schedule_settings(*, db_path=None):
    if not archive_path(db_path).exists():
        return False, 0.8
    with connection(db_path) as db:
        row = db.execute("SELECT enabled,max_usd FROM weekly_ai_settings WHERE id=1").fetchone()
    return (bool(row[0]), row[1]) if row else (False, 0.8)


def set_ai_schedule(enabled, max_usd, *, db_path=None, output_language=None):
    if not math.isfinite(max_usd) or not 0.05 <= max_usd <= 3:
        raise ValueError("每週研究費用上限需介乎 0.05 至 3 美元。")
    with connection(db_path) as db:
        _save_schedule_language(db, output_language)
        db.execute("INSERT INTO weekly_ai_settings VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET "
                   "enabled=excluded.enabled,max_usd=excluded.max_usd", (int(bool(enabled)), max_usd))


def current_editorial_job(*, db_path=None, now=None):
    if not archive_path(db_path).is_file():
        return None
    week = closed_friday(now).isoformat()
    with connection(db_path) as db:
        row = db.execute("SELECT week_end,state,report_id,cost_estimate FROM weekly_ai_jobs WHERE week_end=?",
                         (week,)).fetchone()
        if not row:
            row = db.execute("SELECT week_end,state,NULL AS report_id,NULL AS cost_estimate FROM weekly_jobs "
                             "WHERE week_end=? AND state IN ('researching','research_retry')", (week,)).fetchone()
        return dict(row) if row else None


def scheduled_editorial(*, db_path=None, now=None, writer=None, key=None, allow_network=True):
    from .weekly_editor import run_analyst
    from .workbench.providers import provider_environment_key
    active, cap = ai_schedule_settings(db_path=db_path)
    if not active or not schedule_enabled(db_path=db_path):
        return "disabled"
    key = key or provider_environment_key("openai")
    now = now or datetime.now(timezone.utc)
    week, stamp, token = closed_friday(now).isoformat(), now.timestamp(), uuid4().hex
    with connection(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        output_language = _schedule_language(db)
        if db.execute("SELECT 1 FROM weekly_reports WHERE week_end=? AND "
                      "json_extract(body,'$.weekly_editorial.title') IS NOT NULL AND "
                      "COALESCE(json_extract(body,'$.output_language'),'zh-Hant')=?", (week, output_language)).fetchone():
            return "published"
        attempt = db.execute("SELECT state FROM weekly_ai_jobs WHERE week_end=?", (week,)).fetchone()
        if attempt:
            return attempt[0]
        row = db.execute("SELECT id FROM weekly_reports WHERE week_end=? AND "
                         "COALESCE(json_extract(body,'$.edition_type'), 'data')='data' "
                         "AND COALESCE(json_extract(body,'$.output_language'),'zh-Hant')=? "
                         "ORDER BY created_at DESC LIMIT 1", (week, output_language)).fetchone()
        if not row:
            return "waiting"
        if not key:
            return "needs_server_key"
        lease = db.execute("SELECT retry_after,state FROM weekly_jobs WHERE week_end=?", (week,)).fetchone()
        if lease and lease["state"] in {"researching", "research_retry"} and lease["retry_after"] > stamp:
            return "waiting"
        db.execute("INSERT OR REPLACE INTO weekly_jobs VALUES(?,?,?,?)",
                   (week, stamp + 1800, token, "researching"))
    report = load_report(row["id"], db_path=db_path)

    def reserved_writer(investigated, **kwargs):
        # A crashed lookup can be resumed after the lease expires. A request with
        # an uncertain provider outcome must never be submitted twice automatically.
        with connection(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT token FROM weekly_jobs WHERE week_end=?", (week,)).fetchone()
            settings = db.execute("SELECT max_usd FROM weekly_ai_settings WHERE id=1 AND enabled=1").fetchone()
            if not current or current[0] != token or not settings or settings[0] != cap or _schedule_language(db) != output_language:
                raise _ScheduleChanged()
            if not db.execute("SELECT enabled FROM weekly_schedule WHERE id=1 AND enabled=1").fetchone():
                raise _ScheduleChanged()
            if db.execute("SELECT 1 FROM weekly_reports WHERE week_end=? AND "
                          "json_extract(body,'$.weekly_editorial.title') IS NOT NULL AND "
                      "COALESCE(json_extract(body,'$.output_language'),'zh-Hant')=?", (week, output_language)).fetchone():
                raise _ScheduleChanged()
            if not db.execute("INSERT OR IGNORE INTO weekly_ai_jobs VALUES(?,?,?,NULL)",
                              (week, "reserved", investigated["id"])).rowcount:
                raise _ScheduleChanged()
        return (writer or run_analyst)(investigated, **kwargs)

    try:
        updated, ledger = generate_researched_week(
            week, api_key=key, max_usd=cap, db_path=db_path, allow_network=allow_network,
            report=report, writer=reserved_writer, output_language=output_language)
    except WeeklyResearchError as exc:
        if isinstance(exc.__cause__, _ScheduleChanged):
            with connection(db_path) as db:
                db.execute("UPDATE weekly_jobs SET state='research_retry',retry_after=0 WHERE week_end=? AND token=?",
                           (week, token))
            return "waiting"
        state = "research_retry" if exc.stage == "research" else "needs_review"
        saved, cost = exc.report["id"], None
    else:
        state, saved, cost = "published", updated["id"], ledger["estimated_upper_usd"]
    with connection(db_path) as db:
        current = db.execute("UPDATE weekly_jobs SET state=?, retry_after=? WHERE week_end=? AND token=?",
                             (state, stamp + 1800, week, token)).rowcount
        if current and state != "research_retry":
            db.execute("UPDATE weekly_ai_jobs SET state=?,report_id=?,cost_estimate=? WHERE week_end=?",
                       (state, saved, cost, week))
    return state


class _ScheduleChanged(Exception):
    """Another worker now owns the week, or the user changed the schedule."""


def watch_weekly(stop_event, *, db_path=None):
    while not stop_event.is_set():
        try:
            generate_due(db_path=db_path)
            scheduled_editorial(db_path=db_path)
        except (OSError, sqlite3.Error):
            pass  # A locked or temporarily unavailable disk is retried on the next tick.
        stop_event.wait(300)

