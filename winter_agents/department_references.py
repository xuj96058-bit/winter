"""Read-only cross-department retrieval over Winter's dated, local materials."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from heapq import nlargest
import json
import logging
import re
import sqlite3

from early_winter.department_access import blocked_dependencies, blocked_sources
from early_winter.document_library import search_pages
from early_winter.workbench.knowledge_excerpt import select_excerpt
from early_winter.workbench.knowledge_retrieval import normalize, query_terms, rank_documents
from early_winter_news.research_store import _safe_url

from .department_sources import _public_url, _published_by
from .equity import _cutoff


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _record(value):
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


def _accessible(record):
    return (not record.get("private") and not record.get("is_private")
            and record.get("visibility", "public") in ("public", "shared_public", "shared", "departments")
            and record.get("access", "public") in ("public", "open", "shared", "departments"))


def contains_blocked(record, blocked):
    if isinstance(record, list):
        return any(contains_blocked(item, blocked) for item in record)
    if isinstance(record, dict):
        return not _accessible(record) or any(contains_blocked(item, blocked) for item in record.values())
    return isinstance(record, str) and (record in blocked or
           (record.startswith(("knowledge:", "pdf:", "official_pdf:", "document:"))
            and any(part in blocked for part in record.split(":"))))


def _ref(origin, key, version, title, locator, date, body, *, url="", **more):
    public_url = _public_url(url)
    return dict(id=f"{origin}:{key}:{version}", origin=origin, version=version, title=title,
                locator=locator, date=date, url=_safe_url(public_url) if public_url else "",
                excerpt=body, **more)


def _news_body(item):
    if item.get("content_scope") in {"filing_notice", "title_only"}:
        return item["title"], "標題"
    if item.get("content_scope") == "summary" or not item.get("content"):
        return item.get("summary") or item["title"], "來源摘要"
    return item["content"], "新聞原文"


def _knowledge(db, question, deadline, conversation_id):
    excluded = blocked_sources(db, conversation_id)
    source_by_hash = {}
    if _table(db, "knowledge_sources"):
        source_by_hash = {digest: source_id for source_id, digest in db.execute(
            "SELECT id,content_hash FROM knowledge_sources WHERE status='ready'")}
    for hit in search_pages(question, store_path=db, as_of=deadline, indexed_by=deadline, limit=12,
                            conversation_id=conversation_id):
        doc_id, page = hit["doc_id"], hit["page"]
        official = bool(hit["source_url"] and hit["published_at"])
        yield _ref("official_pdf" if official else "document", f"{doc_id}:p{page}", doc_id,
                   hit["filename"], f"p. {page}", hit["published_at"] or hit["indexed_at"], hit["excerpt"],
                   url=hit["source_url"] if official else "", doc_id=doc_id, page=page,
                   source_id=source_by_hash.get(doc_id, ""), offset=hit["text"].find(hit["excerpt"]))
    if not _table(db, "knowledge_sections"):
        return
    # Use the immutable imported text. An edited interpretation can be newer than the task cutoff.
    query = """SELECT s.id,s.content_hash,s.title,s.created_at,k.note_id,k.locator,o.text
        FROM knowledge_sources s JOIN knowledge_sections k ON k.source_id=s.id
        JOIN knowledge_original_sections o ON o.note_id=k.note_id JOIN notes n ON n.id=k.note_id
        WHERE s.status='ready' AND n.deleted_at IS NULL AND julianday(s.created_at)<=julianday(?)"""
    for key, digest, title, stamp, note_id, locator, body in db.execute(query, (deadline.isoformat(),)):
        if key in excluded or not body:
            continue
        page = re.search(r"第\s*(\d+)\s*頁", locator)
        extra = {"page": int(page.group(1))} if page else {}
        yield _ref("knowledge", f"{key}:{note_id}", digest, title, locator, stamp, body,
                   source_id=key, note_id=note_id, **extra)


def _news(db, deadline):
    if not _table(db, "article_sources"):
        return
    query = """SELECT article_id,content_hash,metadata_json FROM article_sources
        WHERE julianday(last_seen)<=julianday(?)"""
    for key, version, raw in db.execute(query, (deadline.isoformat(),)):
        item = _record(raw)
        stamp = item.get("published_at")
        if not _accessible(item) or not _published_by(stamp, deadline) or not item.get("title"):
            continue
        body, locator = _news_body(item)
        yield _ref("article_store", key, version, item["title"], locator, stamp, body, url=item.get("url"),
                   publication_precision=item.get("publication_precision"))


def _archive(db, deadline):
    if not _table(db, "research_sources"):
        return
    sql = """SELECT id,content_hash,published_at,body_json FROM research_sources
        WHERE julianday(available_at)<=julianday(?) AND julianday(published_at)<=julianday(?)"""
    for key, version, stamp, raw in db.execute(sql, (deadline.isoformat(), deadline.isoformat())):
        item = _record(raw)
        if not _accessible(item) or not item.get("text") or not item.get("title"):
            continue
        if not _published_by(item.get("captured_at"), deadline):
            continue
        if item.get("ingested_at") and not _published_by(item["ingested_at"], deadline):
            continue
        yield _ref("research_archive", key, version, item["title"], "封存研究來源", stamp, item["text"], url=item.get("url"))


def _reports(db, deadline, blocked):
    if not _table(db, "research_revisions"):
        return
    sql = """SELECT s.id,s.metadata_json,s.sources_json,r.id,r.version,r.title,r.created_at,r.body
        FROM research_reports s JOIN research_revisions r ON r.report_id=s.id
        WHERE julianday(s.created_at)<=julianday(?) AND r.version=(SELECT max(v.version)
          FROM research_revisions v WHERE v.report_id=s.id AND julianday(v.created_at)<=julianday(?))"""
    for key, metadata, sources, version, number, title, stamp, body in db.execute(sql, (deadline.isoformat(), deadline.isoformat())):
        if body and not contains_blocked(_record(metadata),blocked) and not contains_blocked(json.loads(sources),blocked):
            yield _ref("saved_report", key, version, title, f"研報 v{number}", stamp, body, report_id=key)


def _read(path, reader, *args):
    if path is None or not path.is_file():
        return
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            yield from reader(db, *args)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Department source library unavailable: %s", reader.__name__, exc_info=True)


def _screened(rows, terms):
    for ref in rows:
        normalized = normalize(ref["excerpt"])
        weight = sum(min(6, len(term)) for term in terms if term in normalized)
        if weight:
            yield weight, ref


def references(sources, question, cutoff, *, conversation_id=None):
    question = (question or "").strip()[:1200]
    terms = query_terms(question)
    if not terms:
        return []
    deadline = _cutoff(cutoff)
    corpora = (_read(sources.knowledge_db, _knowledge, question, deadline, conversation_id),
               _read(sources.articles_path, _news, deadline), _read(sources.research_path, _archive, deadline),
               _read(sources.reports_path, _reports, deadline, blocked_dependencies(sources.knowledge_db,conversation_id)))
    # First screen the corpus without embedding it or caching private text. Only bounded
    # candidate passages participate in the more expensive bilingual ranking.
    candidates = {}
    for corpus in corpora:
        for _, row in nlargest(36, _screened(corpus, terms), key=lambda pair: pair[0]):
            original = row["excerpt"]
            excerpt = select_excerpt(original, terms, 700)[0]
            row.update(excerpt=excerpt, offset=row.get("offset", 0) + original.index(excerpt),
                       length=len(excerpt), excerpt_sha256=sha256(excerpt.encode()).hexdigest())
            candidates[row["id"]] = row
    if not candidates:
        return []
    matches, _ = rank_documents(question, {key: (row["title"], row["excerpt"], "") for key, row in candidates.items()})
    counts, output, seen = Counter(), [], set()
    for key in sorted(candidates, key=lambda k: (-matches[k]["score"], k)):
        if matches[key]["score"] <= 0:
            break
        row = candidates[key]
        source = row.get("source_id") or row.get("doc_id") or row.get("report_id") or row["url"] or key
        identity = (source, row.get("page") or row["locator"])
        if counts[source] >= 2 or identity in seen:
            continue
        counts[source] += 1
        seen.add(identity)
        output.append(row)
        if len(output) == 6:
            break
    return output


def _current_text(db, ref, key, conversation_id, knowledge_db):
    origin, version = ref["origin"], ref["version"]
    if origin in {"knowledge", "document", "official_pdf"}:
        denied = blocked_sources(db, conversation_id)
        if ref.get("source_id") in denied or version in denied.values():
            return None
        if origin == "knowledge":
            row = db.execute("""SELECT o.text FROM knowledge_original_sections o
                JOIN knowledge_sections k ON k.note_id=o.note_id JOIN notes n ON n.id=k.note_id
                JOIN knowledge_sources s ON k.source_id=s.id WHERE s.status='ready' AND n.deleted_at IS NULL
                AND s.id=? AND s.content_hash=? AND k.note_id=?""",
                             (ref.get("source_id"), version, ref.get("note_id"))).fetchone()
        else:
            row = db.execute("SELECT text FROM winter_pdf_pages WHERE doc_id=? AND page=?",
                             (version, ref.get("page"))).fetchone()
        return row[0] if row else None
    if origin == "saved_report":
        row = db.execute("""SELECT s.metadata_json,s.sources_json,r.body FROM research_reports s JOIN research_revisions r
            ON r.report_id=s.id WHERE s.id=? AND r.id=?""", (key, version)).fetchone()
        blocked = blocked_dependencies(knowledge_db,conversation_id)
        return row[2] if row and not contains_blocked([_record(row[0]),json.loads(row[1])],blocked) else None
    if origin == "article_store":
        row = db.execute("SELECT metadata_json FROM article_sources WHERE article_id=? AND content_hash=?",
                         (key, version)).fetchone()
        item = _record(row[0]) if row else {}
        return _news_body(item)[0] if item.get("title") and _accessible(item) else None
    row = db.execute("SELECT body_json FROM research_sources WHERE id=? AND content_hash=?", (key, version)).fetchone()
    item = _record(row[0]) if row else {}
    return item.get("text") if _accessible(item) else None


def read_reference(sources, ref, *, conversation_id=None):
    """Rehydrate a versioned passage only while the original is available to this topic."""
    origin, version, identifier = ref.get("origin"), ref.get("version"), ref.get("id")
    paths = dict(knowledge=sources.knowledge_db, document=sources.knowledge_db, official_pdf=sources.knowledge_db,
                 saved_report=sources.reports_path, article_store=sources.articles_path, research_archive=sources.research_path)
    path = paths.get(origin)
    if not path or not path.is_file() or not isinstance(version, str) or not isinstance(identifier, str):
        return None
    if not identifier.startswith(origin + ":") or not identifier.endswith(":" + version):
        return None
    key = identifier[len(origin)+1:-(len(version)+1)]
    start, length = ref.get("offset"), ref.get("length")
    if type(start) is not int or type(length) is not int or start < 0 or not 0 < length <= 700:
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            body = _current_text(db, ref, key, conversation_id, sources.knowledge_db)
    except (sqlite3.Error, OSError):
        return None
    if not body:
        return None
    excerpt = body[start:start+length]
    if sha256(excerpt.encode()).hexdigest() != ref.get("excerpt_sha256"):
        return None
    return {**ref, "excerpt": excerpt}
