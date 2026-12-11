import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from winter_agents import a1, report_strategy
from winter_agents.coordinator import Coordinator, _project_artifact


CONVERT = "把這個投資想法變成一個可以回測的策略"


class ReportStrategyRoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="winter-report-to-strategy-")
        self.addCleanup(tmp.cleanup)
        self.legacy = Mock(return_value={"summary": "Saved hypothesis ran"})
        self.c = Coordinator(tmp.name, start_worker=False, a1_runner=self.report, a3_runner=self.legacy)
        self.addCleanup(self.c.close)
        self.chat = self.c.create_conversation()["id"]

    @staticmethod
    def report(task, progress):
        symbol = task["question"]
        result = {"type": "report", "symbol": symbol, "title": "Research on " + symbol,
                  "summary": symbol + " margins need to improve.", "as_of": task["as_of"],
                  "evidence_ids": ["E1"], "evidence": [{"id": "E1", "title": "Filing", "raw": "private input"},
                                                       {"id": "E2", "title": "Uncited source"}]}
        result["revision_id"] = a1._digest(result)
        result["id"] = "A1-" + result["revision_id"][:20]
        return result

    def finish(self, job):
        self.assertTrue(self.c.run_once())
        completed = self.c.get_job(job["id"])
        self.assertEqual(completed["status"], "completed", completed["error"])
        return completed

    def research(self, symbol="NVDA", cutoff="2025-10-22"):
        return self.finish(self.c.submit(self.chat, symbol, route="a1", as_of=cutoff,
                                        options={"research_mode": "archive", "allow_paid": False}))

    @staticmethod
    def draft(job, previous, **kwargs):
        return {"type": "strategy_draft", "summary": "Draft", "status": "ready", "spec": {"symbol": "NVDA"},
                "as_of": job["as_of"], "revision": job["routing"]["revision"], "draft_job_id": job["id"],
                "report_context": job.get("report_context"), "report_basis": "price_trend"}

    def submit(self, question, **kwargs):
        return self.c.submit(self.chat, question, **kwargs)

    def test_source_bound_through_clarification_confirmation_and_trace(self):
        report = self.research(cutoff="2025-10-22T14:00:00-04:00")
        with patch("winter_agents.strategy_drafts.prepare", side_effect=self.draft) as prepare, \
             patch("winter_agents.custom_backtest.run_custom_backtest", return_value={"summary": "Run"}) as run:
            draft = self.finish(self.submit(CONVERT))
            source = draft["result"]["strategy_draft"]["report_context"]
            self.assertEqual((source["job_id"], source["revision_id"], source["as_of"], source["symbol"]),
                             (report["id"], report["result"]["a1"]["revision_id"], report["as_of"], "NVDA"))
            self.assertEqual(source["evidence"], [{"id": "E1", "title": "Filing"}])
            self.assertEqual(draft["as_of"], "2025-10-21")
            self.assertIn("margins", source["thesis"])
            edit = self.finish(self.submit("改為每日觀察"))
            self.assertEqual(edit["report_job_id"], report["id"])
            self.assertEqual(edit["result"]["strategy_draft"]["report_context"], source)
            self.assertEqual(prepare.call_count, 2)
            run.assert_not_called()
            confirmed = self.finish(self.submit("確認回測"))
            self.assertEqual(run.call_args.kwargs["source_report"], source)
            self.assertEqual(run.call_args.kwargs["report_basis"], "price_trend")
            with self.c._db() as db:
                trace = [json.loads(row[0]) for row in db.execute(
                    "SELECT body FROM envelopes WHERE trace_id=?", (confirmed["trace_id"],))]
            request = next(msg for msg in trace if msg["type"] == "request")
            self.assertEqual(request["payload"]["report_job_id"], report["id"])
            self.assertEqual(request["payload"]["report_revision_id"], source["revision_id"])
            self.assertNotIn("margins", str(request["payload"]))

    def test_explicit_historical_report_and_unrelated_turns(self):
        original = self.research()
        self.research("COST")
        self.finish(self.submit("你好", route="chat"))
        with self.assertRaisesRegex(ValueError, "研報"):
            self.submit(CONVERT)
        with self.assertRaisesRegex(ValueError, "早於"):
            self.submit(CONVERT, as_of="2024-01-01", options={"report_job_id": original["id"]})
        other = self.c.create_conversation()["id"]
        with self.assertRaisesRegex(ValueError, "研報"):
            self.c.submit(other, CONVERT, options={"report_job_id": original["id"]})
        with self.assertRaises(ValueError):
            self.submit(CONVERT, options={"report_context": {"symbol": "NVDA"}})
        pinned = self.submit("Turn this investment idea into a backtestable strategy",
                             options={"report_job_id": original["id"]})
        self.assertEqual(pinned["route"], "strategy_draft")
        self.assertEqual(pinned["routing"]["report_revision_id"], original["result"]["a1"]["revision_id"])
        # Even when another job is submitted before the worker picks this up,
        # source choice is immutable, and the worker uses the selected report.
        self.submit("TSLA", route="a1", options={"research_mode": "archive"})
        with patch("winter_agents.strategy_drafts.prepare", side_effect=self.draft):
            self.assertEqual(self.finish(pinned)["result"]["strategy_draft"]["report_context"]["symbol"], "NVDA")

    def test_legacy_orphan_recovery_and_lookup_reference(self):
        original = self.research("COST")
        # Reproduce one persisted old generic draft in an existing conversation.
        with patch("winter_agents.report_strategy.conversion", return_value=False), \
             patch("winter_agents.strategy_drafts.prepare", side_effect=self.draft):
            orphan = self.finish(self.submit(CONVERT))
        self.assertFalse(orphan["report_job_id"])
        recovered = self.submit(CONVERT)
        self.assertEqual(recovered["report_job_id"], original["id"])
        self.assertIsNone(recovered["routing"]["previous_draft_id"])
        self.chat = self.c.create_conversation()["id"]
        with patch("winter_agents.strategy_drafts.prepare", side_effect=self.draft):
            self.finish(recovered)
        ref = self.research()
        lookup = self.finish(self.submit("用了哪些來源？"))
        self.assertEqual(lookup["routing"]["reference_job_id"], ref["id"])
        self.assertEqual(self.submit(CONVERT)["report_job_id"], ref["id"])

    def test_report_integrity_rechecked_after_submit_and_before_running(self):
        report = self.research()
        draft = self.submit(CONVERT)
        raw = report["result"]
        raw["a1"]["summary"] = "Changed after review"
        with self.c._db(write=True) as db:
            db.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(raw), report["id"]))
        with patch("winter_agents.strategy_drafts.prepare") as prepare:
            self.assertTrue(self.c.run_once())
            self.assertEqual(self.c.get_job(draft["id"])["status"], "failed")
            prepare.assert_not_called()

    def test_direct_hypothesis_and_independent_reader_rules_keep_their_routes(self):
        report = self.research()
        direct = self.finish(self.submit("把剛才的價格假設回測。"))
        self.assertEqual(direct["route"], "a3")
        self.assertEqual(direct["report_job_id"], report["id"])
        self.legacy.assert_called_once()
        reader = self.submit("NVDA 雙均線(5,20)，金叉買入，死叉賣出")
        self.assertEqual(reader["route"], "strategy_draft")
        self.assertIsNone(reader["report_job_id"])

    def test_native_projection_withdraws_previous_derived_message(self):
        source = {"native_run_id": "withdrawn", "revision_id": "a" * 64, "as_of": "2025-10-22"}
        artifact = {"type": "strategy_draft", "report_context": source, "summary": "Previously accessible thesis"}
        with patch("winter_agents.native_research.project_native_artifact",
                   return_value={"status": "incomplete", "summary": "Sources changed"}):
            self.assertEqual(_project_artifact(artifact), {"type": "source_unavailable", "status": "incomplete",
                             "summary": "Sources changed", "markdown": "Sources changed"})

    def test_native_report_uses_public_timestamp_and_pairs_conditions_by_instrument(self):
        revision = "a" * 64
        reference = {"type": "report", "id": "A1-" + revision[:20], "revision_id": revision, "source_mode": "investment_research",
                     "as_of": "2025-10-22", "status": "completed", "native_run_id": "run", "title": "Equities"}
        raw = self.c._runners["a1"]
        self.c._runners["a1"] = lambda task, progress: reference
        self.addCleanup(self.c._runners.update, a1=raw)
        first = {"instrument": "NVDA", "action": "enter", "direction": "short-term bullish", "entry_condition": "A",
                 "reason": "Use 5% of the portfolio.", "invalidation": "B"}
        second = {"instrument": "MSFT", "action": "add", "direction": "bullish", "entry_condition": "C", "invalidation": "D"}
        public = dict(reference, as_of="2025-10-22T15:50:00-04:00", summary="Both names", recommendations=[first])
        with patch("winter_agents.native_research.project_native_artifact", return_value=public), \
             patch("winter_agents.strategy_drafts.prepare", side_effect=self.draft):
            origin = self.research()
            single = self.finish(self.submit(CONVERT))
            self.assertEqual(single["as_of"], "2025-10-21")
            source = single["result"]["strategy_draft"]["report_context"]
            self.assertEqual(source["symbol"], "NVDA")
            self.assertEqual(source["trade_conditions"], {"entry": "A", "exit": "B"})
            self.assertIn("5% of the portfolio", source["ideas"][0]["size_instruction"])
            public["recommendations"].append(second)
            multi = self.finish(self.submit(CONVERT, options={"report_job_id": origin["id"]}))
            source = multi["result"]["strategy_draft"]["report_context"]
            self.assertFalse(source["symbol"])
            self.assertNotIn("trade_conditions", source)
            self.assertEqual([(i["symbol"], i["entry"], i["exit"], i["long_compatible"]) for i in source["ideas"]],
                             [("NVDA", "A", "B", True), ("MSFT", "C", "D", False)])

    def test_conversion_wording(self):
        for question in (CONVERT, "依此研報擬定策略", "依剛才的分析寫成規則", "Draft a strategy from this report"):
            self.assertTrue(report_strategy.conversion(question), question)
        for question in ("把剛才的價格假設回測。", "幫我把自己的買賣條件寫成策略", "Backtest the saved report"):
            self.assertFalse(report_strategy.conversion(question), question)
