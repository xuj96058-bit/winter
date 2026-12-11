"""Immutable weekly research snapshots shared by the report, conversations and sector research."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3


ROOT = Path(__file__).resolve().parents[2]


def archive_path(db_path=None):
    return Path(db_path or os.environ.get("EARLY_WINTER_WEEKLY_DB") or ROOT / "memory_training/private/weekly_market.sqlite3")


@contextmanager
def connection(db_path=None):
    path = archive_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS weekly_reports (
                id TEXT PRIMARY KEY, week_end TEXT NOT NULL, title TEXT NOT NULL,
                created_at TEXT NOT NULL, body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS weekly_date ON weekly_reports(week_end,created_at);
            CREATE TABLE IF NOT EXISTS weekly_schedule (
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS weekly_publication_language (
                id INTEGER PRIMARY KEY CHECK(id=1), language TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS weekly_jobs (
                week_end TEXT PRIMARY KEY, retry_after REAL NOT NULL, token TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS weekly_ai_settings (
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, max_usd REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS weekly_ai_jobs (
                week_end TEXT PRIMARY KEY, state TEXT NOT NULL, report_id TEXT, cost_estimate REAL);
        """)
        with db:
            yield db


def closed_friday(now=None):
    """Friday's global weekly cutoff is Saturday at 00:00 UTC (08:00 Hong Kong)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    yesterday = now.date() - timedelta(days=1)
    return yesterday - timedelta(days=(yesterday.weekday() - 4) % 7)


def save_report(report, *, db_path=None):
    with connection(db_path) as db:
        return _save(report, db)


def _save(report, db):
    week = date.fromisoformat(report["week_end"])
    if week.weekday() != 4 or not report.get("markdown") or not report.get("evidence"):
        raise ValueError("週報需要週五日期、正文及可追溯證據。")
    body = {k: v for k, v in report.items() if k not in {"id", "created_at"}}
    # Retrieval timestamps are retained in the snapshot. An identical research result is idempotent.
    signature = {k: v for k, v in body.items() if k != "packet"}
    signature["evidence"] = [{k:v for k,v in item.items() if k not in {"acquisition","captured_at","retrieved_at"}}
                             for item in body["evidence"]]
    def clean(obj):
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    identifier = week.isoformat() + "-" + hashlib.sha256(clean(signature).encode()).hexdigest()[:20]
    db.execute("INSERT OR IGNORE INTO weekly_reports VALUES(?,?,?,?,?)",
               (identifier, week.isoformat(), body["title"], datetime.now(timezone.utc).isoformat(), clean(body)))
    return identifier


def append_study_edition(report, compose, *, db_path=None, output_language="zh-Hant"):
    """Merge independent studies on the same evidence snapshot under a single write lock."""
    base = report.get("base_report_id", report["id"])
    with connection(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT id,body FROM weekly_reports WHERE week_end=?
                         AND (id=? OR json_extract(body,'$.base_report_id')=?)
                         AND COALESCE(json_extract(body,'$.output_language'),'zh-Hant')=?
                         ORDER BY created_at DESC,rowid DESC LIMIT 1""",
                         (report["week_end"], base, base, output_language)).fetchone()
        if not row:
            row = db.execute("SELECT id,body FROM weekly_reports WHERE id=?", (report["id"],)).fetchone()
        if not row:
            raise ValueError("原有週報版本無法讀取。")
        latest = dict(json.loads(row["body"]), id=row["id"])
        return _save(compose(latest), db)


def load_report(report_id, *, db_path=None):
    if not report_id or not archive_path(db_path).is_file():
        return None
    with connection(db_path) as db:
        row = db.execute("SELECT body, created_at FROM weekly_reports WHERE id=?", (report_id,)).fetchone()
    return {**json.loads(row["body"]), "id": report_id, "created_at": row["created_at"]} if row else None


def list_reports(*, db_path=None, limit=25, as_of=None):
    if not archive_path(db_path).is_file():
        return []
    cutoff = date.fromisoformat(str(as_of)[:10]).isoformat() if as_of else "9999-12-31"
    with connection(db_path) as db:
        rows = db.execute("""SELECT id, week_end, title, created_at FROM weekly_reports
            WHERE week_end<=? ORDER BY week_end DESC, created_at DESC, id LIMIT ?""",
            (cutoff, max(1, min(int(limit), 500)))).fetchall()
    return [dict(row) for row in rows]


def format_weekly_context(report, *, max_chars=9000):
    """Keep observed facts identifiable when an archived report becomes a discussion attachment."""
    intro = (f"週報版本 {report.get('id','')}｜週末日期 {report['week_end']}｜{report['title']}\n"
             "以下為封存資料；以該週的價格觀測與消息為依據。分析假設需重新檢驗，不能當作新市場事實。\n")
    rows = [intro, str(report.get("summary", ""))]
    if note := report.get("weekly_editorial", {}).get("coverage_note"):
        rows.append(note)
    focus = set()
    for study in [report.get("weekly_editorial") or {}, *report.get("studies", [])]:
        for section in study.get("sections", []):
            focus.update(section["evidence_ids"])
            details = [section["heading"], section["analysis"], section.get("alternative"),
                       section.get("review_condition"), " ".join(section["evidence_ids"])]
            rows.append("｜".join(text for text in details if text))
            for chart in section.get("charts", []):
                focus.update(chart["evidence_ids"])
                values = "、".join(f"{p['label']} {p['value']}" for p in chart["points"])
                rows.append(f"{chart['title']}（{chart['unit']}）｜{values}｜{chart['caption']}｜{' '.join(chart['evidence_ids'])}")
    desk = report.get("publication_format") == "article-v1" or report.get("weekly_editorial", {}).get("editor") == "desk"
    themes = [] if desk else report.get("themes", [])
    for theme in themes:
        rows.append(f"{theme['title']}｜{theme.get('judgment','')}｜另一解釋：{theme.get('alternative','')}｜核對：{theme.get('next_check','')}｜{' '.join(theme.get('evidence_ids', []))}")
    for idea in report.get("opportunities", []):
        rows.append(f"機會線索 {idea.get('title','')}｜{idea.get('thesis','')}｜估值／定價：{idea.get('pricing','')}｜撤銷條件：{idea.get('invalidation','')}｜{' '.join(idea.get('evidence_ids', []))}")
    # Reserve space for actual values in short contexts, before additional narrative.
    facts = []
    evidence = report.get("evidence", [])
    focus.update(eid for item in themes + report.get("opportunities", []) for eid in item.get("evidence_ids", []))
    for item in sorted(evidence, key=lambda e: e.get("id") not in focus):
        if "change" in item:
            facts.append(f"[{item['id']}] {item.get('label','')} {item.get('start_date','')} {item.get('previous','')} → {item.get('end_date','')} {item.get('value','')} {item.get('unit','')}，變動 {item['change']} {item.get('change_unit','')} {item.get('source_url','')}")
        else:
            day = item.get("published_at") or item.get("end_date") or ""
            facts.append(f"[{item.get('id','')}] {day} {item.get('title','')} {str(item.get('summary',''))[:440]} {item.get('url','')}")
    if not facts:
        return (intro + report["markdown"])[:max_chars]
    narrative = "\n".join(rows)
    return (narrative[:max_chars//2] + "\n證據\n" + "\n".join(facts))[:max_chars]

