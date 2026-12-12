"""Offline KB evaluation against a synthetic snapshot, without API credentials."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import runtime
runtime.configure(preserve_test_env=True)

from memory_training.knowledge_store import KnowledgeStore
from scripts.step5_kb_qa_eval import evaluate_cases

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/step5_kb_qa_eval.py"


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "knowledge.db"
        self.fixture = self.root / "cases.json"
        self.out = self.root / "results" / "report.json"
        store = KnowledgeStore(self.db)
        self.a = store.import_source("a.txt", b"Bullish engulfing requires prior bearish body.")["id"]
        self.b = store.import_source("b.txt", b"Rainfall patterns vary with local geography.")["id"]
        self.query = {
            "id": "hit", "question": "What is bullish engulfing?", "answerable": True,
            "source_ids": [self.b, self.a], "gold_source_ids": [self.a],
        }
        self.insufficient = {
            "id": "unknown", "question": "What happens tomorrow?", "answerable": False,
            "source_ids": [self.a, self.b],
        }

    def run_cli(self, cases, *, output=None):
        self.fixture.write_text(json.dumps(cases), encoding="utf-8")
        # Exercise the direct entry point without Winter's preconfigured PYTHONPATH.
        env = {key: value for key, value in os.environ.items() if key.upper() in {
            "SYSTEMROOT", "PATH", "TEMP", "TMP", "WINDIR", "WINTER_ISOLATED_TEST"}}
        env.update(PYTHONUTF8="1", HOME=str(self.root), USERPROFILE=str(self.root))
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--db", str(self.db), "--cases", str(self.fixture),
             "--out", str(output or self.out), "--k", "1"], cwd=self.root, timeout=45,
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def test_cli_real_bm25_independent_of_labels_cutoff_and_missing_answers(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        result = self.run_cli([
            self.query,
            dict(self.query, id="decoy", gold_source_ids=[self.b]),
            dict(self.query, id="early", as_of="2000-01-01T00:00:00Z"),
            self.insufficient,
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, hashlib.sha256(self.db.read_bytes()).hexdigest())
        raw = self.out.read_text(encoding="utf-8")
        self.assertNotIn("prior bearish body", raw)
        report = json.loads(raw)
        self.assertEqual(report["database_sha256"], before)
        self.assertEqual(report["retrieval_recall"], 0.3333)
        hit, miss, early, unknown = report["cases"]
        self.assertEqual(hit["retrieved_source_ids"], [self.a])
        self.assertEqual(miss["retrieved_source_ids"], [self.a])
        self.assertEqual(miss["failure_reason"], "retrieval_miss")
        self.assertEqual(early["retrieved_source_ids"], [])
        self.assertIsNone(unknown["abstained"])
        self.assertIsNone(report["abstention_accuracy"])
        self.assertEqual(report["abstention_unscored"], 1)

    def test_recorded_answers_only_and_multisource_recall(self):
        result = self.run_cli([
            dict(self.query, gold_source_ids=[self.a, self.b]),
            dict(self.insufficient, id="a", answer="資料不足，無法回答。"),
            dict(self.insufficient, id="b", answer="Some unsupported prediction."),
            dict(self.insufficient, id="c", answer="  "),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = self.out.read_text(encoding="utf-8")
        self.assertNotIn("unsupported prediction", raw)
        report = json.loads(raw)
        self.assertEqual(report["retrieval_recall"], 0.5)
        self.assertEqual(report["retrieval_hit_rate"], 1.0)
        self.assertEqual(report["abstention_scored"], 2)
        self.assertEqual(report["abstention_unscored"], 1)
        self.assertEqual(report["abstention_accuracy"], 0.5)

    def test_reject_missing_scope_and_output_overwriting_inputs(self):
        before = self.db.read_bytes()
        result = self.run_cli([dict(self.query, source_ids=[])])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("source_ids", result.stderr)
        self.assertFalse(self.out.exists())
        for path in (self.db, self.fixture):
            result = self.run_cli([self.query], output=path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("overwrite", result.stderr)
        self.assertEqual(self.db.read_bytes(), before)

    def test_injected_answer_none_is_unscored(self):
        report = evaluate_cases([self.insufficient], lambda q: [], lambda q, rows: None)
        self.assertIsNone(report["abstention_accuracy"])
        self.assertIsNone(report["cases"][0]["failure_reason"])


if __name__ == "__main__":
    unittest.main()
