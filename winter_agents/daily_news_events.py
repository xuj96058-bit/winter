"""Incremental Qwen extraction from the public collector's immutable news versions."""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from early_winter_news.entities import normalize_ticker
from early_winter_news.news_store import _signature
from . import a1, daily_news_events_extract as extraction, vibe_news, vibe_news_versions as versions

DEFAULT_DB = a1.ENGINE / "modules/news/data/news.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_news_progress(
    id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL, steps INTEGER NOT NULL);
INSERT OR IGNORE INTO daily_news_progress VALUES(1,0,0);
CREATE TABLE IF NOT EXISTS daily_news_source_cursor(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), stamp TEXT, source_id TEXT, url TEXT);
INSERT OR IGNORE INTO daily_news_source_cursor VALUES(1,'','','');
CREATE TABLE IF NOT EXISTS daily_news_versions(
    version_id TEXT PRIMARY KEY, raw_row INTEGER NOT NULL UNIQUE, source_sha256 TEXT NOT NULL,
    source_id TEXT NOT NULL, url TEXT NOT NULL, publisher TEXT NOT NULL, title TEXT NOT NULL,
    source_kind TEXT NOT NULL, content_scope TEXT NOT NULL, article_id TEXT NOT NULL,
    published_at TEXT NOT NULL, available_at TEXT NOT NULL, period TEXT, major_hint INTEGER NOT NULL,
    next_chunk INTEGER NOT NULL DEFAULT 0, lease TEXT, retry_at TEXT, processed_at TEXT,
    event_id TEXT, event_type TEXT, excerpt TEXT NOT NULL, last_error TEXT);
CREATE INDEX IF NOT EXISTS daily_news_version_time ON daily_news_versions(available_at DESC);
CREATE INDEX IF NOT EXISTS daily_news_source_time ON daily_news_versions(source_id,url,available_at DESC);
CREATE INDEX IF NOT EXISTS daily_news_event_time ON daily_news_versions(event_id,available_at DESC);
CREATE TABLE IF NOT EXISTS daily_news_symbols(
    version_id TEXT NOT NULL, symbol TEXT NOT NULL, PRIMARY KEY(version_id,symbol));
CREATE INDEX IF NOT EXISTS daily_news_symbol_search ON daily_news_symbols(symbol,version_id);
CREATE TABLE IF NOT EXISTS daily_news_facts(
    version_id TEXT NOT NULL, chunk INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(version_id,chunk));
CREATE TABLE IF NOT EXISTS daily_news_item_retries(
    version_id TEXT PRIMARY KEY, failures INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS daily_news_semantics_cursor(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), processed_at TEXT NOT NULL, version_id TEXT NOT NULL);
INSERT OR IGNORE INTO daily_news_semantics_cursor VALUES(1,'','');
CREATE TABLE IF NOT EXISTS daily_news_corrections(
    version_id TEXT PRIMARY KEY, corrected_at TEXT NOT NULL,event_id TEXT NOT NULL,event_type TEXT NOT NULL,
    facts_json TEXT NOT NULL);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _stamp(value):
    return vibe_news._stamp(value, end=True).isoformat(timespec="microseconds")


def _open(path, *, write=False):
    path = Path(path or DEFAULT_DB)
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=8)
    db.row_factory = sqlite3.Row
    return db


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _capture_inbox(db):
    """Bridge older/generic inbox collectors that saved a vetted feed without a version receipt."""
    if not _table(db, "article_sources"):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(versions._SCHEMA)
        after = db.execute("SELECT stamp,source_id,url FROM daily_news_source_cursor WHERE singleton=1").fetchone()
        rows = db.execute("""SELECT last_seen,source_id,canonical_url,content_hash,metadata_json,raw_metadata_json
                          FROM article_sources WHERE (last_seen,source_id,canonical_url)>(?,?,?)
                          AND source_id IN(SELECT value FROM json_each(?))
                          ORDER BY last_seen,source_id,canonical_url LIMIT 256""",
                          (*after,json.dumps(list(versions.HOSTS))))
        for seen,sid,url,digest,metadata,original in rows:
            after = (seen,sid,url)
            try:
                public = versions._project(json.loads(original))
                if (public and public["source_id"] == sid and public["url"] == url
                        and _signature(json.loads(metadata)) == digest):
                    # last_seen proves availability of these particular retained bytes.
                    versions._put(db, public, seen)
            except (ValueError,TypeError,KeyError):
                continue
        db.execute("UPDATE daily_news_source_cursor SET stamp=?,source_id=?,url=? WHERE singleton=1", tuple(after))


