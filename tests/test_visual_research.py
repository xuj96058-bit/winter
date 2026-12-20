"""Cloud visual integration. Real coordinator + ledgers; simulated provider only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from early_winter import task_documents as docs
from tests.test_visual_batches import _deck
from tests.test_visual_chat import _upload
from winter_agents import visual_upgrade
from winter_agents.coordinator import Coordinator

KEY = "offline-example-key"


def reply(endpoint, payload, headers):
    report = "跨頁綜合。" if "Synthesize" in payload["instructions"] else "本批逐頁分析。"
    return dict(status="completed", model=payload["model"], service_tier="default",
                usage=dict(input_tokens=1200, output_tokens=300),
                output=[dict(type="message", role="assistant", content=[dict(type="output_text", text=report)])])


class VisualResearchTests(unittest.TestCase):
    def setUp(self):
        self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.send = self.enterContext(patch("early_winter.workbench.chat._send_json", side_effect=reply))
        self.ocr = self.enterContext(patch("early_winter.visual_ocr.ocr_images",
                                           side_effect=lambda images: ["Chart label"] * len(images)))
        self.enterContext(patch("winter_agents.coordinator._environment_connection",
                                side_effect=AssertionError("No environmental credentials")))
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = root / "knowledge.db"
        self.c = Coordinator(root, start_worker=False, workbench_sources=SimpleNamespace(knowledge_db=self.store))
        self.addCleanup(self.c.close)
        self.enterContext(patch.dict(os.environ, WINTER_BUDGET_DB=str(self.c.db_path)))
        self.cid = self.c.create_conversation()["id"]
        files = docs.prepare([_upload("private-deck.pptx", _deck(35))])
        docs.save(self.store, self.cid, files)
        self.opts = dict(allow_paid=True, research_provider="openai", research_model="gpt-6.2-sol",
                         max_usd=3., visual_cloud=True, visual_files=[files[0][1]], output_language="zh-Hant")
        self.draft = dict(question="逐頁研究整份 35 頁 private-deck.pptx。", request_id="once",
                          route="chat", options=self.opts)

    def tearDown(self):
        self.network.assert_not_called()

    def _run(self):
        job = self.c.submit(self.cid, **self.draft, research_api_key=KEY)
        self.assertTrue(self.c.run_once())
        saved = self.c.get_job(job["id"])
        self.assertEqual(saved["status"], "completed", saved.get("error"))
        self.assertNotIn(saved["id"], self.c._research_keys)
        return saved["result"]["chat"]

    def test_whole_deck_scoped_transport_and_receipt(self):
        result = self._run()
        self.assertEqual(result["summary"], "跨頁綜合。")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["receipt"]["calls"]), 6)
        self.assertEqual(result["image_count"], 35)
        self.assertEqual(self.send.call_count, 6)
        self.assertLess(result["quote_usd"], 3.)
        pages = [n for review in result["batches"] for n in review["coverage"][0]["pages"]]
        self.assertEqual(pages, list(range(1,36)))
        for call in self.send.call_args_list:
            payload = call.args[1]
            self.assertNotIn("private-deck.pptx", json.dumps(payload))
            self.assertNotIn("tools", payload)
            self.assertFalse(payload["store"])
        packet = json.loads(self.send.call_args.args[1]["input"][0]["content"][0]["text"])
        self.assertEqual(len(packet["reports"]), 5)
        self.assertIn("35", packet["reports"][-1]["pages"][-1])
        self.assertEqual(packet["reports"][0]["notes"], "本批逐頁分析。")
        with self.c._db() as db:
            dump = "\n".join(db.iterdump())
        for token in (KEY, "data:image/", "base64,"):
            self.assertNotIn(token, dump)
        self.c.submit(self.cid, **self.draft, research_api_key=KEY)
        self.assertFalse(self.c.run_once())

    def test_explicit_long_range(self):
        self.draft["question"] = "分析第 9 至 21 頁"
        result = self._run()
        pages = [p for r in result["batches"] for p in r["coverage"][0]["pages"]]
        self.assertEqual(pages, list(range(9,22)))
        self.assertEqual(self.send.call_count, 3)

    def test_budget_blocks_before_first_batch(self):
        self.draft["question"] += "研究預算 US$0.80"
        result = self._run()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["available_usd"], .8)
        self.send.assert_not_called()
        self.assertFalse(result["receipt"]["calls"])

    def test_daily_budget_blocks_before_first_batch(self):
        self.c._daily_limit_usd = .9
        self.assertEqual(self._run()["status"], "blocked")
        self.send.assert_not_called()

    def test_conflicting_upload_instructions_and_invalid_scope_send_nothing(self):
        for i, question in enumerate(("只用本機", "圖表不要上傳", "no cloud", "除了第 2 頁", "第 36 頁")):
            self.draft.update(request_id=f"conflict-{i}", question=question)
            with self.subTest(question=question):
                self.assertEqual(self._run()["status"], "blocked")
                self.send.assert_not_called()

    def test_timeout_leaves_previous_results_and_no_retry(self):
        def stop(*args):
            if self.send.call_count == 3:
                raise TimeoutError(KEY)
            return reply(*args)
        self.send.side_effect = stop
        result = self._run()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["batches"]), 2)
        self.assertEqual(self.send.call_count, 3)
        self.assertNotIn(KEY, repr(result))
        self.assertTrue(any(item["conservative_estimate"] for item in result["receipt"]["calls"]))

    def test_truncated_first_reply_retains_transcripts_and_verified_text_without_retry(self):
        def truncate(*args):
            response = reply(*args)
            return dict(response, status="incomplete", incomplete_details=dict(reason="max_output_tokens"))
        self.send.side_effect = truncate
        result = self._run()
        self.assertEqual(result["status"],"partial")
        self.assertEqual(result["diagnostic"]["stage"],"batch_1")
        self.assertEqual(result["diagnostic"]["reason"],"max_output_tokens")
        self.assertIn("本批逐頁分析",result["partial_answer"])
        self.assertEqual(result["ocr"]["recognized"],35)
        self.assertEqual(result["image_count"],0)
        self.assertNotIn("Chart label",json.dumps(result))
        self.assertIn("Chart label",json.dumps(self.send.call_args.args[1]))
        self.send.assert_called_once()
        self.assertEqual(len(result["receipt"]["calls"]),1)

    def test_synthesis_failure_keeps_reports(self):
        def stop(*args):
            if self.send.call_count == 6:
                raise TimeoutError(KEY)
            return reply(*args)
        self.send.side_effect = stop
        result = self._run()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["batches"]), 5)
        self.assertEqual(self.send.call_count, 6)

    def test_legacy_idempotent_replay_and_conflicts(self):
        self.draft["question"] = "請分析第 20 頁"
        def run():
            visual_upgrade.cloud_turn(self.store, self.cid, self.draft, lambda *a: None, KEY)
        run()
        run()
        self.draft["question"] = "請看第 19 頁"
        with self.assertRaises(ValueError):
            run()
        self.assertEqual(len(self.c.list_messages(self.cid)), 2)
        self.assertFalse(self.c.run_once())
        self.send.assert_called_once()

    def test_no_implicit_or_cross_workflow_scope(self):
        for override in (dict(allow_paid=False), dict(visual_cloud=1), dict(lab_cloud=True),
                         dict(research_provider="local_qwen"), dict(visual_files=[]), dict(max_usd=0)):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.c.submit(self.cid, "read", route="chat", options=dict(self.opts, **override),
                              research_api_key=KEY)
        with self.assertRaises(ValueError):
            self.c.submit(self.cid, **self.draft)
        with self.assertRaises(ValueError):
            self.c.submit(self.cid, "read", route="chat", options=dict(allow_paid=True, visual_cloud=True),
                          research_api_key=KEY)
        with self.assertRaises(ValueError):
            self.c.submit(self.cid, "本題免費", route="chat", options=self.opts, research_api_key=KEY)
        self.send.assert_not_called()
