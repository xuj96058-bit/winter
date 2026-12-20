"""Synthetic saved review and isolated ledgers. No provider or attachment store."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents.lab_cloud import CloudError
from winter_agents.visual_revision_cloud import rewrite


_KEY = "offline-revision-credential"
_MODEL = "gpt-6.2-sol"
_SUMMARY = "第 3 頁以 BTC 示範，見 private Method.pptx。第 4 頁討論三買。"
_TURNS = ["讀 PRIVATE method.PPTX 及 Method.pptx，生成策略", "只保留三買", "我想用來做美股市場"]
_DRAFT = "美股三買研究草稿（第 4 頁）。等價格回踩確認。"


def _reply(**output):
    return dict(status="completed", model=_MODEL, service_tier="default",
                usage=dict(input_tokens=100, output_tokens=20),
                output=[dict(role="assistant", content=[dict(type="output_text", text=json.dumps(output))])])


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite3"
        self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.send = self.enterContext(patch("early_winter.workbench.chat._send_json", return_value=_reply(draft=_DRAFT)))
        self.job = dict(id="revision", conversation_id="same", question=_TURNS[-1],
                        options=dict(allow_paid=True, visual_revision_cloud=True, research_provider="openai",
                                     research_model=_MODEL, max_usd=3., task_budget_usd=3.),
                        routing=dict(visual_source_job_id="original"))
        self.source = dict(type="visual_reading", status="complete", mode="cloud", summary=_SUMMARY,
                           plan=[dict(coverage=[dict(file="private Method.pptx"), dict(file="Method.pptx")],
                                      image_links=["private-image-hash"])],
                           ocr="sensitive-transcript", batches=[dict(summary="private-batch")])
        self.sql("""CREATE TABLE jobs(id TEXT PRIMARY KEY, conversation_id TEXT, status TEXT, question TEXT,
                    routing TEXT, options TEXT, result TEXT)""")
        self.sql("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", "original", "same", "completed", _TURNS[0],
                 "{}", "{}", json.dumps(dict(chat=self.source)))
        self.sql("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", "edit", "same", "completed", _TURNS[1],
                 json.dumps(self.job["routing"]), "{}", "{}")
        self.sql("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", "revision", "same", "running", _TURNS[-1],
                 json.dumps(self.job["routing"]), json.dumps(self.job["options"]), "{}")

    def tearDown(self):
        self.network.assert_not_called()

    def sql(self, query, *parameters):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, parameters).fetchall()

    def revise(self, *, instructions=_TURNS, summary=_SUMMARY, key=_KEY, day=5., **flags):
        job = dict(self.job, options=dict(self.job["options"], **flags))
        return rewrite(job, key, self.path, day, summary=summary, instructions=instructions)

    def test_one_redacted_text_request_keeps_user_changes_and_issues_receipt(self):
        draft, receipt = self.revise()
        self.assertEqual(draft, _DRAFT)
        self.assertEqual(receipt["cost_usd"], .0007)
        self.assertEqual([row["stage"] for row in receipt["calls"]], ["rewrite"])
        payload = self.send.call_args.args[1]
        self.assertFalse(payload["store"])
        self.assertNotIn("tools", payload)
        self.assertIn("Traditional Chinese", payload["instructions"])
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertEqual(payload["text"]["format"]["schema"]["required"], ["draft"])
        packet = json.loads(payload["input"])
        self.assertEqual(set(packet), {"user_requests", "saved_analysis"})
        self.assertEqual(packet["user_requests"][1:], _TURNS[1:])
        self.assertIn("文件 1 及 文件 2", packet["user_requests"][0])
        self.assertIn("第 4 頁", packet["saved_analysis"])
        for private in (_KEY, "pptx", "private", "sensitive-transcript", "input_image", "visual_files"):
            self.assertNotIn(private, json.dumps(payload).lower())
        self.assertEqual(self.sql("SELECT stage,charged FROM research_stage_budget"), [("revision_rewrite", .0007)])
        self.assertEqual(self.sql("SELECT state,charged_usd FROM daily_budget_ledger"), [("settled", .0007)])
        with self.assertRaises(CloudError):
            self.revise()
        self.send.assert_called_once()

    def test_independent_durable_consent_and_limits(self):
        for flags in (dict(key=None), dict(allow_paid=False), dict(visual_revision_cloud=False),
                      dict(visual_revision_cloud=1), dict(visual_cloud=True), dict(lab_cloud=True),
                      dict(visual_files=["f"*64]), dict(research_model="unknown"), dict(max_usd=.001)):
            with self.subTest(flags), self.assertRaises(CloudError):
                self.revise(**flags)
        self.sql("UPDATE jobs SET options='{}' WHERE id='revision'")
        with self.assertRaises(CloudError):
            self.revise()
        self.send.assert_not_called()

    def test_retry_after_a_misrouted_turn_does_not_need_to_include_duplicate_text(self):
        self.sql("UPDATE jobs SET question=?,routing='{}' WHERE id='edit'", _TURNS[-1])
        self.revise(instructions=[_TURNS[0], _TURNS[-1]])
        requests = json.loads(self.send.call_args.args[1]["input"])["user_requests"]
        self.assertEqual(requests.count(_TURNS[-1]), 1)

    def test_daily_limit_blocks_before_send(self):
        with self.assertRaises(CloudError):
            self.revise(day=.001)
        self.send.assert_not_called()

    def test_wrong_source_or_untrusted_content_never_sent(self):
        for change in (dict(summary="substituted"), dict(instructions=[]), dict(instructions=["not this question"]),
                       dict(instructions=["sensitive-transcript", _TURNS[-1]]),
                       dict(instructions=[_TURNS[1], _TURNS[0], _TURNS[-1]])):
            with self.subTest(change), self.assertRaises(CloudError):
                self.revise(**change)
        for change in (dict(mode="local_batches"), dict(status="partial"), dict(type="assistant_chat")):
            self.sql("UPDATE jobs SET result=? WHERE id='original'", json.dumps(dict(chat=dict(self.source, **change))))
            with self.subTest(change), self.assertRaises(CloudError):
                self.revise()
        self.sql("UPDATE jobs SET result=?, conversation_id='another' WHERE id='original'",
                 json.dumps(dict(chat=self.source)))
        with self.assertRaises(CloudError):
            self.revise()
        self.send.assert_not_called()

    def test_unsafe_or_local_only_user_request_never_sent(self):
        for text in (_KEY, "other-file.pdf", "不要上傳到雲端", "data:image/png;base64,anything"):
            self.sql("UPDATE jobs SET question=? WHERE id='revision'", text)
            self.job["question"] = text
            with self.subTest(text), self.assertRaises(CloudError):
                self.revise(instructions=[_TURNS[0], text])
        self.send.assert_not_called()

    def test_invalid_schema_settles_verified_usage_without_retry(self):
        self.send.return_value = _reply(draft=_DRAFT, execution_authorized=True)
        with self.assertRaises(CloudError):
            self.revise()
        self.assertEqual(self.sql("SELECT charged_usd FROM daily_budget_ledger"), [(.0007,)])
        self.send.assert_called_once()

    def test_no_active_markdown_images_or_html(self):
        self.send.return_value = _reply(draft="![remote](relative-image) <script>")
        text, _ = self.revise(output_language="en")
        self.assertIn("English", self.send.call_args.args[1]["instructions"])
        self.assertNotIn("![", text)
        self.assertNotIn("<script>", text)

    def test_unsafe_model_text_withheld(self):
        self.send.return_value = _reply(draft="data:image/png;base64,secret")
        with self.assertRaises(CloudError) as error:
            self.revise()
        self.assertNotIn("secret", str(error.exception))
        self.send.assert_called_once()
