"""Exercise the legacy desktop path on an isolated Commander database and a synthetic reading."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import research_budget, visual_revision_bridge as bridge, visual_strategy
from winter_agents.coordinator import Coordinator, _dump, _now

_KEY = "test-revision-connection"


class RevisionBridgeTests(TestCase):
    def setUp(self):
        self.net = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = root / "knowledge.db"
        self.c = Coordinator(root, start_worker=False)
        self.addCleanup(self.c.close)
        self.enterContext(patch.dict(os.environ, WINTER_BUDGET_DB=str(self.c.db_path)))
        self.cid = self.c.create_conversation()["id"]
        self.draft = dict(route="auto", request_id="revision-1", question="我想用來做美股市場",
                          options=dict(allow_paid=False, output_language="zh-Hant", autonomous_research=True,
                                       research_model="gpt-6.2-sol", research_provider="openai"))
        source = dict(type="visual_reading", mode="cloud", status="complete", reading_id="source",
                      summary="第 1 頁以 BTC 為例。三買，30 分鐘突破中樞後等回踩，5 分鐘 MACD 背馳。",
                      plan=[dict(coverage=[dict(file="example.pptx", pages=[1], total=1)], image_links=[])])
        with self.c._db(write=True) as db:
            db.execute("""INSERT INTO jobs (id,trace_id,conversation_id,question,requested_route,route,
                         options,as_of,routing,status,result,created_at)
                         VALUES ('source','trace',?,'讀這個ppt，生成策略','chat','chat',?,?,
                                 '{"intent":"visual_reading"}','completed',?,?)""",
                       (self.cid, _dump(dict(visual_files=["1" * 64])), _now()[:10], _dump(dict(chat=source)), _now()))

    def tearDown(self):
        self.net.assert_not_called()

    def revise(self, **changes):
        return bridge.run(self.store, self.cid, dict(self.draft, **changes), key=_KEY)

    def test_local_draft_saved_once_without_worker_or_credentials(self):
        prepare = visual_strategy.prepare
        def checked(job, path, key, daily):
            self.assertIsNone(key)
            self.assertEqual(path, self.c.db_path)
            self.assertEqual(self.c.get_job(job["id"])["status"], "visual_processing")
            self.assertFalse(self.c.run_once())
            with self.assertRaises(ValueError):
                self.revise(request_id="other-tab")
            return prepare(job, path, key, daily)
        with patch.object(visual_strategy, "prepare", side_effect=checked) as generate:
            jid = self.revise()
            self.assertEqual(self.revise(), jid)
            for change in (dict(question="改用港股"), dict(route="a3"), dict(options=dict(allow_paid=True))):
                with self.subTest(change), self.assertRaises(ValueError):
                    self.revise(**change)
            generate.assert_called_once()
        saved = self.c.get_job(jid)
        self.assertEqual((saved["route"], saved["status"]), ("strategy_draft", "completed"))
        self.assertEqual(saved["departments"], ["strategy"])
        self.assertEqual(set(saved["result"]), {"strategy_draft"})
        draft = saved["result"]["strategy_draft"]
        self.assertEqual((draft["draft_job_id"], draft["revision"], draft["status"]), (jid, 1, "clarify"))
        self.assertIn("美股", draft["markdown"])
        self.assertIn("5 分鐘 MACD", draft["markdown"])
        self.assertNotIn("BTC", draft["markdown"])
        user, reply = self.c.list_messages(self.cid)
        self.assertEqual(user["content"], self.draft["question"])
        self.assertEqual((reply["agent"], reply["artifact"], reply["can_confirm"]), ("A3", draft, False))
        self.assertEqual(self.c.department_results("strategy")[0]["library_draft_id"], jid)
        other = self.revise(route="a3", request_id="revision-2", question="只做三買，保留 5 分鐘背馳")
        second = self.c.get_job(other)["result"]["strategy_draft"]
        self.assertEqual((second["revision"], second["previous_draft_id"], second["visual_source_job_id"]),
                         (2, jid, "source"))
        self.assertFalse(self.c.run_once())

    def test_paid_turn_uses_only_saved_text_and_smallest_budget_once(self):
        research_budget.set_task_limit(2, self.c.db_path.parent)
        self.draft["options"].update(allow_paid=True, max_usd=1.5)
        self.draft["question"] += "，本題預算 US$1"
        response = dict(status="completed", model="gpt-6.2-sol", service_tier="default",
                        usage=dict(input_tokens=100, output_tokens=20), output=[
                            dict(role="assistant", content=[dict(type="output_text",
                                text=json.dumps(dict(draft="美股三買在回踩後確認。")))])])
        with patch("early_winter.workbench.chat._send_json", return_value=response) as send:
            jid = self.revise()
            self.assertEqual(self.revise(), jid)
            send.assert_called_once()
        saved = self.c.get_job(jid)
        self.assertTrue(saved["options"]["visual_revision_cloud"])
        self.assertEqual((saved["options"]["task_budget_usd"], saved["options"]["max_usd"]), (1., 1.))
        self.assertGreater(saved["research_budget"]["charged_upper_usd"], 0.)
        self.assertEqual(set(saved["result"]), {"strategy_draft"})
        self.assertNotIn("example.pptx", send.call_args.args[1]["input"])
        with self.c._db() as db:
            self.assertNotIn(_KEY, "\n".join(db.iterdump()))

    def test_zero_budget_or_local_request_does_not_forward_key(self):
        for seq, (question, cap) in enumerate((("改用美股", 0), ("我想改用美股，不要付費", 1),
                                               ("改用美股，只用本機", 1))):
            options = dict(self.draft["options"], allow_paid=True, max_usd=cap)
            with self.subTest(question), patch.object(visual_strategy, "prepare", wraps=visual_strategy.prepare) as generate:
                jid = self.revise(request_id=str(seq), question=question, options=options)
                self.assertIsNone(generate.call_args.args[2])
                self.assertFalse(self.c.get_job(jid)["options"]["allow_paid"])

    def test_invalid_scope_and_busy_conversation_never_prepare(self):
        with patch.object(visual_strategy, "prepare") as generate:
            for change in (dict(route="execution"), dict(question="分析美股新聞"), dict(question="改用美股並下單"),
                           dict(conversation_id="other"), dict(question="改用美股 " + _KEY),
                           *(dict(options={k: v}) for k, v in (
                               ("allow_paid", 1), ("visual_revision_cloud", True), ("max_usd", -1),
                               ("continue_result_id", "absent"), ("confirm_draft_id", "prior")))):
                with self.subTest(change), self.assertRaises(ValueError):
                    self.revise(**change)
            with self.c._db(write=True) as db:
                db.execute("UPDATE jobs SET status='queued' WHERE id='source'")
            with self.assertRaisesRegex(ValueError, "其他工作"):
                self.revise()
            generate.assert_not_called()
        self.assertEqual(self.c.list_messages(self.cid), [])

    def test_failure_is_terminal_redacted_and_not_replayed(self):
        with patch.object(visual_strategy, "prepare", side_effect=RuntimeError(_KEY)) as generate:
            for _ in range(2):
                with self.assertRaises(ValueError) as err:
                    self.revise()
                self.assertNotIn(_KEY, str(err.exception))
            generate.assert_called_once()
        failed = self.c.list_jobs(self.cid)[0]
        self.assertEqual(failed["status"], "failed")
        self.assertFalse(failed["result"])
        self.assertEqual(len(self.c.list_messages(self.cid)), 2)
        self.assertFalse(self.c.run_once())
        with self.c._db() as db:
            self.assertNotIn(_KEY, "\n".join(db.iterdump()))

    def test_never_publish_an_executable_draft(self):
        prepare = visual_strategy.prepare
        def executable(*args):
            return dict(prepare(*args), status="ready", spec={"symbol": "XLE"})
        with patch.object(visual_strategy, "prepare", side_effect=executable), self.assertRaises(ValueError):
            self.revise()
        failed = self.c.list_jobs(self.cid)[0]
        self.assertEqual(failed["status"], "failed")
        self.assertFalse(failed["result"])
        self.assertFalse(self.c.run_once())
