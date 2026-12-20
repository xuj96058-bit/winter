"""Read attributed, locally saved workbench articles and research-source links."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from early_winter_news.news_store import canonicalize_url


def _public_url(value):
    if not isinstance(value, str) or not value:
        return ""
    try:
        return canonicalize_url(value)
    except ValueError:
        return ""


def _published_by(stamp, deadline):
    from .equity import _cutoff
    try:
        return _cutoff(stamp) <= deadline
    except (AttributeError, TypeError, ValueError):
        return False


class WorkbenchSources:
    def __init__(self, articles_path, research_path, knowledge_db=None, *, reports_path=None):
        self.articles_path = Path(articles_path)
        self.research_path = Path(research_path)
        self.knowledge_db = Path(knowledge_db) if knowledge_db is not None else None
        self.reports_path = Path(reports_path) if reports_path is not None else self.articles_path.with_name("research_reports.db")

    def market_data(self, table, cutoff, *, historical=False, **filters):
        """Shared local prices and filings, with optional strict snapshot receipt time."""
        from .market_hub.client import query
        from .equity import _cutoff
        deadline = _cutoff(cutoff)
        from .market_hub.unified import EXTRA
        if table in EXTRA and table != "source_catalog":
            from datetime import UTC, datetime
            deadline = min(deadline.astimezone(UTC), datetime.now(UTC))
        if historical or (table in EXTRA and table != "source_catalog"):
            filters["known_at"] = deadline.isoformat()
        filters["cutoff"] = min(filters.get("cutoff") or deadline.date().isoformat(), deadline.date().isoformat())
        return query(table, **filters)

    def department_references(self, question, cutoff, *, historical=False, conversation_id=None):
        """Return relevant passages already available to this research task at its cutoff."""
        from .department_references import references
        corpus = references(self, question, cutoff, conversation_id=conversation_id)
        if conversation_id and self.knowledge_db:
            from early_winter.task_documents import search
            attachments = search(self.knowledge_db, conversation_id, question, cutoff=cutoff, limit=4)
            return [*attachments, *corpus][:6]
        return corpus

    def read_department_reference(self, row, *, conversation_id=None):
        if row.get("origin") == "task_document":
            from early_winter.task_documents import resolve
            if self.knowledge_db and conversation_id:
                return resolve(self.knowledge_db, conversation_id, row)
            return None
        from .department_references import read_reference
        return read_reference(self, row, conversation_id=conversation_id)

    def visible_department_reference(self, row, *, conversation_id=None):
        return self.read_department_reference(row, conversation_id=conversation_id) is not None

    def search(self, query, cutoff, *, historical=False, include_excerpts=False):
        from .equity import _cutoff
        from .department_references import _accessible
        deadline = _cutoff(cutoff)
        timestamp = deadline.isoformat()
        rows = []
        if self.articles_path.is_file():
            with closing(sqlite3.connect(self.articles_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                for key, content_hash, metadata in db.execute("""
                    SELECT s.article_id,s.content_hash,s.metadata_json FROM article_sources s
                    JOIN articles a ON a.id=s.article_id JOIN article_search x ON x.article_id=a.id
                    WHERE instr(x.search_text,?)>0 AND julianday(a.published_sort)<=julianday(?)
                    AND (NOT ? OR julianday(s.last_seen)<=julianday(?))
                    ORDER BY a.published_sort DESC LIMIT 80""", (query.casefold(), timestamp, historical, timestamp)):
                    article = json.loads(metadata)
                    stamp = article.get("published_at")
                    url = _public_url(article.get("url"))
                    if not _accessible(article) or not _published_by(stamp, deadline) or not url:
                        continue
                    rows.append({"id": "article:" + content_hash, "event_id": "article:" + key,
                                 "title": article["title"], "url": url, "date": stamp, "symbol": "",
                                 "publisher": article.get("source_name") or urlsplit(url).hostname,
                                 "kind": "primary" if article.get("source_kind") == "official" else "report",
                                 "origin": "article_store"})
                    if include_excerpts and article.get("content_scope") not in {"filing_notice", "title_only"}:
                        rows[-1]["excerpt"] = article.get("content") or article.get("summary") or ""
                        rows[-1]["excerpt_kind"] = "source_summary" if not article.get("content") or article.get("content_scope") == "summary" else "document_text"
        if self.research_path.is_file():
            with closing(sqlite3.connect(self.research_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                for key, content_hash, body in db.execute("""SELECT id,content_hash,body_json FROM research_sources
                    WHERE julianday(available_at)<=julianday(?) AND julianday(published_at)<=julianday(?)
                    ORDER BY published_at DESC""", (timestamp, timestamp)):
                    record = json.loads(body)
                    # Point-in-time pricing snapshots have no publication date and are not articles.
                    published = record.get("original_publication_date")
                    url = _public_url(record.get("url"))
                    if not _accessible(record) or not url or not all(_published_by(stamp, deadline) for stamp in (published, record.get("captured_at"))):
                        continue
                    search_text = " ".join([key, record["title"], *record.get("entities", []),
                                            record.get("origin_id", ""), urlsplit(url).hostname]).casefold()
                    if query and not all(word in search_text for word in query.casefold().split()):
                        continue
                    rows.append({"id": "source:" + content_hash, "event_id": "source:" + key, "title": record["title"],
                                 "url": url, "date": published, "symbol": "", "publisher": urlsplit(url).hostname,
                                 "kind": "archive", "origin": "research_archive"})
        # A URL on a user-uploaded PDF does not authenticate its bytes. For persisted comparison
        # excerpts, use the public article store or retrieve the issuer's original independently.
        if not include_excerpts and query.strip() and self.knowledge_db is not None and self.knowledge_db.is_file():
            from early_winter.document_library import search_pages
            try:
                hits = search_pages(query, limit=8, store_path=self.knowledge_db, official_only=True,
                                    as_of=deadline, indexed_by=deadline if historical else None)
            except (OSError, sqlite3.Error):
                hits = []
            # One relevant page per verified publication keeps one report from crowding out other sources.
            seen = set()
            for hit in hits:
                url = _public_url(hit["source_url"])
                if not url or url in seen:
                    continue
                seen.add(url)
                number, doc_id = hit["page"], hit["doc_id"]
                rows.append({"id": f"pdf:{doc_id}:p{number}", "event_id": f"pdf:{doc_id}",
                             "title": f"{hit['filename']} · p. {number}", "url": f"{url}#page={number}",
                             "date": hit["published_at"], "symbol": "", "publisher": urlsplit(url).hostname,
                             "kind": "primary", "origin": "official_pdf", "doc_id": doc_id, "page": number})
        return rows
