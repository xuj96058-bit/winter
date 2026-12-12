import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import runtime
from winter_agents import a1


class PortableDataTests(unittest.TestCase):
    def test_new_install_creates_empty_stores_and_preserves_local_reports_on_restart(self):
        imports = [str(runtime.ENGINE / "src"), str(runtime.ENGINE), *sys.path]
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "path", imports):
            from early_winter.weekly_archive import save_report
            from memory_training.knowledge_store import KnowledgeStore

            engine = Path(folder) / "Winter Copy" / "engine"
            private = engine / "memory_training" / "private"
            weekly = private / "weekly_market.sqlite3"
            with patch.object(runtime, "storage_root", return_value=engine.parent), patch.object(a1, "WEEKLY_DB", weekly):
                runtime.initialize_local_stores()
                self.assertTrue((engine / ".local").is_dir())
                self.assertEqual(KnowledgeStore(private / "knowledge.db").list_sources(), [])
                self.assertEqual(a1.list_editions(), [])
                identifier = save_report(
                    {"week_end": "2025-11-14", "title": "Local report", "markdown": "Test",
                     "evidence": [{"id": "sample"}]}, db_path=weekly
                )
                runtime.initialize_local_stores()
                self.assertEqual([item["id"] for item in a1.list_editions()], [identifier])
