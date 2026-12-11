"""Shared, local, page-addressable PDF evidence for Winter's departments."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from .workbench.knowledge_excerpt import select_excerpt
from .workbench.knowledge_retrieval import CONCEPTS, concepts, query_terms, rank_documents, tokens


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS winter_pdf_documents (
        doc_id TEXT PRIMARY KEY, filename TEXT NOT NULL, original BLOB NOT NULL,
        source_url TEXT NOT NULL, published_at TEXT NOT NULL, indexed_at TEXT NOT NULL,
        page_count INTEGER NOT NULL, parser_revision TEXT NOT NULL,
        retryable INTEGER NOT NULL, official_indexed_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS winter_pdf_pages (
        doc_id TEXT NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL,
        kind TEXT NOT NULL, parser TEXT NOT NULL, warnings TEXT NOT NULL,
        PRIMARY KEY (doc_id, page))""",
    """CREATE TABLE IF NOT EXISTS winter_pdf_terms (
        term TEXT NOT NULL, doc_id TEXT NOT NULL, page INTEGER NOT NULL,
        PRIMARY KEY (doc_id, page, term)) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS winter_pdf_term_lookup ON winter_pdf_terms(term)""",
)


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("A dated source requires a timezone.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def _database(store_path, *, write=False):
    if isinstance(store_path, sqlite3.Connection):
        # Leave connection settings, transaction ownership and row factory to the caller.
        if write and not store_path.in_transaction:
            store_path.execute("BEGIN")
        yield store_path
        return
    default = Path(__file__).resolve().parents[2] / "memory_training" / "private" / "knowledge.db"
    path = Path(store_path or os.environ.get("EARLY_WINTER_KNOWLEDGE_DB") or default)
    if not write and not path.exists():
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        if write:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
        with db:
            yield db
    finally:
        db.close()


def _exists(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='winter_pdf_documents'"
    ).fetchone() is not None


def _document_columns(db):
    return {row[1] for row in db.execute("PRAGMA table_info(winter_pdf_documents)")}


def _upgrade(db):
    columns = _document_columns(db)
    for name, default in (("parser_revision", "TEXT NOT NULL DEFAULT ''"),
                          ("retryable", "INTEGER NOT NULL DEFAULT 1"),
                          ("official_indexed_at", "TEXT NOT NULL DEFAULT ''")):
        if name not in columns:
            db.execute(f"ALTER TABLE winter_pdf_documents ADD COLUMN {name} {default}")


def _rows(cursor):
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _source(doc_id, filename, source_url, published_at, db):
    if not source_url:
        return
    # Preserve the earliest authenticated publication of these exact bytes.
    # An upload of the same file can never replace its official provenance.
    db.execute("""UPDATE winter_pdf_documents SET filename=?, source_url=?, published_at=?,official_indexed_at=?
                  WHERE doc_id=? AND (source_url='' OR (? <> '' AND (published_at='' OR ? < published_at)))""",
               (filename, source_url, published_at, _utc(datetime.now(timezone.utc)), doc_id, published_at, published_at))
    db.execute("""UPDATE winter_pdf_documents SET official_indexed_at=? WHERE doc_id=?
                  AND source_url=? AND official_indexed_at=''""",
               (_utc(datetime.now(timezone.utc)), doc_id, source_url))


def index_pdf(body: bytes, filename: str, *, source_url="", published_at="", store_path=None, pages=None):
    """Commit an immutable PDF version and its searchable pages atomically.

    Only verified disclosure callers supply source_url. Uploads are unverified.
    An outer transaction may supply pre-parsed pages and a sqlite connection.
    """
    if not isinstance(body, bytes) or not body.startswith(b"%PDF-") or len(body) > 20 * 1024**2:
        raise ValueError("請提供 20 MiB 以內的 PDF 文件。")
    if source_url and (urlsplit(source_url).scheme not in {"http", "https"} or not urlsplit(source_url).hostname):
        raise ValueError("Invalid disclosure URL.")
    from .document_parser import parser_revision
    revision = parser_revision()
    stamp = _utc(published_at) if published_at else ""
    filename = str(filename).replace("\\", "/").rsplit("/", 1)[-1].strip()[:300] or "document.pdf"
    doc_id = hashlib.sha256(body).hexdigest()
    with _database(store_path, write=True) as db:
        if _exists(db):
            _upgrade(db)
            if db.execute("""SELECT 1 FROM winter_pdf_documents
                WHERE doc_id=? AND parser_revision=? AND retryable=0""", (doc_id, revision)).fetchone():
                _source(doc_id, filename, source_url, stamp, db)
                return doc_id
    if pages is None:
        from .document_parser import parse_pdf
        pages = parse_pdf(body)
    if not pages or [p["page"] for p in pages] != list(range(1, len(pages) + 1)):
        raise ValueError("PDF 解析未能保留連續的原始頁碼。")
    with _database(store_path, write=True) as db:
        # A savepoint works inside the knowledge store's transaction and also
        # rolls back this document completely if an outer caller handles the error.
        db.execute("SAVEPOINT winter_pdf_index")
        try:
            for statement in _SCHEMA:
                db.execute(statement)
            retryable = int(any(page.get("retryable") for page in pages))
            indexed_at = _utc(datetime.now(timezone.utc))
            inserted = db.execute("""INSERT OR IGNORE INTO winter_pdf_documents
                VALUES (?,?,?,?,?,?,?,?,?,?)""", (doc_id, filename, body, source_url, stamp,
                indexed_at, len(pages), revision, retryable, indexed_at if source_url else "")).rowcount
            refresh = not inserted and db.execute("""SELECT 1 FROM winter_pdf_documents
                WHERE doc_id=? AND (parser_revision<>? OR retryable=1)""", (doc_id, revision)).fetchone()
            if refresh:
                db.execute("DELETE FROM winter_pdf_terms WHERE doc_id=?", (doc_id,))
                db.execute("DELETE FROM winter_pdf_pages WHERE doc_id=?", (doc_id,))
                db.execute("UPDATE winter_pdf_documents SET page_count=?,parser_revision=?,retryable=? WHERE doc_id=?",
                           (len(pages), revision, retryable, doc_id))
            if inserted or refresh:
                for item in pages:
                    page, text = item["page"], item["text"]
                    warnings = item.get("warnings") or []
                    warnings = [warnings] if isinstance(warnings, str) else warnings
                    db.execute("INSERT INTO winter_pdf_pages VALUES (?,?,?,?,?,?)", (doc_id, page,
                        text, item["kind"], item.get("parser") or "", json.dumps(warnings, ensure_ascii=False)))
                    db.executemany("INSERT INTO winter_pdf_terms VALUES (?,?,?)",
                                   ((term, doc_id, page) for term in tokens(text)))
            if not inserted:
                _source(doc_id, filename, source_url, stamp, db)
        except BaseException:
            db.execute("ROLLBACK TO winter_pdf_index")
            raise
        finally:
            db.execute("RELEASE winter_pdf_index")
    return doc_id


def document_info(doc_id, *, store_path=None):
    with _database(store_path) as db:
        if not _exists(db):
            return None
        docs = _rows(db.execute("""SELECT doc_id,filename,source_url,published_at,indexed_at,page_count,parser_revision,retryable
            FROM winter_pdf_documents WHERE doc_id=?""", (doc_id,)))
        if not docs:
            return None
        kinds, parsers, warnings = Counter(), set(), []
        for page, kind, parser, messages in db.execute(
                "SELECT page,kind,parser,warnings FROM winter_pdf_pages WHERE doc_id=? ORDER BY page", (doc_id,)):
            kinds[kind] += 1
            if parser:
                parsers.add(parser)
            warnings.extend(f"p.{page}: {message}" for message in json.loads(messages))
        return {**docs[0], "kinds": dict(kinds), "parser": sorted(parsers), "warnings": warnings}


def delete_document(doc_id, *, store_path=None):
    """Release a library upload. Verified public copies have independent ownership."""
    with _database(store_path, write=True) as db:
        if not _exists(db):
            return
        row = db.execute("SELECT source_url FROM winter_pdf_documents WHERE doc_id=?", (doc_id,)).fetchone()
        if row and not row[0]:
            for table in ("winter_pdf_terms", "winter_pdf_pages", "winter_pdf_documents"):
                db.execute(f"DELETE FROM {table} WHERE doc_id=?", (doc_id,))


def read_page_pdf(doc_id, page, *, store_path=None):
    """Return one original PDF page, preserving its graphics, layout and units."""
    from pypdf import PdfReader, PdfWriter
    with _database(store_path) as db:
        row = db.execute("SELECT original,page_count FROM winter_pdf_documents WHERE doc_id=?",
                         (doc_id,)).fetchone() if _exists(db) else None
    if row is None or type(page) is not int or not 1 <= page <= row[1]:
        raise ValueError("找不到該文件的原頁。")
    reader = PdfReader(BytesIO(row[0]))
    writer = PdfWriter()
    writer.add_page(reader.pages[page - 1])
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def search_pages(query: str, *, doc_id=None, limit=4, store_path=None, as_of=None,
                 official_only=False, indexed_by=None, department=True, conversation_id=None):
    """Search only eligible pages; never synthesize a value missing from a source."""
    query = str(query or "").strip()[:1200]
    limit = min(max(int(limit), 0), 100)
    if not limit or (not query and not doc_id):
        return []
    filters, args = [], []
    if doc_id is not None:
        filters.append("d.doc_id=?")
        args.append(doc_id)
    if official_only:
        filters.append("d.source_url<>'' AND d.published_at<>''")
    if as_of is not None:
        filters.append("""((d.source_url<>'' AND d.published_at<>'' AND d.published_at<=?)
                           OR (d.source_url='' AND d.indexed_at<=?))""")
        cutoff = _utc(as_of)
        args.extend([cutoff, cutoff])
    with _database(store_path) as db:
        if not _exists(db):
            return []
        if department:
            from .department_access import has_access_table
            if has_access_table(db):
                filters.append("""NOT EXISTS (SELECT 1 FROM winter_department_source_access a
                    JOIN knowledge_sources s ON s.id=a.source_id WHERE s.content_hash=d.doc_id
                    AND s.status='ready' AND NOT (a.scope='conversation' AND a.conversation_id=?))""")
                args.append(conversation_id or "")
        if indexed_by is not None:
            # Old snapshots prove the date of the bytes but not when their
            # public attribution was confirmed. Keep that date unknown.
            official_seen = "NULLIF(d.official_indexed_at,'')" if "official_indexed_at" in _document_columns(db) else "NULL"
            filters.append(f"CASE WHEN d.source_url<>'' THEN {official_seen} ELSE d.indexed_at END<=?")
            args.append(_utc(indexed_by))
        where = " AND " + " AND ".join(filters) if filters else ""
        fields = """SELECT d.doc_id,d.filename,d.source_url,d.published_at,d.indexed_at,
                    p.page,p.kind,p.text,p.parser,p.warnings FROM winter_pdf_pages p
                    JOIN winter_pdf_documents d ON d.doc_id=p.doc_id"""
        if query:
            terms = set(query_terms(query))
            for key in concepts(query):
                for alias in CONCEPTS[key]:
                    terms.update(tokens(alias))
            if not terms:
                return []
            markers = ",".join("?" for _ in terms)
            rows = _rows(db.execute(fields + f""" JOIN winter_pdf_terms t ON t.doc_id=p.doc_id AND t.page=p.page
                WHERE t.term IN ({markers})""" + where + """ GROUP BY p.doc_id,p.page
                ORDER BY COUNT(*) DESC,d.doc_id,p.page LIMIT ?""", (*sorted(terms), *args, max(80, limit * 3))))
        else:
            rows = _rows(db.execute(fields + " WHERE 1=1" + where + " ORDER BY p.page LIMIT ?", (*args, limit)))
    if not rows:
        return []
    if query:
        matches, profile = rank_documents(query, {i: (r["filename"], r["text"], "") for i, r in enumerate(rows)})
        # Preserve evidence ordering across equally relevant results.
        ranked = [(float(matches.get(i, {}).get("score", 0)), row) for i, row in enumerate(rows)]
        ranked = sorted((pair for pair in ranked if pair[0] > 0), key=lambda pair: -pair[0])
        excerpt_terms = profile["excerpt_terms"]
    else:
        ranked, excerpt_terms = [(0., row) for row in rows], []
    return [{**row, "score": score, "warnings": json.loads(row["warnings"]),
             "excerpt": select_excerpt(row["text"], excerpt_terms, 1150)[0]}
            for score, row in ranked[:limit]]
