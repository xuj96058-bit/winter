import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import announcement_analysis as analysis
from winter_agents.a1 import _digest


class AnnouncementAnalysisTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sources = [
            {"symbol": symbol, "id": "N-" + symbol, "title": symbol + " 公告", "date": "2026-10-30",
             "url": "https://example.org/" + symbol, "excerpt": excerpt}
            for symbol, excerpt in (("AMD", "下一季營收指引較本季增長 12%。"), ("NVDA", "下一季營收指引較本季增長 8%。"))]
        self.task = {"job_id": "job-1", "data_root": Path(self.tmp.name), "question": "比較公告",
                     "comparison_symbols": ["AMD", "NVDA"], "news_handoff": {"sources": self.sources},
                     "as_of": "2026-10-31", "options": {"allow_paid": False}}

    def run_report(self):
        return analysis.run_report(self.task, lambda _: None)

    def test_sequential_guidance_and_revision_are_distinct(self):
        self.task["question"] = "以營收指引上修為訊號，觀察公告後 10 個交易日。"
        report = self.run_report()
        self.assertIn("4 個百分點", report["summary"])
        self.assertIn("待核對前次指引", report["hypothesis"]["signal"])
        self.assertIn("10", report["hypothesis"]["exit"])
        self.assertEqual(report["evidence"], self.sources)
        self.assertEqual(report["revision_id"], _digest({k:v for k,v in report.items() if k not in ("revision_id", "id")}))
        self.assertEqual(self.run_report(), report)

    def test_mixed_amounts_and_tolerances_never_become_a_growth_spread(self):
        self.task["options"]["output_language"] = "en"
        self.sources[1]["excerpt_kind"] = "source_summary"
        self.sources[0]["excerpt"] = ("Revenue was $9 billion and the company expects gross margin of 55%. "
                                      "Previous revenue guidance of $12 billion was withdrawn in May. "
                                      "Cost of revenue is expected to be $2 billion. "
                                      "For its next fiscal quarter, AMD expects revenue to be approximately $17 billion, "
                                      "plus or minus 3%, with sequential growth of approximately 27%.")
        self.sources[1]["title"] = "NVDA outlook for the next quarter"
        self.sources[1]["excerpt"] = "Revenue is expected to be $130.0 billion, plus or minus 3%."
        result = self.run_report()
        self.assertEqual(result["evidence"][1]["excerpt_kind"], "source_summary")
        self.assertIn("Source summary", result["markdown"])
        self.assertIn("NVDA [N-NVDA] relies on the saved source summary", result["summary"])
        self.assertIn("each issuer's next fiscal quarter", result["summary"])
        lines = result["summary"].splitlines()
        self.assertIn("AMD [N-AMD] · approximately $17 billion · plus or minus 3% · sequential growth 27%", lines)
        self.assertIn("NVDA [N-NVDA] · $130.0 billion · plus or minus 3%", lines)
        self.assertNotIn("$9 billion", result["summary"])
        self.assertNotIn("$12 billion", result["summary"])
        self.assertNotIn("$2 billion", result["summary"])
        self.assertNotIn("55%", result["summary"])
        self.assertNotIn("percentage points", result["summary"])
        self.assertIn("Proposed test", result["markdown"])
        self.assertEqual(result["hypothesis"]["evidence_ids"], ["N-AMD", "N-NVDA"])

    def test_uncertain_forecast_quotes_the_sentence_and_asks_for_its_basis(self):
        self.task.update(question="Compare revenue guidance")
        self.task["options"]["output_language"] = "en"
        self.sources[0]["excerpt"] = "For Q1 AMD expects revenue of HK$13 billion to HK$15 billion."
        self.sources[1]["excerpt"] = "Net revenue was $9 billion and NVIDIA expects gross margin of 70%."
        report = self.run_report()
        self.assertIsNone(report["hypothesis"])
        for row in self.sources:
            self.assertIn(f'{row["symbol"]} [{row["id"]}] · “{row["excerpt"]}”', report["summary"])
        self.assertIn("needs verification", report["summary"])
        self.assertNotIn("percentage points", report["summary"])
        self.assertIn("fiscal period", report["clarification"])

    def test_interrupted_review_preserves_reservation_without_a_second_call(self):
        from early_winter.workbench.research_api import Budget
        self.task.update(research_api_key="synthetic-connection")
        self.task["options"].update(allow_paid=True, max_usd=0.30)
        run = Path(self.tmp.name) / "announcement_reviews" / _digest(self.task["job_id"])
        budget = Budget(run / "budget.json", max_usd=0.30, max_requests=1, timeout_seconds=180)
        budget.reserve({"model":"gpt-6.1-sol","service_tier":"default","max_output_tokens":100}, "interrupted")
        original = budget.summary()
        with patch.object(analysis, "_review", side_effect=AssertionError("duplicate model call")):
            report = self.run_report()
            self.assertEqual(report["analysis_method"], "local_fallback")
            self.assertEqual(report["review_error"], "interrupted_review_recovered_locally")
            self.assertEqual(report["cost"], original)
            self.assertEqual(report["cost"]["unknown_requests"], 1)
            self.assertIn("4 個百分點", report["summary"])
            self.assertEqual(self.run_report(), report)
            self.assertEqual(budget.summary(), original)
            result_path = run / "result.json"
            saved = json.loads(result_path.read_text(encoding="utf-8"))
            saved["report"]["summary"] = "modified"
            result_path.write_text(json.dumps(saved), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.run_report()
            self.task["job_id"] = "interrupted-no-ledger"
            run.with_name(_digest(self.task["job_id"])).mkdir()
            ceiling = self.run_report()["cost"]
            self.assertEqual(ceiling["estimated_upper_usd"], 0.30)
            self.assertEqual(ceiling["recovery_basis"], "authorization_ceiling")

    def test_missing_guidance_asks_for_specific_company_metric_and_period(self):
        self.sources[1]["excerpt"] = "NVDA reported revenue of $60 billion. It suspended guidance."
        report = self.run_report()
        self.assertIsNone(report["hypothesis"])
        self.assertIn("NVDA", report["clarification"])
        self.assertIn("財報期間", report["clarification"])
        self.assertEqual(report["analysis_method"], "local")

    def test_model_receives_both_passages_once_and_keeps_the_spending_cap(self):
        self.task.update(research_api_key="synthetic-connection")
        self.task["options"].update(allow_paid=True, max_usd=0.30, research_model="gpt-6.2-sol")
        self.sources[0]["excerpt"] = "The board authorized a $5 billion share repurchase."
        self.sources[1]["excerpt"] = "The board authorized a $3 billion share repurchase."
        result = {"rows": [{"symbol": s["symbol"], "evidence_id": s["id"], "quote": s["excerpt"]} for s in self.sources],
                  "comparison": "兩家公司均披露董事會批准回購，但授權金額不同 [N-AMD] [N-NVDA]。",
                  "hypothesis": {"method":"disclosure_event_study", "symbol":"AMD", "evidence_ids":["N-AMD","N-NVDA"],
                                 "signal":"以公告董事會回購授權作為事件。", "entry":"公告後的下一交易日開市。",
                                 "exit":"第五個交易日收市。"}, "clarification":None}
        response_tier = "default"
        def transport(endpoint, payload, headers):
            self.assertEqual(payload["model"], "gpt-6.2-sol")
            self.assertEqual(json.loads(payload["input"][1]["content"])["sources"], self.sources)
            return {"id":"resp_example","status":"completed","model":"gpt-6.2-sol","service_tier":response_tier,"output":[
                {"type":"message","role":"assistant","content":[{"type":"output_text","text":json.dumps(result)}]}],
                "usage":{"input_tokens":100,"output_tokens":100}}
        target = "early_winter.investment_agent_model.post_responses_stream"
        with patch(target, side_effect=transport) as send:
            report = self.run_report()
            self.assertEqual(report["analysis_method"], "model")
            self.assertEqual(report["hypothesis"]["signal"], result["hypothesis"]["signal"])
            self.assertEqual(report["cost"]["requests"], 1)
            self.assertLess(report["cost"]["estimated_upper_usd"], 0.30)
            self.assertEqual(self.run_report(), report)
            send.assert_called_once()
            self.task["job_id"] = "job-wrong-citation"
            result["rows"][1]["evidence_id"] = "N-OTHER"
            self.assertEqual(self.run_report()["analysis_method"], "local_fallback")
            self.task["job_id"] = "job-over-budget"
            self.task["options"]["max_usd"] = 0.00001
            self.assertEqual(self.run_report()["analysis_method"], "local_fallback")
            self.assertEqual(send.call_count, 2)
            self.task["options"]["max_usd"] = 0.30
            self.task["job_id"] = "job-ask"
            for s, rate in zip(self.sources, (12, 8)):
                s["excerpt"] = f"下一季營收指引較本季增長 {rate}%。"
            result.update(rows=[{"symbol":s["symbol"], "evidence_id":s["id"], "quote":s["excerpt"]} for s in self.sources],
                          comparison="兩家公司未列明指引涵蓋的財報口徑 [N-AMD] [N-NVDA]。",
                          hypothesis=None, clarification="兩家公告是否採用相同財報口徑？請提供各自的指引口徑說明。")
            withheld = self.run_report()
            self.assertEqual(withheld["analysis_method"], "model")
            self.assertIsNone(withheld["hypothesis"])
            self.assertEqual(withheld["clarification"], result["clarification"])
            self.task["job_id"] = "job-tariff-conflict"
            response_tier = "priority"
            conflict = self.run_report()
            self.assertEqual(conflict["analysis_method"], "local_fallback")
            self.assertEqual(conflict["review_error"], "response_service_tier_mismatch")