def _sync(db):
    """Register a bounded page of publisher snapshots without reading the history into RAM."""
    if not _table(db, versions.TABLE):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute("SELECT cursor FROM daily_news_progress WHERE id=1").fetchone()[0]
        sql = f"""SELECT v.rowid AS raw_row,v.*,s.raw_metadata_json,s.article_id
                  FROM {versions.TABLE} v LEFT JOIN article_sources s
                    ON s.source_id=v.source_id AND s.canonical_url=v.url
                  WHERE v.rowid>? ORDER BY v.rowid LIMIT 256"""
        for row in db.execute(sql, (cursor,)):
            cursor = row["raw_row"]
            try:
                raw = versions._project(json.loads(row["public_json"]))
                if (not raw or raw["source_id"] != row["source_id"] or raw["url"] != row["url"]
                        or vibe_news._digest(raw) != row["version_sha256"]):
                    continue
                published = _stamp(raw["published_at"])
                observed = _stamp(row["observed_at"])
            except (TypeError, KeyError, ValueError):
                continue
            symbols = set(extraction.symbols_for(raw))
            scope = "source_text" if raw["content"] else "source_summary" if raw["summary"] else "title_only"
            if row["raw_metadata_json"]:
                try:
                    extra = json.loads(row["raw_metadata_json"])
                    if versions._project(extra) == raw:
                        scope = str(extra.get("content_scope") or scope)[:60]
                        tickers = extra.get("tickers") or []
                        if isinstance(tickers, list):
                            symbols.update(filter(None, (normalize_ticker(t) for t in tickers)))
                except (ValueError, TypeError, AttributeError):
                    pass
            vid = "DN-" + vibe_news._digest([raw["source_id"], raw["url"], observed, row["version_sha256"]])[:32]
            excerpt = (raw["summary"] or raw["content"] or raw["title"])[:500]
            period = extraction.period_for(raw)
            db.execute("""INSERT OR IGNORE INTO daily_news_versions
                       (version_id,raw_row,source_sha256,source_id,url,publisher,title,source_kind,content_scope,
                        article_id,published_at,available_at,period,major_hint,excerpt)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (vid, cursor, row["version_sha256"], raw["source_id"], raw["url"], raw["source_name"],
                        raw["title"], raw["source_kind"], scope, row["article_id"] or "", published,
                        max(published, observed), period, bool(extraction._MAJOR.search(raw["title"])), excerpt))
            db.executemany("INSERT OR IGNORE INTO daily_news_symbols VALUES(?,?)", ((vid, s) for s in symbols))
        db.execute("UPDATE daily_news_progress SET cursor=? WHERE id=1", (cursor,))


def _numbers(db):
    result = dict(completed_versions=0, pending_versions=0, last_processed_at=None, latest_available_at=None,
                  latest_observed_at=None)
    if not _table(db, "daily_news_versions"):
        if _table(db, versions.TABLE):
            result["pending_versions"] = db.execute(f"SELECT COUNT(*) FROM {versions.TABLE}").fetchone()[0]
        return result
    counts = db.execute("""SELECT COUNT(processed_at),COUNT(*)-COUNT(processed_at),MAX(processed_at),
                           MAX(CASE WHEN processed_at IS NOT NULL THEN available_at END),MAX(available_at)
                           FROM daily_news_versions""").fetchone()
    result.update(zip(result, counts))
    if _table(db, versions.TABLE):
        unindexed = db.execute(f"""SELECT COUNT(*) FROM {versions.TABLE}
                                   WHERE rowid>(SELECT cursor FROM daily_news_progress WHERE id=1)""").fetchone()[0]
        result["pending_versions"] += unindexed
    return result


def status(db_path=None):
    if not Path(db_path or DEFAULT_DB).is_file():
        return dict(completed_versions=0, pending_versions=0, last_processed_at=None, latest_available_at=None,
                    latest_observed_at=None)
    with closing(_open(db_path)) as db:
        return _numbers(db)


def _claim(db, tracked_symbols, source_ids=()):
    now = _now()
    until = _stamp(datetime.now(timezone.utc) + timedelta(minutes=8))
    tracked = tuple(sorted({normalize_ticker(s) for s in tracked_symbols if normalize_ticker(s)}))
    with db:
        db.execute("BEGIN IMMEDIATE")
        steps = db.execute("SELECT steps FROM daily_news_progress WHERE id=1").fetchone()[0]
        # Reserve one out of every four chunks for discovery, even during a busy earnings week.
        rank = """EXISTS(SELECT 1 FROM daily_news_symbols s JOIN json_each(?) t ON s.symbol=t.value
                         WHERE s.version_id=v.version_id)"""
        filter_sources = "AND v.source_id IN (SELECT value FROM json_each(?))" if source_ids else ""
        sql = f"""SELECT v.*, {rank} AS tracked FROM daily_news_versions v
                  LEFT JOIN daily_news_item_retries r USING(version_id) WHERE processed_at IS NULL
                  AND available_at<=? AND (retry_at IS NULL OR retry_at<=?) {filter_sources}
                  ORDER BY (r.failures IS NOT NULL) {'DESC' if steps % 8 == 7 else 'ASC'},
                           tracked {'ASC' if steps % 4 == 3 else 'DESC'}, major_hint DESC,
                           (next_chunk>0) DESC, published_at DESC, available_at DESC, version_id LIMIT 1"""
        args = [json.dumps(tracked), now, now]
        if source_ids:
            args.append(json.dumps(sorted(source_ids)))
        item = db.execute(sql, args).fetchone()
        if item is None:
            return None
        result = dict(item)
        result["lease"] = uuid4().hex
        db.execute("UPDATE daily_news_versions SET lease=?,retry_at=? WHERE version_id=?",
                   (result["lease"], until, result["version_id"]))
        return result


def _release(db, row, reason, delay):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM daily_news_versions WHERE version_id=? AND lease=?",
                          (row["version_id"],row["lease"])).fetchone():
            return
        if delay is None:
            db.execute("""INSERT INTO daily_news_item_retries VALUES(?,1)
                       ON CONFLICT(version_id) DO UPDATE SET failures=failures+1""", (row["version_id"],))
            failures = db.execute("SELECT failures FROM daily_news_item_retries WHERE version_id=?",
                                  (row["version_id"],)).fetchone()[0]
            delay = min(21600, 600 * 2 ** min(failures - 1, 6))
            db.execute("UPDATE daily_news_progress SET steps=steps+1 WHERE id=1")
        db.execute("""UPDATE daily_news_versions SET lease=NULL,retry_at=?,last_error=?
                   WHERE version_id=? AND lease=?""",
                   (_stamp(datetime.now(timezone.utc) + timedelta(seconds=delay)), reason,
                    row["version_id"], row["lease"]))


def _event_id(db, row, raw, event_type):
    if event_type in {"filing_notice","analyst_target"}:
        return extraction.event_identity(raw, [], event_type, None, row["article_id"])
    prior = db.execute("""SELECT event_id FROM daily_news_versions WHERE event_id IS NOT NULL
                         AND ((source_id=? AND url=?) OR (article_id<>'' AND article_id=?))
                         ORDER BY available_at DESC LIMIT 1""",
                       (row["source_id"], row["url"], row["article_id"])).fetchone()
    if prior:
        return prior[0]
    symbols = [r[0] for r in db.execute("SELECT symbol FROM daily_news_symbols WHERE version_id=?", (row["version_id"],))]
    if len(symbols) == 1:
        # Match a syndicated headline across publishers, even if tracking tags or the introduction differ.
        peers = db.execute("""SELECT v.title,v.excerpt,v.period,COALESCE(c.event_id,v.event_id)
                            FROM daily_news_versions v JOIN daily_news_symbols s USING(version_id)
                            LEFT JOIN daily_news_corrections c USING(version_id) WHERE s.symbol=? AND v.processed_at IS NOT NULL
                            AND (SELECT COUNT(*) FROM daily_news_symbols x WHERE x.version_id=v.version_id)=1
                            AND ABS(julianday(v.published_at)-julianday(?))<=2 AND COALESCE(c.event_type,v.event_type)=?""",
                           (symbols[0], row["published_at"], event_type))
        headline = re.sub(r"\W+", " ", row["title"].casefold()).strip()
        anchors = extraction.guidance_anchors(row["title"] + " " + row["excerpt"]) if event_type in {"guidance","profit_warning"} else None
        candidates = set()
        for title, excerpt, period, event_id in peers:
            if headline == re.sub(r"\W+", " ", title.casefold()).strip():
                return event_id
            if anchors and not (period and row["period"] and period != row["period"]):
                other = extraction.guidance_anchors(title + " " + excerpt)
                if other and other[0] == anchors[0] and len(other[1] & anchors[1]) >= 2:
                    candidates.add(event_id)
        if len(candidates) == 1:
            return candidates.pop()
    return extraction.event_identity(raw, symbols, event_type, row["period"], row["article_id"])


def _save_chunk(db, row, raw, answer, final):
    with db:
        db.execute("BEGIN IMMEDIATE")
        vid = row["version_id"]
        if not db.execute("SELECT 1 FROM daily_news_versions WHERE version_id=? AND lease=?",
                          (vid,row["lease"])).fetchone():
            return False
        event_type = answer["event_type"] if answer["event_type"] in {"filing_notice","analyst_target"} else (
            row["event_type"] or answer["event_type"])
        db.execute("INSERT INTO daily_news_facts VALUES(?,?,?)",
                   (vid,row["next_chunk"],json.dumps(answer["facts"], ensure_ascii=False)))
        event_id = _event_id(db, row, raw, event_type) if final else None
        db.execute("""UPDATE daily_news_versions SET next_chunk=next_chunk+1,event_type=?,event_id=?,processed_at=?,
                    lease=NULL,retry_at=NULL,last_error=NULL WHERE version_id=?""",
                   (event_type,event_id,_now() if final else None,vid))
        db.execute("UPDATE daily_news_progress SET steps=steps+1 WHERE id=1")
        db.execute("DELETE FROM daily_news_item_retries WHERE version_id=?", (vid,))
        return True


def _facts(db, vid):
    return [fact for (payload,) in db.execute("SELECT payload FROM daily_news_facts WHERE version_id=? ORDER BY chunk",
                                             (vid,)) for fact in json.loads(payload)]


def _apply_analyst_title(facts):
    # The headline describes the publisher's valuation opinion. Keep the exact original words.
    return [dict(fact,label="analyst_target") if fact["field"]=="title" else fact for fact in facts]


def _correct_existing(db):
    """Append corrections without changing any past as-of view or the underlying captured source."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute("SELECT processed_at,version_id FROM daily_news_semantics_cursor WHERE singleton=1").fetchone()
        rows = db.execute("""SELECT * FROM daily_news_versions WHERE (processed_at,version_id)>(?,?)
                          ORDER BY processed_at,version_id LIMIT 64""",tuple(cursor))
        for row in rows:
            cursor = (row["processed_at"],row["version_id"])
            if row["event_type"] in {"filing_notice","analyst_target"}:
                continue
            is_media_target = extraction.analyst_price_target(row)
            if not is_media_target and (row["source_kind"] != "official" or not row["source_id"].startswith("sec_")):
                continue
            source = db.execute(f"SELECT public_json FROM {versions.TABLE} WHERE rowid=?", (row["raw_row"],)).fetchone()
            try:
                raw = versions._project(json.loads(source[0])) if source else None
            except (KeyError,TypeError,ValueError):
                continue
            if not raw or vibe_news._digest(raw) != row["source_sha256"]:
                continue
            answer = extraction.notice_metadata(raw)
            if not answer and is_media_target:
                answer = dict(event_type="analyst_target",facts=_apply_analyst_title(_facts(db,row["version_id"])))
            if answer:
                event_id = _event_id(db,row,raw,answer["event_type"])
                db.execute("INSERT OR IGNORE INTO daily_news_corrections VALUES(?,?,?,?,?)",
                           (row["version_id"],_now(),event_id,answer["event_type"],json.dumps(answer["facts"],ensure_ascii=False)))
        db.execute("UPDATE daily_news_semantics_cursor SET processed_at=?,version_id=? WHERE singleton=1", tuple(cursor))


def process_batch(*, db_path=None, tracked_symbols=(), max_chunks=2, source_ids=()):
    """Do at most max_chunks local calls, checkpoint each one, and yield the GPU between calls."""
    if type(max_chunks) is not int or not 1 <= max_chunks <= 128:
        raise ValueError("max_chunks must be in 1..128")
    if not Path(db_path or DEFAULT_DB).is_file():
        return dict(status="empty", reason="no_news_store", processed_chunks=0, finished_in_batch=0, inference_calls=0,
                    metadata_versions=0,failed_items=0, **status(db_path))
    processed = finished = metadata = calls = failed = 0
    phase, reason = "", ""
    with closing(_open(db_path, write=True)) as db:
        db.executescript(_SCHEMA)
        _capture_inbox(db)
        _sync(db)
        _correct_existing(db)
        for _ in range(max_chunks):
            row = _claim(db, tracked_symbols, source_ids)
            if not row:
                break
            try:
                source = db.execute(f"SELECT public_json FROM {versions.TABLE} WHERE rowid=?", (row["raw_row"],)).fetchone()
                raw = versions._project(json.loads(source[0])) if source else None
                if not raw or vibe_news._digest(raw) != row["source_sha256"]:
                    raise ValueError("source_version_unavailable")
                window = list(islice(extraction.chunks(raw), row["next_chunk"], row["next_chunk"] + 2))
                if not window:
                    raise ValueError("source_chunk_unavailable")
                answer = extraction.notice_metadata(raw)
                if answer:
                    metadata += 1
                else:
                    calls += 1
                    answer = extraction.extract_chunk(raw["title"], window[0])
                    if answer["status"] == "completed" and extraction.analyst_price_target(raw):
                        answer = dict(answer,event_type="analyst_target",facts=_apply_analyst_title(answer["facts"]))
                if answer["status"] != "completed":
                    reason = answer.get("reason", "local_model_unavailable")
                    phase = "busy" if reason == "busy" else "unavailable" if answer["status"] == "unavailable" else "failed"
                    if phase in {"busy","unavailable"}:
                        _release(db, row, reason, 5 if phase == "busy" else 90)
                        break
                    _release(db, row, reason, None)
                    failed += 1
                    continue
                final = len(window) == 1
                if _save_chunk(db, row, raw, answer, final):
                    processed += 1
                    finished += int(final)
            except (ValueError, OSError, KeyError, TypeError):
                _release(db, row, "local_processing_failed", None)
                phase, reason = "failed", "local_processing_failed"
                failed += 1
        counts = _numbers(db)
        if not phase or (phase=="failed" and processed):
            phase = "pending" if counts["pending_versions"] else "complete" if counts["completed_versions"] else "empty"
        return dict(status=phase, reason=reason or phase, processed_chunks=processed, finished_in_batch=finished,
                    metadata_versions=metadata,inference_calls=calls,failed_items=failed,**counts)


def iter_event_versions(as_of, *, db_path=None, since=None, symbols=(), latest_only=True,
                        event_id=None, distinct_events=False, limit=None, offset=0, source_ids=(), connection=None):
    """Read completed source versions as known at as_of. No inference and no database writes."""
    if connection is None and not Path(db_path or DEFAULT_DB).is_file():
        return
    cutoff = _stamp(as_of)
    query = """SELECT v.*,effective_event_id,corrected_type,corrected_facts,corrected_at FROM daily_news_versions v
               LEFT JOIN corrections c USING(version_id) WHERE v.available_at<=? AND v.processed_at<=?"""
    args = [cutoff,cutoff]
    if latest_only:
        query += """ AND NOT EXISTS(SELECT 1 FROM daily_news_versions n WHERE n.source_id=v.source_id AND n.url=v.url
                     AND n.available_at<=? AND (n.available_at>v.available_at OR
                     (n.available_at=v.available_at AND n.raw_row>v.raw_row)))"""
        args.append(cutoff)
    if since:
        query += " AND v.available_at>=?"
        args.append(_stamp(since))
    if event_id:
        query += " AND COALESCE(effective_event_id,v.event_id)=?"
        args.append(event_id)
    if source_ids:
        query += " AND v.source_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted(source_ids)))
    if symbols:
        query += """ AND EXISTS(SELECT 1 FROM daily_news_symbols s JOIN json_each(?) t ON t.value=s.symbol
                    WHERE s.version_id=v.version_id)"""
        args.append(json.dumps([normalize_ticker(s) for s in symbols]))
    if distinct_events:
        query = """SELECT * FROM (SELECT matches.*,ROW_NUMBER() OVER(
                   PARTITION BY COALESCE(effective_event_id,event_id) ORDER BY available_at DESC,raw_row DESC) AS sort_order
                   FROM (""" + query + """) matches) WHERE sort_order=1"""
    query += " ORDER BY available_at DESC,raw_row DESC LIMIT ? OFFSET ?"
    args.extend([-1 if limit is None else max(0,int(limit)), max(0,int(offset))])
    with (closing(_open(db_path)) if connection is None else nullcontext(connection)) as db:
        if not _table(db, "daily_news_versions"):
            return
        if _table(db,"daily_news_corrections"):
            corrections = """SELECT version_id,event_id AS effective_event_id,event_type AS corrected_type,
                             facts_json AS corrected_facts,corrected_at FROM daily_news_corrections WHERE corrected_at<=?"""
            args.insert(0,cutoff)
        else:
            corrections = """SELECT NULL AS version_id,NULL AS effective_event_id,NULL AS corrected_type,
                             NULL AS corrected_facts,NULL AS corrected_at WHERE 0"""
        query = "WITH corrections AS (" + corrections + ") " + query
        for row in db.execute(query, args):
            public = {k: row[k] for k in ("version_id","source_sha256","event_id","source_id","url","publisher",
                      "title","source_kind","content_scope","published_at","available_at","processed_at","period",
                      "event_type","excerpt")}
            vid = row["version_id"]
            public["symbols"] = [s[0] for s in db.execute("SELECT symbol FROM daily_news_symbols WHERE version_id=? ORDER BY symbol", (vid,))]
            if row["corrected_type"]:
                public.update(event_type=row["corrected_type"],event_id=row["effective_event_id"],corrected_at=row["corrected_at"])
                public["facts"] = json.loads(row["corrected_facts"])
            else:
                public["facts"] = _facts(db,vid)
            if public["event_type"] in {"guidance","profit_warning"} and (
                    row["source_kind"]=="company" or row["source_id"]=="hkex_announcements" or
                    (row["source_kind"]=="official" and row["source_id"].startswith("sec_") and row["source_id"]!="sec_press")):
                from .daily_news_guidance import guidance_change
                for fact in public["facts"]:
                    change = guidance_change(fact["quote"])
                    if change:
                        fact["guidance_change"] = change
            yield public


def read_source_version(version_id, as_of, *, db_path=None, field="content", offset=0, length=2000, connection=None):
    """Read a bounded slice of the actual saved public source, including an older corrected release."""
    if field not in {"title","summary","content","published_at"} or not isinstance(version_id,str):
        raise ValueError("Invalid source field or version")
    if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= 10000:
        raise ValueError("Invalid source range")
    if connection is None and not Path(db_path or DEFAULT_DB).is_file():
        return None
    cutoff = _stamp(as_of)
    with (closing(_open(db_path)) if connection is None else nullcontext(connection)) as db:
        if not _table(db, "daily_news_versions"):
            return None
        row = db.execute(f"""SELECT s.public_json,v.source_sha256 FROM daily_news_versions v
                         JOIN {versions.TABLE} s ON s.rowid=v.raw_row WHERE v.version_id=?
                         AND v.available_at<=? AND v.processed_at<=?""", (version_id,cutoff,cutoff)).fetchone()
        if not row:
            return None
        try:
            public = versions._project(json.loads(row["public_json"]))
        except (KeyError,TypeError,ValueError):
            return None
        if not public or vibe_news._digest(public) != row["source_sha256"]:
            return None
        raw = public[field]
        return dict(version_id=version_id,source_sha256=row["source_sha256"],url=public["url"],
                    supporting_url=public.get("supporting_url"), supporting_sha256=public.get("supporting_sha256"),
                    field=field,offset=offset,total_chars=len(raw),text=raw[offset:offset+length])

