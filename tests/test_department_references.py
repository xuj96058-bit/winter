from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from early_winter import department_access as access
from early_winter.document_library import index_pdf, search_pages
from memory_training.knowledge_store import KnowledgeStore
from winter_agents.department_sources import WorkbenchSources


class DepartmentReferencesTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.knowledge = folder / "knowledge.db"
        self.library = KnowledgeStore(self.knowledge)
        self.sources = WorkbenchSources(folder / "news.db", folder / "archive.db", self.knowledge)

    def _find(self, term, **kwargs):
        cutoff = kwargs.pop("cutoff", datetime.now(timezone.utc).isoformat())
        return self.sources.department_references(term, cutoff, **kwargs)

    def test_previous_upload_and_revocable_pinned_excerpt(self):
        saved = self.library.import_source("My thesis.md", "Strategy for Quasarwidget: use closing prices.".encode(),
                                           share_pdf=False)
        self.assertFalse(self._find("unrelatedticker"))
        self.assertFalse(self._find("Quasarwidget", cutoff="2000-01-01T00:00:00Z"))
        before = sha256(self.knowledge.read_bytes()).digest()
        hit, = self._find("Review the Quasarwidget strategy")
        self.assertEqual((hit["source_id"], hit["origin"], hit["url"]), (saved["id"], "knowledge", ""))
        self.assertIn("Quasarwidget", hit["excerpt"])
        receipt = {k: v for k, v in hit.items() if k != "excerpt"}
        self.assertEqual(self.sources.read_department_reference(receipt)["excerpt"], hit["excerpt"])
        self.assertEqual(before, sha256(self.knowledge.read_bytes()).digest())
        self.assertEqual(access.get_access(self.knowledge, saved["id"])["scope"], "departments")

        access.set_access(self.knowledge, saved["id"], "private")
        self.assertFalse(self._find("Quasarwidget"))
        self.assertIsNone(self.sources.read_department_reference(receipt))
        access.set_access(self.knowledge, saved["id"], "conversation", conversation_id="my-topic")
        self.assertFalse(self._find("Quasarwidget", conversation_id="other"))
        self.assertEqual(self._find("Quasarwidget", conversation_id="my-topic")[0]["id"], hit["id"])
        self.assertFalse(self.sources.visible_department_reference(hit))
        self.assertTrue(self.sources.visible_department_reference(hit, conversation_id="my-topic"))
        self.assertEqual(access.allowed_source_ids(self.knowledge, [saved["id"]]), set())

        access.set_access(self.knowledge, saved["id"], "departments")
        self.library.delete_source(saved["id"])
        self.assertFalse(self.sources.visible_department_reference(hit))
        self.assertFalse(self._find("Quasarwidget"))

    def test_pdf_access_applies_across_ocr_and_section_ingestion_paths(self):
        from io import BytesIO
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=300)
        output = BytesIO()
        writer.write(output)
        body = output.getvalue()
        doc_id = index_pdf(body, "memo.pdf", store_path=self.knowledge,
                           pages=[dict(page=1, kind="text", text="Pay attention to Quasarwidget!", parser="fixture")])
        # Same source identity whether or not a PDF was originally shared by the uploader.
        with closing(sqlite3.connect(self.knowledge)) as db, db:
            db.execute("""INSERT INTO knowledge_sources VALUES ('memo','Memo','memo.pdf','book',
                'application/pdf',?,?, 'ready','[]','2000-01-01T00:00:00Z',NULL)""", (body,doc_id))
        hit, = self._find("Quasarwidget")
        self.assertEqual((hit["origin"], hit["source_id"], hit["page"], hit["url"]), ("document", "memo", 1, ""))
        self.assertTrue(self.sources.visible_department_reference(hit))
        access.set_access(self.knowledge, "memo", "conversation", conversation_id="topic")
        self.assertFalse(self._find("Quasarwidget"))
        self.assertFalse(search_pages("Quasarwidget", store_path=self.knowledge))
        self.assertTrue(search_pages("Quasarwidget", store_path=self.knowledge, department=False))
        self.assertTrue(self._find("Quasarwidget", conversation_id="topic"))
        self.assertFalse(self.sources.visible_department_reference(hit, conversation_id="other"))

    def test_news_archive_report_revisions_and_cutoff(self):
        old, new = "2024-01-01T12:00:00Z", "2024-02-01T12:00:00Z"
        with closing(sqlite3.connect(self.sources.articles_path)) as db, db:
            db.execute("CREATE TABLE article_sources(article_id,content_hash,metadata_json,last_seen)")
            row = dict(title="Quasarwidget news", url="https://example.org/news?token=secret&item=5",
                       published_at=old, content_scope="summary", summary="Quasarwidget made a profit.")
            for key, date in (("old", old), ("future", new)):
                db.execute("INSERT INTO article_sources VALUES (?,?,?,?)", (key, key, json.dumps(row), date))
        with closing(sqlite3.connect(self.sources.research_path)) as db, db:
            db.execute("CREATE TABLE research_sources(id,content_hash,published_at,available_at,body_json)")
            row = dict(title="Archive", url="https://example.org/doc", captured_at=old, text="Quasarwidget source.")
            db.execute("INSERT INTO research_sources VALUES ('a','v',?,?,?)", (old, old, json.dumps(row)))
            db.execute("INSERT INTO research_sources VALUES ('hidden','v',?,?,?)",
                       (old, old, json.dumps(dict(row, is_private=True))))
        with closing(sqlite3.connect(self.sources.reports_path)) as db, db:
            db.execute("CREATE TABLE research_reports(id,metadata_json,created_at,sources_json)")
            db.execute("CREATE TABLE research_revisions(id,report_id,version,title,body,created_at)")
            db.execute("INSERT INTO research_reports VALUES ('r','{}',?,'[]')", (old,))
            for key, version, date in (("r1",1,old),("r2",2,new)):
                db.execute("INSERT INTO research_revisions VALUES (?,'r',?,'Study','Quasarwidget report.',?)",
                           (key, version, date))
        hits = self._find("Check Quasarwidget", cutoff=old, historical=True)
        self.assertEqual(len(hits), 3)
        by_origin = {row["origin"]: row for row in hits}
        self.assertEqual(by_origin["saved_report"]["version"], "r1")
        self.assertEqual(by_origin["article_store"]["locator"], "來源摘要")
        self.assertEqual(by_origin["article_store"]["url"], "https://example.org/news?item=5")
        self.assertTrue(all(self.sources.visible_department_reference(hit) for hit in hits))
        self.assertFalse(self.sources.read_department_reference(dict(hits[0], excerpt_sha256="obsolete")))
        latest = self._find("Check Quasarwidget", cutoff=new)
        self.assertEqual(next(row for row in latest if row["origin"] == "saved_report")["version"], "r2")
