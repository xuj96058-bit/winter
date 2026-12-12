import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from tests import test_announcement_workflow as workflow_fixtures
from winter_agents import a1
from winter_agents.coordinator import Coordinator


class ComparisonAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.ui = workflow_fixtures.AnnouncementWorkflowTests()
        self.ui.setUp()
        self.addCleanup(self.ui.doCleanups)
        class HistoricalDate(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 11, tzinfo=timezone.utc)
        with patch("early_winter_news.journal.datetime", HistoricalDate):
            self.ui.publish_guidance("NVDA", 8)
            self.ui.publish_guidance("AMD", 12)
        self.tasks = []
        self.charges = []
        self.ui.co._runners["a1"] = self.report

    def report(self, task, progress):
        self.tasks.append((task["as_of"], task["options"], bool(task.get("research_api_key"))))
        report = {"type":"report", "status":"completed", "source_mode":"announcement_comparison",
                  "as_of":task["as_of"], "summary":"Test comparison.", "analysis_method":"local",
                  "clarification":"Which guidance metric?", "hypothesis":None}
        if self.charges and task.get("research_api_key"):
            report.update(analysis_method="model", cost=self.charges.pop(0))
        report["revision_id"] = a1._digest(report)
        report["id"] = "A1-" + report["revision_id"][:20]
        return report

    def turn(self, text, options, **kwargs):
        job = self.ui.co.submit(self.ui.cid, text, options=options, research_api_key="fixture-session", **kwargs)
        self.assertTrue(self.ui.co.run_once())
        result = self.ui.co.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result["error"])
        return result

    def test_historical_clarification_cannot_widen_date_model_or_cloud_access(self):
        first = self.turn("比較兩家公司的最新公告，有可測的假設就幫我寫成策略草稿。",
                          {"research_model":"gpt-6.2-sol", "max_usd":0.27}, as_of="2026-11-13")
        self.assertEqual(first["options"]["research_mode"], "archive")
        resumed = self.turn("NVDA 和 AMD", {"research_model":"gpt-6.1-sol", "allow_paid":True, "max_usd":3},
                            as_of="2026-11-20")
        self.assertEqual(resumed["as_of"], "2026-11-13")
        cutoff, options, connected = self.tasks[0]
        self.assertEqual((cutoff, options["research_mode"], options["research_model"], options["max_usd"]),
                         ("2026-11-13", "archive", "gpt-6.2-sol", 0.27))
        self.assertFalse(options["allow_paid"])
        self.assertFalse(connected)
        self.ui.forbidden.assert_not_called()

    def test_multiple_paid_turns_share_original_and_lowered_case_limit(self):
        self.charges = [{"unknown_requests":0, "estimated_upper_usd":0.4},
                        {"unknown_requests":0, "estimated_upper_usd":0.15}]
        self.turn(self.ui.prompt, {"research_model":"gpt-6.2-sol", "max_usd":0.9, "allow_paid":True})
        self.turn("按營收增長比較", {"research_model":"gpt-6.1-sol", "max_usd":0.7, "allow_paid":True})
        third = self.turn("按營收增長比較", {"max_usd":3, "allow_paid":True})
        self.assertEqual([t[1]["max_usd"] for t in self.tasks], [0.9, 0.3, 0.15])
        self.assertEqual([t[1]["research_model"] for t in self.tasks], ["gpt-6.2-sol"] * 3)
        self.assertTrue(all(t[2] for t in self.tasks))
        self.assertEqual(third["routing"]["comparison_budget_spent"], 0.55)

    def test_disabled_exhausted_and_unsettled_charges_cannot_restart_cloud_on_resume(self):
        for enabled, charge in [(False, None), (True, {"estimated_upper_usd":0.8, "unknown_requests":0}),
                                (True, {"estimated_upper_usd":0.2, "unknown_requests":1})]:
            with self.subTest(enabled=enabled, charge=charge):
                self.ui.cid = self.ui.co.create_conversation()["id"]
                self.charges = [charge] if charge else []
                self.turn(self.ui.prompt, {"allow_paid":enabled, "max_usd":0.8})
                self.turn("補充營收指引", {"allow_paid":True, "max_usd":3})
                _, options, connected = self.tasks[-1]
                self.assertFalse(connected)
                self.assertFalse(options["allow_paid"])
                self.ui.forbidden.assert_not_called()

    def test_unused_budget_and_session_key_do_not_authorize_the_next_turn(self):
        self.charges = [{"unknown_requests":0, "estimated_upper_usd":0.1}]
        self.turn(self.ui.prompt, {"allow_paid":True, "max_usd":0.9})
        self.assertTrue(self.tasks[-1][2])
        second = self.turn("按營收增長比較", {"max_usd":0.9})
        self.assertEqual(second["routing"]["comparison_budget_spent"], 0.1)
        self.assertFalse(self.tasks[-1][1]["allow_paid"])
        self.assertFalse(self.tasks[-1][2])
        self.ui.forbidden.assert_not_called()

    def test_queue_replay_restores_a_session_connection_once_before_dispatch(self):
        original = self.ui.co
        opts = {"research_model":"gpt-6.2-sol", "max_usd":0.27, "allow_paid":True}
        def submit(co, token):
            return co.submit(self.ui.cid, self.ui.prompt, options=opts, request_id="stable-queued", research_api_key=token)
        job = submit(original, "old-session-fixture")
        original.close()
        restarted = Coordinator(original.data_root, start_worker=False, a1_runner=self.report, news_journal=self.ui.journal)
        self.addCleanup(restarted.close)
        self.assertNotIn(job["id"], restarted._research_keys)
        self.assertEqual(submit(restarted, "new-session-fixture")["id"], job["id"])
        self.assertEqual(submit(restarted, "duplicate-fixture")["id"], job["id"])
        self.assertEqual(restarted._research_keys[job["id"]], "new-session-fixture")
        self.assertTrue(restarted.run_once())
        self.assertEqual([(task[1]["max_usd"], task[2]) for task in self.tasks], [(0.27, True)])
        replay = submit(restarted, "later-fixture")
        self.assertEqual(replay["status"], "completed")
        self.assertFalse(restarted.run_once())
        self.assertNotIn(job["id"], restarted._research_keys)
        self.assertNotIn("session-fixture", str(restarted.get_job(job["id"])))

    def test_replay_ignores_keys_after_dispatch_and_for_disabled_research(self):
        for paid, dispatched in ((True, True), (False, False)):
            with self.subTest(paid=paid, dispatched=dispatched):
                cid = self.ui.co.create_conversation()["id"]
                args = {"options":{"allow_paid":paid, "max_usd":0.27}, "request_id":"existing"}
                job = self.ui.co.submit(cid, self.ui.prompt, **args)
                if dispatched:
                    with self.ui.co._db(write=True) as db:
                        self.ui.co._event(db, job["id"], "A1", "dispatched", "Fixture dispatch.")
                duplicate = self.ui.co.submit(cid, self.ui.prompt, research_api_key="fixture", **args)
                self.assertEqual(duplicate["id"], job["id"])
                self.assertNotIn(job["id"], self.ui.co._research_keys)
