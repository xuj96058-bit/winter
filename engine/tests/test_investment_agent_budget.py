"""Offline full-loop checks using the real conservative USD reservation gate."""
import json
from pathlib import Path
import tempfile
import unittest

from early_winter.investment_agent import InvestmentResearchTools, run_investment_research, fit_model_messages
from early_winter.investment_agent_model import ResponsesInvestmentAgentModel, InvestmentAgentModelError
from early_winter.workbench.research_api import Budget


STAMP = "2026-11-15T01:00:00+00:00"
FUTURE = "2099-01-01T00:00:00+00:00"


class FixtureYahoo:
    def call(self, tool, args):
        return {"status": "ok", "captured_at": STAMP,
            "data": {"symbol": args.get("symbol"), "longBusinessSummary": "Electrical equipment producer.",
                     "forwardPE": 20, "lastPrice": 100, "currency": "USD", "quoteType": "EQUITY"}}


def memory(query, **kwargs):
    return {"status": "ok", "receipts": [], "memories": [{"id": "K575", "role": "methods",
        "title": "Demand and earnings", "text": "Check demand against earnings and cash flow. Do not infer profits from demand alone.",
        "revision": 1}]}


class InvestmentBudgetLoopTests(unittest.TestCase):
    def _prepared(self, root, records):
        retrieve = lambda *args, **kwargs: {"status": "ok", "memories": records, "receipts": []}
        runtime = InvestmentResearchTools(yahoo=FixtureYahoo(), knowledge_db=None,
            records_dir=root, memory_search=retrieve)
        runtime.execute("query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"NVT"}'})
        runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
        return runtime

    def _no_opportunity(self, memory_id):
        return {"summary": "No supported entry identified.", "scope": "One company", "horizon": "1 to 6 months",
            "recommendations": [], "no_opportunity_reason": "Available company data does not establish an entry.",
            "evidence_ids": ["E1"], "applied_skills": [{"skill_id": skill, "finding": "Checked available evidence.",
                "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
            "memory_application": {"memory_ids": [memory_id], "finding": "Checked demand against earnings."}}

    def test_dropped_semantic_counterexample_blocks_final_delivery(self):
        class MemoryCapacity:
            def prepare_request(self, *, messages, **kwargs):
                rows = json.loads(messages[1]["content"])["memory"]["memories"]
                if len(json.dumps(rows).encode()) > 650:
                    raise InvestmentAgentModelError("context_limit")
                return {}
        with tempfile.TemporaryDirectory() as folder:
            runtime = self._prepared(Path(folder), [
                {"id": "Ksupport", "role": "methods", "text": "Earnings demand requires verification.", "revision": 1},
                {"id": "Kcounter", "role": "counterexamples", "text": "z" * 12000,
                 "revision": 1, "retrieval_match": {"semantic_score": .7}}])
            fitted = fit_model_messages(MemoryCapacity(), runtime.messages("earnings demand", [], steps_left=2, tools_left=2),
                runtime.definitions(), runtime=runtime)
            state = json.loads(fitted[1]["content"])
            self.assertEqual(runtime.delivered_memory_ids, {"Ksupport"})
            self.assertIn("Kcounter", state["context_capacity"]["deferred_required_memory_ids"])
            with self.assertRaisesRegex(ValueError, "selected_caveats"):
                runtime.validate_conclusion(self._no_opportunity("Ksupport"))

    def test_same_memory_id_cannot_hide_a_truncated_explicit_detail_span(self):
        class MemoryCapacity:
            def prepare_request(self, *, messages, **kwargs):
                rows = json.loads(messages[1]["content"])["memory"]["memories"]
                if len(json.dumps(rows).encode()) > 400:
                    raise InvestmentAgentModelError("context_limit")
                return {}
        with tempfile.TemporaryDirectory() as folder:
            full = "Earnings demand must be checked against reported margins. " * 40
            runtime = self._prepared(Path(folder), [{"id": "Ksupport", "role": "methods", "text": full, "revision": 1}])
            runtime.execute("read_memory", {"memory_id": "Ksupport", "offset": 0, "max_chars": 900})
            runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
            fit_model_messages(MemoryCapacity(), runtime.messages("earnings demand", [], steps_left=2, tools_left=2),
                runtime.definitions(), runtime=runtime)
            self.assertEqual(runtime.delivered_memory_ids, {"Ksupport"})
            start, end = runtime.delivered_memory_spans["Ksupport"]
            self.assertLess(end - start, 900)
            with self.assertRaisesRegex(ValueError, "selected_caveats"):
                runtime.validate_conclusion(self._no_opportunity("Ksupport"))

    def test_one_dollar_ledger_switches_to_delivery_before_step_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            root, calls = Path(folder), []
            budget = Budget(root / "budget.json", max_usd=1.0)

            def transport(url, payload, headers):
                state = json.loads(payload["input"][1]["content"])
                names = {d["name"] for d in payload["tools"]}
                index = len(calls)
                calls.append({"phase": state["phase"], "names": names, "state": state})
                if names == {"submit_conclusion", "finish_incomplete"}:
                    name = "submit_conclusion"
                    args = {"summary": "Wait for evidence that demand converts to earnings.", "scope": "One electrical equipment candidate",
                        "horizon": "1 to 6 months", "no_opportunity_reason": "", "evidence_ids": ["E1"],
                        "recommendations": [{"rank": 1, "direction": "Electrical equipment", "instrument": "NVT", "action": "wait",
                            "reason": "Business exposure is supported; earnings conversion remains unverified.",
                            "comparison": "No broader ranking is claimed.", "key_evidence": ["E1"],
                            "counterargument": "Demand may not reach margins.", "invalidation": "Reported margins decline.",
                            "entry_condition": "Next report confirms margin and earnings growth.", "review_at": FUTURE}],
                        "applied_skills": [{"skill_id": skill, "finding": "Earnings confirmation is still required.",
                            "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
                        "memory_application": {"memory_ids": ["K575"], "finding": "Demand alone does not prove profits."}}
                elif index == 1:
                    name = "update_candidates"
                    args = {"candidates": [{"direction": "Electrical equipment", "instrument": "NVT",
                        "thesis": "Demand may improve earnings.", "counterargument": "Margins may weaken.",
                        "missing": ["Next earnings report"], "evidence_ids": ["E1"]}]}
                else:
                    name = "query_yahoo"
                    args = {"tool": "get_company_info", "arguments_json": json.dumps({"symbol": "NVT" if index == 0 else "PEER" + str(index)})}
                return {"id": "resp_budget_" + str(index), "status": "completed",
                    "output": [{"type": "function_call", "call_id": "call_budget_" + str(index),
                        "name": name, "arguments": json.dumps(args)}],
                    "usage": {"input_tokens": 20000, "output_tokens": 2000}}

            model = ResponsesInvestmentAgentModel("offline-budget-test", budget, root / "requests", transport=transport)
            result = run_investment_research("Find investment directions", model=model, yahoo=FixtureYahoo(),
                records_dir=root / "run", memory_search=memory, max_steps=20)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(calls[-1]["phase"], "conclusion")
            self.assertLess(len(calls), 17)  # USD, not the last-three-step rule, triggered delivery.
            self.assertLessEqual(budget.summary()["estimated_upper_usd"], 1.0)
            self.assertEqual(budget.summary()["unknown_requests"], 0)
            self.assertTrue(calls[-1]["state"]["candidates"])
            receipts = [json.loads(path.read_text(encoding="utf-8")) for path in (root / "requests").glob("*.json")]
            self.assertTrue(all(row["status"] == "completed" for row in receipts))

    def test_progress_survives_replay_compaction_without_private_checkpoint_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = InvestmentResearchTools(yahoo=FixtureYahoo(), knowledge_db=None,
                records_dir=root, memory_search=memory)
            runtime.execute("query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"NVT"}'})
            runtime.execute("update_candidates", {"candidates": [{"direction": "Electrical equipment", "instrument": "NVT",
                "thesis": "Revenue can grow.", "counterargument": "Margins may decline.",
                "missing": ["Cash conversion"], "evidence_ids": ["E1"]}]})
            runtime.execute("calculate_comparison", {"left_id": "E1", "left_path": "lastPrice",
                "right_id": "E1", "right_path": "forwardPE", "operation": "ratio", "basis": "Arithmetic fixture"})
            rounds = [[{"role": "assistant", "content": "OLD_PRIVATE_BODY"}],
                      [{"role": "assistant", "content": "LATEST_INTERACTION"}]]
            messages = runtime.messages("Research", rounds, steps_left=5, tools_left=10)
            state = json.loads(messages[1]["content"])
            self.assertNotIn("OLD_PRIVATE_BODY", json.dumps(messages))
            self.assertIn("LATEST_INTERACTION", json.dumps(messages))
            self.assertEqual(state["candidates"][0]["counterargument"], "Margins may decline.")
            self.assertEqual(state["research_state"]["open_questions"], ["Cash conversion"])
            self.assertEqual(state["research_state"]["calculations"][0]["value"], 5)
            runtime.checkpoint(3)
            checkpoint = (root / "progress.json").read_text(encoding="utf-8")
            self.assertNotIn(memory("")["memories"][0]["text"], checkpoint)
            self.assertNotIn("OLD_PRIVATE_BODY", checkpoint)
            self.assertEqual(json.loads(checkpoint)["candidates"][0]["evidence_ids"], ["E1"])


if __name__ == "__main__":
    unittest.main()
