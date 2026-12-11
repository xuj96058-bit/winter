from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from winter_agents import a1, vibe_compare, vibe_dialog, vibe_reports
from winter_agents.coordinator import Coordinator


class VibeResearchTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(a1, "PRIVATE", self.folder))
        book = {"metrics": {"return_pct": 1.52, "max_drawdown_pct": 3.02}}
        self.report = dict(start="2026-10-19", end="2026-11-13", sessions=20, direction="strongest",
                           factor_id="academic_high52w", scenario="Test", factor=book,
                           original=book, equal_hold=book)

    def test_storage_idempotent_and_detects_modification(self):
        key = vibe_reports.save(self.report)["id"]
        self.assertEqual(vibe_reports.save(self.report)["id"], key)
        self.assertEqual(len(vibe_reports.history()), 1)
        conn = sqlite3.connect(self.folder / "vibe_research.sqlite3")
        try:
            conn.execute("UPDATE reports SET evidence='{}'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(ValueError):
            vibe_reports.load(key)

    def test_rejects_modified_scenario_before_worker(self):
        with self.assertRaises(ValueError):
            vibe_compare.compare({"id":"QC-example"}, {}, "academic_high52w")

    def test_local_chinese_handoff_and_saved_reply_without_draft(self):
        fault = Mock(side_effect=AssertionError("unexpected AI or execution"))
        c = Coordinator(self.folder, a3_runner=fault, a1_runner=fault, intent_classifier=fault, start_worker=False)
        self.addCleanup(c.close)
        cid = c.create_conversation()["id"]
        meta = dict(id="academic_high52w", nickname="52w", min_warmup_bars=252,
                    columns_required=["close"], extras_required=[], requires_sector=False)
        doc = vibe_reports.save(self.report)
        with patch("winter_agents.vibe_factors.catalog", return_value=[meta]):
            for msg in ("比較 11 隻板塊 ETF 的 52 週高點因子和原策略", "查看已保存的52週高點因子比較"):
                job = c.submit(cid, msg, options={"allow_paid":False})
                c.run_once()
                done = c.get_job(job["id"])
                self.assertEqual(done["status"], "completed")
                self.assertEqual(done["result"]["chat"]["factor_id"], meta["id"])
        self.assertEqual(done["result"]["chat"]["report_id"], doc["id"])
        self.assertIn("+1.52%", done["result"]["chat"]["summary"])
        fault.assert_not_called()
        self.assertIsNone(vibe_dialog.dispatch("NVDA 突破 52 週高點買入", "auto", {}))
        self.assertIsNone(vibe_dialog.dispatch("alpha zoo", "auto", {"confirm_draft_id":"abc"}))
