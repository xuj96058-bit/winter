from io import BytesIO
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from memory_training.knowledge_import import MAX_FILE_BYTES
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.chat_uploads import import_chat_files


class Upload(BytesIO):
    def __init__(self, name, data):
        super().__init__(data)
        self.name = name
        self.size = len(data)


class ChatUploadTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = KnowledgeStore(root / "knowledge.db")

    def test_prefix_free_names_order_and_content_deduplication(self):
        uploads = [
            Upload(r"folder\First.MD", b"# first"),
            Upload("other.txt", b"second"),
            Upload("renamed.md", b"# first"),
        ]
        ids, errors = import_chat_files(self.store, uploads)
        self.assertEqual(errors, [])
        by_id = {row["id"]: row for row in self.store.list_sources()}
        self.assertEqual([by_id[key]["title"] for key in ids], ["First.MD", "other.txt"])
        self.assertEqual(len(by_id), 2)
        self.assertEqual(import_chat_files(self.store, uploads), (ids, []))

    def test_failed_file_can_be_fixed_without_duplicating_successful_import(self):
        first = Upload("one.txt", b"one")
        ids, errors = import_chat_files(self.store, [first, Upload("two.txt", b"")])
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("two.txt", errors[0])
        new_ids, errors = import_chat_files(self.store, [first, Upload("two.txt", b"two")])
        self.assertEqual(errors, [])
        self.assertEqual(len(new_ids), 2)
        self.assertEqual(ids[0], new_ids[0])
        self.assertEqual(len(self.store.list_sources()), 2)

    def test_count_extension_and_size_are_checked_before_import(self):
        store = Mock()
        unsupported = Mock()
        unsupported.name = "report.docx"
        large = Mock()
        large.name, large.size = "big.pdf", MAX_FILE_BYTES + 1
        for uploads in ([], [large] * 9, [unsupported, large]):
            ids, errors = import_chat_files(store, uploads)
            self.assertFalse(ids)
            self.assertTrue(errors)
        store.import_source.assert_not_called()
        large.getvalue.assert_not_called()
        unsupported.getvalue.assert_not_called()

    def test_pdf_parser_leaves_database_writable_and_failed_index_rolls_back(self):
        from pypdf import PdfWriter
        from early_winter.document_library import search_pages

        writer = PdfWriter()
        writer.add_blank_page(width=240, height=240)
        buffer = BytesIO()
        writer.write(buffer)
        def parse_outside_writer(body):
            self.assertEqual(body, buffer.getvalue())
            db = sqlite3.connect(self.store.path, timeout=0)
            try:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            finally:
                db.close()
            return [{"page": 1, "text": "Orchid revenue", "kind": "scan", "parser": "test OCR"}]

        with patch("early_winter.document_parser.parse_pdf", side_effect=parse_outside_writer), \
                patch("early_winter.document_library.index_pdf", side_effect=ValueError("test indexing failure")):
            with self.assertRaisesRegex(ValueError, "test indexing failure"):
                self.store.import_source("scan.pdf", buffer.getvalue())
        self.assertEqual(self.store.list_sources(False), [])
        self.assertEqual(search_pages("Orchid", store_path=self.store.path), [])
        with patch("early_winter.document_parser.parse_pdf", side_effect=parse_outside_writer) as parser:
            source = self.store.import_source("scan.pdf", buffer.getvalue())
            self.assertTrue(self.store.import_source("duplicate.pdf", buffer.getvalue())["duplicate"])
            parser.assert_called_once()
        self.assertEqual(self.store.shared_pdf(source["id"]), search_pages("Orchid", store_path=self.store.path)[0]["doc_id"])
