import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from early_winter_news.chartbook import ChartbookStore
from early_winter_news.research_store import ResearchStore
from winter_agents import assistant_report_edits as edits, research_archives


class ReportCommandsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / edits._REPORT_DB
        with ResearchStore(self.path) as store:
            args = dict(topic="quarterly", as_of="2026-01-01", model="fixture", provider="fixture", sources=[])
            self.report = store.create_report(title="原本標題", body="第一段。\n\n第二段。", **args)
            self.other = store.create_report(title="Other", body="Do not edit", **args)
        rid = self.report["revision_id"]
        self.aid = research_archives._identifier("report", rid, rid)

    def run_command(self, q, archive=None, task=None):
        opts = dict(autonomous_research=True, continue_archive_id=archive or self.aid)
        job = dict(question=q, id=task or str(uuid4()), options=opts, conversation_id="topic")
        tool = edits.dispatch(q, opts)
        self.assertIsNotNone(tool, q)
        return edits.run(self.root, job, tool)

    def test_versioned_edit_restore_and_idempotent_replay(self):
        one = self.run_command("把標題改為「新標題」", task="idempotent")
        self.assertEqual(one["version"], 2)
        replay = self.run_command("把標題改為「新標題」", task="idempotent")
        self.assertEqual(one["archive_id"], replay["archive_id"])
        stale = self.run_command("把第 2 段改為「另一版」")
        self.assertEqual(stale["status"], "conflict")
        two = self.run_command("把第 2 段改為「修訂內容。」", one["archive_id"])
        three = self.run_command("追加小標題「風險」", two["archive_id"])
        self.assertEqual(edits.visible_revision(self.root, three)["detail"]["markdown"], "第一段。\n\n修訂內容。\n\n## 風險")
        four = self.run_command("刪除第 1 段", three["archive_id"])
        self.assertEqual(edits.visible_revision(self.root, four)["detail"]["markdown"], "修訂內容。\n\n## 風險")
        restored = self.run_command("還原到 v1", four["archive_id"])
        self.assertEqual(restored["version"], 6)
        with ResearchStore(self.path) as store:
            versions = store.list_revisions(self.report["id"])
            self.assertEqual(versions[0]["restored_from_revision_id"], self.report["revision_id"])
            self.assertEqual(versions[0]["body"], versions[-1]["body"])
            self.assertEqual(store.get_report(self.other["id"])["version"], 1)

    def test_export_pinned_old_revision_and_chart(self):
        chartpath = self.path.with_name("chartbook.sqlite3")
        with ChartbookStore(chartpath) as store:
            chart = store.create_chart(dict(title="Sales", publisher="Fixture", source_url="https://example.org/data",
                metric="sales", unit="USD", method="source_data", points=[dict(date="2025-01-01", value=3)]))
        marker = f"<!-- winter-chart:{chart['id']}:{chart['content_hash']} -->"
        new = self.run_command("新增段落「" + marker + "」")
        result = self.run_command("匯出圖表", new["archive_id"])
        payload = edits.download(self.root, result, (chart["id"],chart["content_hash"]))
        self.assertEqual(json.loads(payload)["points"][0]["value"], 3)
        with self.assertRaises(ValueError):
            edits.download(self.root, result, (chart["id"],"altered"))
        exported = self.run_command("匯出這份研報為 Markdown")
        original = edits.download(self.root, exported).decode()
        self.assertIn("第二段。", original)
        self.assertNotIn("winter-chart", original)
        with patch.object(edits,"read_archive",return_value=None), self.assertRaises(ValueError):
            edits.download(self.root, exported)

    def test_named_revision_and_research_questions_are_not_blind_edits(self):
        opts = {"autonomous_research":True}
        q = "把研報「原本標題」v1 的標題改成「新版本」"
        job = dict(question=q, options=opts, id="named", conversation_id="topic")
        result = edits.run(self.root, job, edits.dispatch(q, opts))
        self.assertEqual(result["version"], 2)
        self.assertIsNone(edits.dispatch("這份報告請把交易成本改為雙倍並回測", opts))
        self.assertIsNone(edits.dispatch("不要把標題改為「其他」", opts))

    def test_normal_assistant_submission_writes_once_in_selected_report(self):
        from winter_agents.coordinator import Coordinator
        from winter_agents import research_budget
        c = Coordinator(self.root / "coord", start_worker=False)
        self.addCleanup(c.close)
        research_budget.set_task_limit(0, self.root / "coord")
        cid = c.create_conversation("Fixture")["id"]
        actual_read, actual_run = research_archives.read_archive, edits.run
        with (patch.object(research_archives, "read_archive", side_effect=lambda root,*args,**kw:actual_read(self.root,*args,**kw)),
              patch.object(edits, "run", side_effect=lambda root,job,tool:actual_run(self.root,job,tool))):
            job = c.submit(cid, "把研報標題改為「測試」", options=dict(autonomous_research=True, continue_archive_id=self.aid))
            self.assertTrue(c.run_once())
            result = c.get_job(job["id"])
            self.assertEqual(result["status"], "completed", result.get("error"))
            self.assertEqual(result["result"]["a1"]["version"], 2)
            self.assertEqual(result["research_budget"]["charged_upper_usd"], 0)
