import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from winter_agents import assistant_research, research_budget
from winter_agents.coordinator import Coordinator


class TopicSources:
    def __init__(self):
        self.visible = True
        self.calls = []

    def department_references(self, question, cutoff, *, historical, conversation_id):
        self.calls.append((question, cutoff, historical, conversation_id))
        return [dict(id="doc-1", title="Local notebook", origin="task_document", version="one", locator="p. 4",
                     excerpt="Private observation from the authorized page.", date="2025-11-01")] if self.visible else []

    def read_department_reference(self, row, *, conversation_id):
        return dict(row, excerpt="Private observation from the authorized page.") if self.visible else None

    def search(self, query, cutoff, *, historical):
        return []


class AssistantResearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.sources = TopicSources()
        self.c = Coordinator(tmp.name, start_worker=False, workbench_sources=self.sources)
        self.addCleanup(self.c.close)
        self.cid = self.c.create_conversation()["id"]
        research_budget.set_task_limit(0, self.root)

    def run_job(self, text, **kwargs):
        options = dict(autonomous_research=True, **kwargs.pop("options", {}))
        job = self.c.submit(self.cid, text, options=options, **kwargs)
        self.assertTrue(self.c.run_once())
        job = self.c.get_job(job["id"])
        self.assertEqual(job["status"], "completed", job.get("error"))
        return job

    def test_historical_research_runs_signed_backtest_and_independent_review(self):
        from tests.strategy_prices import strategy_prices
        self.enterContext(strategy_prices())
        with patch("winter_agents.coordinator._environment_connection", side_effect=AssertionError("no external model")):
            job = self.run_job("XLE 雙均線(5,20)，金叉買入，死叉賣出", as_of="2026-10-16")
        result = job["result"]
        self.assertEqual(set(result), {"strategy_draft", "a3", "risk"})
        self.assertEqual(result["a3"]["rule_source"], "assistant_historical_draft")
        self.assertEqual(result["risk"]["status"], "consistent")
        self.assertFalse(result["risk"]["execution_authorized"])
        self.assertEqual(job["research_budget"]["charged_upper_usd"], 0)
        with self.c._db() as db:
            raw = json.loads(db.execute("SELECT result FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
            self.assertNotIn("department_references", raw["a3"])
            self.assertFalse(db.execute("SELECT * FROM strategy_confirmations").fetchall())
        self.assertEqual(len(result["a3"]["department_references"]), 1)
        self.assertTrue(all(call[2] for call in self.sources.calls))
        self.assertEqual(self.c.workflow.snapshot()["versions"][0]["job_id"], job["id"])

    def test_attachment_quotes_are_reread_on_display_and_remain_local(self):
        self.c._runners["a1"] = Mock(return_value=dict(type="report", summary="Research summary", evidence=[]))
        job = self.run_job("研究 XLE", route="a1", as_of="2025-11-16")
        self.assertIn("Private observation", job["result"]["a1"]["markdown"])
        self.assertEqual(job["result"]["a1"]["department_references"][0]["usage"], "cited")
        with self.c._db() as db:
            self.assertNotIn("Private observation", "\n".join(db.iterdump()))
        self.sources.visible = False
        self.assertFalse(self.c.get_job(job["id"])["result"]["a1"]["department_references"])
        self.assertNotIn("Private observation", str(self.c.list_messages(self.cid)))

    def test_department_followup_on_saved_metrics_keeps_selected_answer(self):
        self.c._runners["a3"] = Mock(return_value=dict(type="backtest", id="A3-test", symbol="XLE",
            metrics=dict(return_pct=5.5, max_drawdown_pct=1.25, trade_count=6)))
        backtest = self.run_job("回測 XLE 相對 SPY 的十日動能", route="a3", options=dict(allow_paid=False))
        metrics = self.run_job("上次策略回測的最大回撤是多少？", route="chat",
                               options=dict(continue_result_id=backtest["id"]))
        self.assertIn("1.25%", metrics["result"]["chat"])
        repeated = self.run_job("再列出這個結果", options=dict(continue_result_id=metrics["id"]))
        self.assertEqual(repeated["result"]["chat"]["markdown"], metrics["result"]["chat"])
        third = self.run_job("結果如何？", options=dict(continue_result_id=repeated["id"]))
        self.assertEqual(third["result"]["chat"]["markdown"], metrics["result"]["chat"])
        self.assertIn(third["id"], [r["id"] for r in self.c.department_results("strategy")])
        self.assertNotIn(third["id"], [r["id"] for r in self.c.department_results("research")])
        with self.c._db() as db:
            raw = json.loads(db.execute("SELECT result FROM jobs WHERE id=?", (third["id"],)).fetchone()[0])
        self.assertEqual(raw["chat"]["answer_job_id"], metrics["id"])
        self.assertNotIn("1.25%", str(raw))

    def test_pinned_standalone_comparison_rechecks_source_visibility(self):
        dispatch = dict(source="rule", intent="scenario_lookup", comparison_id="QC-study")
        answer = dict(type="qlib_comparison", summary="First comparison", markdown="First comparison",
                      comparison_id="QC-study", required_task_sources=["doc-1"])
        with patch("winter_agents.scenario_dialog.dispatch", return_value=dispatch), \
             patch.object(self.c.workflow, "get_scenario_comparison", return_value={"id":"QC-study"}), \
             patch("winter_agents.scenario_dialog.artifact", return_value=answer):
            original = self.run_job("show saved scenario QC-study", route="chat")
        ref = dict(id="doc-1", version="one", locator="p.4", origin="task_document", title="Local notebook",
                   usage="cited", department="strategy", purpose="local_source_excerpt")
        with self.c._db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO stage_notes VALUES (?,?,?)",
                       (original["id"], "chat", json.dumps({"department_references":[ref]})))
        result = self.run_job("再列出這個結果", options=dict(continue_result_id=original["id"]))
        self.assertIn("First comparison", result["result"]["chat"]["markdown"])
        self.assertIn("Private observation", result["result"]["chat"]["markdown"])
        cited = self.run_job("引用了哪些來源？", options=dict(continue_result_id=result["id"]), route="chat")
        self.assertIn("Local notebook", cited["result"]["chat"]["markdown"])
        self.sources.visible = False
        for job in (original, result, cited):
            public = self.c.get_job(job["id"])["result"]["chat"]
            self.assertEqual(public["type"], "source_unavailable")
            self.assertNotIn("Private observation", str(public))
        self.assertNotIn("Private observation", str(self.c.list_messages(self.cid)))

    def test_anchor_pins_old_subject_and_rejects_cross_topic(self):
        runner = Mock(return_value=dict(type="report", summary="Study", evidence=[]))
        self.c._runners["a1"] = runner
        first = self.run_job("研究 MSFT", route="a1", as_of="2025-11-16")
        self.run_job("研究 AAPL", route="a1", as_of="2025-11-16")
        self.run_job("再分析一下它的前景", route="a1", options=dict(continue_result_id=first["id"]))
        self.assertEqual(runner.call_args.args[0]["prior_research_question"], "研究 MSFT")
        with self.assertRaises(ValueError):
            self.c.submit(self.c.create_conversation()["id"], "再研究", options=dict(autonomous_research=True, continue_result_id=first["id"]))

    def test_budget_shared_and_interrupted_stage_cannot_be_replayed(self):
        research_budget.set_task_limit(0.7, self.root)
        self.assertEqual(research_budget.task_limit(self.root), 0.7)
        job = self.c.submit(self.cid, "研究 XLE", route="a1", options=dict(autonomous_research=True, max_usd=5))
        self.assertEqual(job["options"]["task_budget_usd"], 0.7)
        with self.c._db(write=True) as db:
            self.assertEqual(research_budget.reserve(db, job, "a1"), 0.7)
            self.assertIsNone(research_budget.reserve(db, job, "a1"))
            self.assertEqual(research_budget.reserve(db, job, "strategy_draft"), 0)
            db.execute("UPDATE research_stage_budget SET charged=0.5 WHERE job_id=? AND stage='a1'", (job["id"],))
            self.assertAlmostEqual(research_budget.reserve(db, job, "followup"), 0.2)
        self.assertEqual(self.c.get_job(job["id"])["research_budget"]["remaining_usd"], 0)

    def test_spoken_budget_and_paid_opt_out(self):
        research_budget.set_task_limit(.45, self.root)
        self.assertEqual(research_budget.requested_limit("研究台積電，0 美元"), 0)
        self.assertIsNone(research_budget.requested_limit("債券估值，面值100美元"))
        runner = Mock(return_value=dict(type="report", summary="Local", evidence=[]))
        self.c._runners["a1"] = runner
        closed = self.run_job("研究一下台積電，研究預算 US$0.10", route="a1", options=dict(allow_paid=False),
                              research_api_key="unused-test-key")
        self.assertEqual(closed["research_budget"]["limit_usd"], .10)
        opts = runner.call_args.args[0]["options"]
        self.assertEqual((opts["allow_paid"], opts["research_mode"]), (False, "archive"))
        self.assertNotIn("research_api_key", runner.call_args.args[0])
        zero = self.run_job("研究一下台積電，0 美元", route="a1")
        self.assertEqual(zero["research_budget"]["limit_usd"], 0)
        capped = self.c.submit(self.cid,"研究一下台積電，研究預算 US$10", options=dict(autonomous_research=True), route="a1")
        self.assertEqual(capped["research_budget"]["limit_usd"], .45)

    def test_weekly_writer_shares_native_cap_with_no_real_provider(self):
        research_budget.set_task_limit(.45, self.root)
        self.c._runners["a1"] = Mock(return_value=dict(type="report", summary="Fixture", evidence=[],
                                                        costs=dict(estimated_upper_usd=.08)))
        week = self.run_job("請幫我撰寫 AI 週報，研究預算 US$0.10", research_api_key="ephemeral-test-only",
                            options={"allow_paid": True})
        self.assertEqual(self.c._runners["a1"].call_args.args[0]["options"]["research_mode"], "weekly_research")
        self.assertEqual(week["research_budget"]["charged_upper_usd"], .08)
        self.assertAlmostEqual(week["research_budget"]["remaining_usd"], .02)

    def test_calculator_used_via_main_assistant(self):
        job = self.run_job("債券估值，面值100，票息5%，到期收益率4%，5年，半年付息。")
        self.assertEqual(job["departments"], ["risk"])
        self.assertEqual(job["result"]["risk"]["tool"], "bond")
        self.assertEqual(job["result"]["risk"]["status"], "completed")
        self.assertIn("department_calculation", {s["origin"] for s in job["result"]["risk"]["department_references"]})

    def test_costco_acceptance_runs_dated_offline_evidence_and_obeys_cap(self):
        tool = {"explicit_tool": "costco_acceptance"}
        zero = self.run_job("執行 Costco 公告融合驗收", options=tool)
        stage = zero["result"]["a1"]
        self.assertEqual((stage["type"], stage["status"], len(stage["rounds"])), ("costco_acceptance", "partial", 2))
        self.assertEqual([len(r["evidence_ids"]) for r in stage["rounds"]], [1,2])
        first = self.run_job("查看 Costco 公告驗收", as_of="2024-09-20", options=tool)
        self.assertEqual(len(first["result"]["a1"]["rounds"]), 1)
        research_budget.set_task_limit(.000001, self.root)
        with patch("early_winter.workbench.chat._post_json", side_effect=AssertionError("budget must stop transport")) as transport:
            limited = self.run_job("執行 Costco 公告融合驗收", research_api_key="test-costco-key",
                                   options={**tool, "allow_paid": True})
        transport.assert_not_called()
        self.assertEqual(limited["research_budget"]["charged_upper_usd"], 0)
        self.assertEqual(limited["result"]["a1"]["status"], "partial")

    def test_qqq_example_compares_verified_costs_and_rechecks_drawdown(self):
        from tests.market_fixtures import qqq_archive
        self.enterContext(qqq_archive())
        first = self.run_job("我想研究 QQQ 弱訊號時留現金是否較好", options={"explicit_tool": "qqq_cash"})
        self.assertEqual(first["departments"], ["strategy", "risk"])
        self.assertEqual(first["result"]["risk"]["status"], "consistent")
        self.assertEqual(first["result"]["a3"]["status"], "completed")
        again = self.run_job("如果滑價加倍，想看兩年的結果",
                             options=dict(explicit_tool="qqq_cash", continue_result_id=first["id"]))
        self.assertEqual(again["result"]["a3"]["status"], "partial")
        self.assertIn("double_slippage_filtered", again["result"]["a3"]["strategies"])
        self.assertIn("不足兩年", again["result"]["a3"]["markdown"])

    def test_archive_lookup_reads_pinned_version_and_revokes(self):
        archive = dict(id="factor-61", revision="r1", title="Archived factor", detail={"metrics":{"max_drawdown_pct":7}},
                       summary="Older study", evidence=[])
        with patch("winter_agents.research_archives.read_archive", return_value=archive):
            job = self.run_job("這個結果的回撤是多少？", options=dict(continue_archive_id=archive["id"]))
            self.assertIn("7", job["result"]["chat"]["markdown"])
        with patch("winter_agents.research_archives.read_archive", return_value=None):
            self.assertNotIn("Older study", str(self.c.get_job(job["id"])))
