from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from early_winter import task_documents as docs


class TaskDocumentTests(unittest.TestCase):
    def test_evidence_is_tied_to_conversation_version_and_time(self):
        with tempfile.TemporaryDirectory() as folder:
            library = Path(folder) / "knowledge.db"
            text = b"Quarterly evidence: utilization moved from 81% to 87%."
            upload = BytesIO(text)
            upload.name = "earnings.md"
            prepared = docs.prepare([upload])
            docs.save(library, "topic-A", prepared)
            docs.save(library, "topic-A", prepared)
            self.assertFalse(library.exists())
            self.assertEqual(len(docs.list_files(library, "topic-A")), 1)
            ref, = docs.search(library, "topic-A", "摘要這份附件", cutoff="2099-01-01")
            self.assertEqual(ref["excerpt"], text.decode())
            self.assertEqual(docs.read_original(library, "topic-A", ref["doc_id"]), text)
            self.assertEqual(docs.resolve(library, "topic-A", ref)["excerpt"], text.decode())
            self.assertIsNone(docs.resolve(library, "topic-A", dict(ref, excerpt_sha256="tampered")))
            self.assertIsNone(docs.resolve(library, "topic-B", ref))
            self.assertFalse(docs.search(library, "topic-B", "utilization"))
            self.assertFalse(docs.search(library, "topic-A", "utilization", cutoff="2000-01-01"))
            self.assertIsNone(docs.resolve(library, "topic-A", ref, cutoff="2000-01-01"))
            with self.assertRaises(ValueError):
                docs.read_original(library, "topic-B", ref["doc_id"])
