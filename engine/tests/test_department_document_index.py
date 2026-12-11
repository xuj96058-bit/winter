"""Offline regression cases for shared, versioned PDF sources."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone, timedelta
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from early_winter import document_library as library


class DepartmentDocumentIndexTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "knowledge.db"
        writer = PdfWriter()
        for width in (400, 500):
            writer.add_blank_page(width=width, height=650)
        out = BytesIO()
        writer.write(out)
        self.body = out.getvalue()
        self.pages = [
            {"page": 1, "kind": "text", "text": "Presentation and agenda.", "parser": "fixture"},
            {"page": 2, "kind": "table", "text": "Foreign exchange sensitivity. EPS in USD per share.",
             "parser": "fixture", "warnings": ["Consult original chart."]},
        ]

    def add(self, **kwargs):
        return library.index_pdf(self.body, kwargs.pop("filename", "slides.pdf"),
                                 pages=self.pages, store_path=kwargs.pop("store_path", self.db), **kwargs)

    def test_chinese_lookup_download_and_absent_question(self):
        doc_id = self.add()
        page, = library.search_pages("匯率", store_path=self.db)
        self.assertEqual((page["doc_id"], page["page"]), (doc_id, 2))
        self.assertIn("Foreign exchange", page["excerpt"])
        self.assertTrue(page["warnings"])
        download = PdfReader(BytesIO(library.read_page_pdf(doc_id, 2, store_path=self.db)))
        self.assertEqual(len(download.pages), 1)
        self.assertEqual(download.pages[0].mediabox.width, 500)
        self.assertFalse(library.search_pages("nondisclosedwidget", store_path=self.db))
        self.assertEqual(len(library.search_pages("", doc_id=doc_id, store_path=self.db)), 2)
        with self.assertRaises(ValueError):
            library.read_page_pdf(doc_id, 0, store_path=self.db)

    def test_explicit_connection_rollback_and_atomic_parse_failure(self):
        with closing(sqlite3.connect(self.db)) as connection:
            self.add(store_path=connection)
            connection.rollback()
        self.assertFalse(library.search_pages("EPS", store_path=self.db))
        with self.assertRaises(KeyError):
            library.index_pdf(self.body, "broken.pdf", pages=[self.pages[0], {"page": 2}], store_path=self.db)
        self.assertFalse(library.search_pages("presentation", store_path=self.db))

    def test_private_and_public_provenance_and_cutoff(self):
        doc_id = self.add(filename="my-copy.pdf")
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        self.assertFalse(library.search_pages("EPS", as_of=yesterday, store_path=self.db))
        official = {"source_url": "https://issuer.example/filing.pdf", "published_at": "2024-05-01T09:00:00Z"}
        self.assertEqual(self.add(filename="filing.pdf", **official), doc_id)
        self.assertFalse(library.search_pages("EPS", as_of="2024-05-01T08:59:59Z", store_path=self.db))
        page, = library.search_pages("EPS", as_of=official["published_at"], store_path=self.db)
        self.assertEqual((page["filename"], page["source_url"]), ("filing.pdf", official["source_url"]))
        # Simulate a file uploaded years before the publisher URL was authenticated.
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE winter_pdf_documents SET indexed_at=? WHERE doc_id=?",
                               ("2020-01-01T00:00:00.000000+00:00", doc_id))
        self.assertFalse(library.search_pages("EPS", official_only=True, indexed_by=yesterday, store_path=self.db))
        library.delete_document(doc_id, store_path=self.db)
        self.assertEqual(library.document_info(doc_id, store_path=self.db)["page_count"], 2)

    def test_delete_private_and_concurrent_dedup(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            ids = list(pool.map(lambda _: self.add(), range(3)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(library.document_info(ids[0], store_path=self.db)["kinds"], {"text": 1, "table": 1})
        library.delete_document(ids[0], store_path=self.db)
        self.assertIsNone(library.document_info(ids[0], store_path=self.db))
        self.assertFalse(library.search_pages("EPS", store_path=self.db))

    def test_retryable_parse_is_replaced_and_dedup_keeps_finished_parse(self):
        self.pages[1]["retryable"] = True
        doc_id = self.add()
        self.assertTrue(library.document_info(doc_id, store_path=self.db)["retryable"])
        self.pages[1].update(retryable=False, text="Corrected sensitivity.")
        self.add()
        self.assertFalse(library.search_pages("EPS", store_path=self.db))
        with patch("early_winter.document_parser.parse_pdf", side_effect=AssertionError("duplicate parse")):
            self.assertEqual(library.index_pdf(self.body, "alias.pdf", store_path=self.db), doc_id)
