"""Regression tests for forgotten evidence and recurring setup/read loops."""
import json
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.investment_agent import InvestmentResearchTools, run_investment_research, fit_model_messages


STAMP = "2026-11-15T01:00:00+00:00"
FUTURE = "2099-01-01T00:00:00+00:00"


def memory(query, **kwargs):
    return {"status": "ok", "memories": [{"id": "K575", "role": "methods", "title": "Expectations",
        "text": "Check the difference between expectations and observed earnings.", "revision": 1}], "receipts": []}


class DiscoveryYahoo:
    """Small market/sector payloads like the complete previews in the failed run."""
    def __init__(self):
        self.calls = []

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "get_market":
            data = {"key": "US", "status": None, "count": 2, "indices": [
                {"symbol": "^GSPC", "regularMarketPrice": 5000, "regularMarketChangePercent": -0.4},
                {"symbol": "^IXIC", "regularMarketPrice": 18000, "regularMarketChangePercent": -0.9}]}
        elif tool == "get_sector":
            data = {"key": "technology", "name": "Technology", "index_symbol": "^YH311",
                "overview": {"description": "Technology companies"},
                "top_companies": [{"symbol": "NVDA", "name": "NVIDIA"}],
                "top_etfs": {"XLK": "Technology Select Sector"}, "top_mutual_funds": {},
                "industries": [{"key": "semiconductors", "name": "Semiconductors", "market weight": 0.34}]}
        elif tool == "get_quote":
            data = {"symbol": args["symbol"], "lastPrice": 100, "currency": "USD", "quoteType": "EQUITY"}
        else:
            data = {"symbol": args["symbol"], "longBusinessSummary": "Produces electronic components.",
                    "forwardPE": 18, "marketCap": 1000000000}
        return {"status": "ok", "data": data, "captured_at": STAMP,
                "source_url": "https://finance.yahoo.com/", "provider": "Yahoo Finance MCP"}


def call(name, arguments, index):
    return {"calls": [{"name": name, "arguments": arguments, "call_id": "progress_" + str(index)}]}


def query(tool, **arguments):
    return {"tool": tool, "arguments_json": json.dumps(arguments)}


class InvestmentAgentProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.yahoo = DiscoveryYahoo()

    def tearDown(self):
        self.tmp.cleanup()

    def runtime(self):
        runtime = InvestmentResearchTools(yahoo=self.yahoo, knowledge_db=None, records_dir=self.path, memory_search=memory)
        runtime.search_memory("investment directions")
        return runtime

    def state(self, runtime):
        return json.loads(runtime.messages("Find directions", [], steps_left=8, tools_left=20)[1]["content"])

    def test_open_question_begins_with_one_discovery_method_and_no_memory_search(self):
        memory_calls, inputs = [], []
        def memory_spy(query, **kwargs):
            memory_calls.append(query)
            return memory(query, **kwargs)
        def model(**kwargs):
            inputs.append(kwargs)
            return call("finish_incomplete", {"reason": "Stopped before beginning research."}, 0)
        result = run_investment_research("What investment directions are worth researching?", model=model,
            yahoo=self.yahoo, records_dir=self.path, memory_search=memory_spy)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(memory_calls, [])
        state = json.loads(inputs[0]["messages"][1]["content"])
        self.assertEqual(state["setup"]["skills_loaded"], ["idea-generation"])
        self.assertEqual(state["setup"]["memory_search_count"], 0)
        self.assertEqual(state["memory"].get("memories", []), [])
        instructions = inputs[0]["messages"][0]["content"]
        self.assertIn('"id":"idea-generation"', instructions)
        self.assertNotIn('"id":"market-news-analyst"', instructions)

    def test_market_orientation_does_not_activate_the_knowledge_database(self):
        memory_calls, inputs = [], []
        def memory_spy(query, **kwargs):
            memory_calls.append(query)
            return memory(query, **kwargs)
        def model(**kwargs):
            index = len(inputs)
            inputs.append(kwargs)
            if index == 0:
                return call("query_yahoo", query("get_market", key="US"), index)
            return call("finish_incomplete", {"reason": "Only the initial market orientation was requested."}, index)
        result = run_investment_research("Orient the research", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=memory_spy)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(memory_calls, [])
        self.assertEqual(json.loads(inputs[1]["messages"][1]["content"])["memory"].get("memories", []), [])

    def test_complete_small_market_and_sector_previews_remain_in_state(self):
        runtime = self.runtime()
        runtime.execute("query_yahoo", query("get_market", key="US"))
        runtime.execute("query_yahoo", query("get_sector", key="technology", limit=5))
        # Replay history can be absent/compacted; state still owns these facts.
        state = self.state(runtime)
        self.assertEqual(len(state["evidence_catalog"]), 2)
        for row in state["evidence_catalog"]:
            self.assertTrue(row["content_complete"])
            self.assertEqual(json.loads(row["content_excerpt"]), runtime.evidence[row["id"]]["data"])
            self.assertEqual(row["delivered_ranges"], [[0, row["total_chars"]]])
        self.assertIn("semiconductors", state["evidence_catalog"][1]["content_excerpt"])
        self.assertEqual(state["setup"]["memory_status"], "ok")
        self.assertTrue(state["setup"]["skills_loaded"])

    def test_overlapping_read_ranges_merge_and_record_complete_delivery(self):
        runtime = self.runtime()
        response = {"status": "ok", "data": {"text": "x" * 7100 + "FINAL_TAIL"}, "captured_at": STAMP}
        self.yahoo.call = lambda *args: response
        first = runtime.execute("query_yahoo", query("get_market", key="US"))
        total = first["total_chars"]
        self.assertGreater(total, 5000)
        tail = runtime.execute("read_evidence", {"evidence_id": "E1", "offset": 4500, "max_chars": 3000})
        self.assertIn("FINAL_TAIL", tail["content"])
        self.assertIsNone(tail["next_offset"])
        self.assertEqual(runtime.read_ranges["E1"], [[0, total]])
        # An overlapping repeat cannot invent more delivered content.
        runtime.execute("read_evidence", {"evidence_id": "E1", "offset": 4800, "max_chars": 2800})
        self.assertEqual(runtime.read_ranges["E1"], [[0, total]])

    def test_progress_ignores_rephrased_memory_queries_and_repeated_cached_evidence(self):
        runtime = self.runtime()
        runtime.execute("query_yahoo", query("get_market", key="US"))
        before = runtime.progress_fingerprint()
        runtime.search_memory("same research question in other words")
        self.assertEqual(runtime.progress_fingerprint(), before)
        runtime.execute("query_yahoo", query("get_market", key="US"))
        self.assertEqual(runtime.progress_fingerprint(), before)
        self.assertEqual(len(self.yahoo.calls), 1)
        runtime.execute("update_candidates", {"candidates": [{"direction": "Technology", "instrument": "NVDA",
            "thesis": "Check earnings revisions", "counterargument": "High expectations", "missing": ["valuation"],
            "evidence_ids": ["E1"]}]})
        self.assertNotEqual(runtime.progress_fingerprint(), before)

    def test_reloading_an_existing_subset_does_not_erase_relevant_methods(self):
        runtime = self.runtime()
        runtime.execute("load_skills", {"skill_ids": ["market-news-analyst"]})
        runtime.execute("query_yahoo", query("get_sector", key="technology", limit=5))
        self.assertIn("industry-map", runtime.skills)
        before = runtime.progress_fingerprint()
        runtime.execute("load_skills", {"skill_ids": ["idea-generation", "market-news-analyst"]})
        self.assertEqual(runtime.progress_fingerprint(), before)
        self.assertIn("industry-map", runtime.skills)
        runtime.execute("prepare_conclusion", {"memory_query": "sector comparison", "skill_ids": []})
        runtime.execute("load_skills", {"skill_ids": ["compare"]})
        self.assertTrue(runtime.conclusion_ready)
        self.assertIn("compare", runtime.skills)

    def test_nonconsecutive_setup_read_cycle_is_restricted_and_history_survives(self):
        observations = []
        sequence = [
            ("query_yahoo", query("get_market", key="US")),
            ("query_yahoo", query("get_sector", key="technology", limit=5)),
            ("search_memory", {"query": "technology opportunity evidence"}),
            ("load_skills", {"skill_ids": ["idea-generation", "industry-map"]}),
            ("search_memory", {"query": "technology opportunity evidence"}),
            ("read_evidence", {"evidence_id": "E1", "offset": 0, "max_chars": 6000}),
        ]
        def model(**kwargs):
            index = len(observations)
            observations.append((json.loads(kwargs["messages"][1]["content"]), {d["name"] for d in kwargs["tools"]}))
            if index < len(sequence):
                return call(*sequence[index], index)
            return call("finish_incomplete", {"reason": "Market summaries do not establish an investment entry."}, index)
        result = run_investment_research("Find directions", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=memory, max_steps=10)
        self.assertEqual(result["reason"], "Market summaries do not establish an investment entry.")
        state, tools = observations[-1]
        self.assertGreaterEqual(len(state["action_history"]), 6)
        self.assertIn("query_yahoo", json.dumps(state["action_history"]))
        self.assertFalse({"load_skills", "search_memory", "read_evidence"} & tools)
        self.assertIn("query_yahoo", tools)
        self.assertIn("semiconductors", json.dumps(state["evidence_catalog"]))
        self.assertEqual(len(self.yahoo.calls), 2)

    def test_closing_reserve_prepares_methods_and_keeps_a_turn_to_submit(self):
        tools_seen = []
        def model(**kwargs):
            index = len(tools_seen)
            tools_seen.append({d["name"] for d in kwargs["tools"]})
            if index == 0:
                return call("query_yahoo", query("get_quote", symbol="NVDA"), index)
            if index == 1:
                return call("query_yahoo", query("get_company_info", symbol="NVDA"), index)
            if index == 2:
                return call("update_candidates", {"candidates": [{"direction": "Semiconductors", "instrument": "NVDA",
                    "thesis": "Business exposure is relevant", "counterargument": "Earnings need corroboration",
                    "missing": ["next earnings"], "evidence_ids": ["E1", "E2"]}]}, index)
            return call("submit_conclusion", {"summary": "Prefer this candidate after the next earnings confirmation.",
                "scope": "NVDA only", "horizon": "1 to 6 months", "no_opportunity_reason": "", "evidence_ids": ["E1", "E2"],
                "recommendations": [{"rank": 1, "direction": "Semiconductors", "instrument": "NVDA", "action": "wait",
                    "reason": "Current business exposure fits the thesis.", "comparison": "No broader-market ranking is claimed.",
                    "key_evidence": ["E1", "E2"], "counterargument": "Growth may disappoint.",
                    "invalidation": "Next report shows falling revenue.", "entry_condition": "Next report confirms revenue growth.",
                    "review_at": FUTURE}],
                "applied_skills": [{"skill_id": skill, "finding": "The business basis is present but earnings confirmation remains.",
                    "evidence_ids": ["E2"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
                "memory_application": {"memory_ids": ["K575"], "finding": "Keep earnings expectations subject to confirmation."}}, index)
        result = run_investment_research("Research NVDA", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=memory, max_steps=6)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(tools_seen[3], {"submit_conclusion", "finish_incomplete"})
        self.assertLessEqual(len(tools_seen), 6)
        self.assertEqual(result["answer"]["recommendations"][0]["action"], "wait")

    def test_closing_without_substantive_evidence_cannot_force_a_recommendation(self):
        tools_seen = []
        def model(**kwargs):
            index = len(tools_seen)
            tools_seen.append({d["name"] for d in kwargs["tools"]})
            if index == 0:
                return call("query_yahoo", query("get_market", key="US"), index)
            return call("finish_incomplete", {"reason": "Only headline indices were obtained."}, index)
        result = run_investment_research("Find directions", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=memory, max_steps=4)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(tools_seen[-1], {"finish_incomplete"})
        self.assertIsNone(result["answer"])

    def test_persistent_evidence_and_replay_fit_the_actual_provider_envelope(self):
        from early_winter.investment_agent_model import ResponsesInvestmentAgentModel, MAX_REQUEST_BYTES
        runtime = self.runtime()
        self.yahoo.call = lambda tool, args: {"status": "ok", "captured_at": STAMP,
            "data": {"symbol": args["symbol"], "longBusinessSummary": "中" * 1200, "forwardPE": 18}}
        for index in range(12):
            runtime.execute("query_yahoo", query("get_company_info", symbol="SYM" + str(index)))
        runtime.execute("prepare_conclusion", {"memory_query": "investment comparison", "skill_ids": []})
        runtime.memory["memories"] = [{"id": "K" + str(index), "role": "methods", "title": "Method",
            "text": "方" * 1600, "revision": 1} for index in range(8)]
        rounds = [[{"type": "function_call", "name": "query_yahoo", "call_id": "sized_" + str(index),
                    "arguments": json.dumps(query("get_company_info", symbol="SYM" + str(index)))},
                   {"type": "function_call_output", "call_id": "sized_" + str(index),
                    "output": json.dumps({"preview": "x" * 5000})}] for index in range(16)]
        original = runtime.messages("Find directions", rounds, steps_left=4, tools_left=8)
        model = ResponsesInvestmentAgentModel("test-credential", None, self.path / "request-checks")
        fitted = fit_model_messages(model, original, runtime.definitions())
        self.assertLessEqual(len(fitted), len(original))
        self.assertEqual(len(original), 4)
        payload = model.prepare_request(messages=fitted, tools=runtime.definitions())
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), MAX_REQUEST_BYTES)
        catalog = json.loads(fitted[1]["content"])["evidence_catalog"]
        self.assertEqual(len(catalog), 12)
        self.assertLessEqual(sum(len(row["content_excerpt"].encode("utf-8")) for row in catalog), 16000)
        self.assertTrue(any(not row["content_complete"] for row in catalog))
        saved = json.loads((self.path / "evidence" / "E12.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["data"]["longBusinessSummary"], "中" * 1200)

    def test_concrete_analysis_keeps_all_relevant_full_memories_when_they_fit(self):
        memory_calls, inputs = [], []
        def memory_spy(query, **kwargs):
            memory_calls.append(query)
            return {"status": "ok", "memories": [{"id": "K" + str(index), "role": "methods",
                "title": "Earnings expectations " + str(index), "text": ("Evidence_%d_" % index) + "x" * 2000,
                "revision": 1} for index in range(8)], "receipts": []}
        def model(**kwargs):
            index = len(inputs)
            inputs.append(kwargs)
            if index == 0:
                return call("query_yahoo", query("get_company_info", symbol="NVDA"), index)
            return call("finish_incomplete", {"reason": "Stopped after one concrete analysis input."}, index)
        result = run_investment_research("Research earnings expectations", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=memory_spy)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(memory_calls), 1)
        self.assertIn("NVDA", memory_calls[0])
        first = json.loads(inputs[0]["messages"][1]["content"])
        active = json.loads(inputs[1]["messages"][1]["content"])
        self.assertEqual(first["memory"].get("memories", []), [])
        self.assertEqual(len(active["memory"]["memories"]), 8)
        self.assertTrue(all(len(row["text"]) > 800 for row in active["memory"]["memories"]))
        self.assertTrue(all(row["text"] == ("Evidence_%s_" % row["id"][1:]) + "x" * 2000
                            for row in active["memory"]["memories"]))
        self.assertEqual(len(active["memory_catalog"]), 8)
        self.assertTrue(all("text" not in row for row in active["memory_catalog"]))
        self.assertIn("company-valuation", active["setup"]["active_skills"])
        from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
        provider = ResponsesInvestmentAgentModel("test-credential", None, self.path / "fits-full-memories")
        provider.prepare_request(messages=inputs[1]["messages"], tools=inputs[1]["tools"])

    def test_explicit_memory_activation_accepts_more_than_three_full_memories(self):
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [
            {"id": "K" + str(index), "role": "methods", "title": "Method " + str(index),
             "text": ("MEMORY_%d_" % index) + "x" * 2500, "revision": 1}
            for index in range(8)], "receipts": []}
        runtime.search_memory("related methods")
        before = runtime.progress_fingerprint()
        for ids in ([], ["K0", "K0"], ["missing"]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                runtime.execute("activate_memory", {"memory_ids": ids})
            self.assertEqual(runtime.progress_fingerprint(), before)
        identifiers = ["K7", "K2", "K4", "K1"]
        result = runtime.execute("activate_memory", {"memory_ids": identifiers})
        self.assertEqual(result["memory_ids"], identifiers)
        self.assertNotIn("memories", result)
        active = self.state(runtime)["memory"]["memories"]
        self.assertEqual([row["id"] for row in active], identifiers)
        self.assertTrue(all(len(row["text"]) == 2509 for row in active))
        self.assertEqual(len(runtime.memory_pool["K7"]["text"]), 2509)

    def test_more_than_four_requested_procedures_remain_active_with_room(self):
        runtime = self.runtime()
        requested = ["market-news-analyst", "industry-map", "company-valuation", "etf-analysis", "stock-liquidity", "estimate-analysis"]
        runtime.execute("load_skills", {"skill_ids": requested})
        messages = runtime.messages("Research", [], steps_left=10, tools_left=20)
        state = json.loads(messages[1]["content"])
        active, loaded = set(state["setup"]["active_skills"]), set(state["setup"]["skills_loaded"])
        self.assertTrue(set(requested).issubset(active))
        self.assertTrue(active.issubset(loaded))
        for skill in requested:
            self.assertIn(skill, runtime.skill_library)
            self.assertIn('"id":"' + skill + '"', messages[0]["content"])
        from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
        provider = ResponsesInvestmentAgentModel("test-credential", None, self.path / "fits-requested-skills")
        provider.prepare_request(messages=messages, tools=runtime.definitions())

    def test_reading_a_memory_page_preserves_other_active_memories(self):
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [
            {"id": "K" + str(index), "role": "methods", "title": "Method " + str(index),
             "text": "START_" + "x" * 1600 + "TAIL_" + str(index), "revision": 1}
            for index in range(6)], "receipts": []}
        runtime.search_memory("method")
        runtime.execute("activate_memory", {"memory_ids": ["K0", "K1", "K2", "K3", "K4"]})
        runtime.execute("read_memory", {"memory_id": "K5", "offset": 1500, "max_chars": 300})
        active = self.state(runtime)["memory"]["memories"]
        self.assertEqual({row["id"] for row in active}, {"K0", "K1", "K2", "K3", "K4", "K5"})
        self.assertIn("TAIL_5", next(row["text"] for row in active if row["id"] == "K5"))

    def test_final_preparation_drops_unrelated_prior_procedures(self):
        runtime = self.runtime()
        with self.assertRaises(ValueError):
            runtime.execute("load_skills", {"skill_ids": ["buffett-investment-framework"]})
        runtime.execute("load_skills", {"skill_ids": ["stock-correlation", "stock-liquidity"]})
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        runtime.execute("update_candidates", {"candidates": [{"direction": "Semiconductors", "instrument": "NVDA",
            "thesis": "Earnings revisions", "counterargument": "High expectations", "missing": [], "evidence_ids": ["E1"]}]})
        runtime.execute("prepare_conclusion", {"memory_query": "earnings comparison", "skill_ids": []})
        self.assertTrue(runtime.conclusion_ready)
        self.assertIn("stock-correlation", runtime.skill_library)
        self.assertNotIn("stock-correlation", runtime.skills)
        self.assertNotIn("buffett-investment-framework", runtime.skills)
        self.assertNotIn("stock-liquidity", runtime.skills)
        self.assertTrue({"compare", "scenario-analyzer", "company-valuation"}.issubset(runtime.skills))

    def test_archived_only_memory_cannot_be_claimed_as_active_final_analysis(self):
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [
            {"id": "K0", "role": "methods", "title": "Current", "text": "Current earnings method", "revision": 1},
            {"id": "K7", "role": "methods", "title": "Archived", "text": "Another method", "revision": 1}], "receipts": []}
        runtime.search_memory("broad candidate methods")
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [
            {"id": "K0", "role": "methods", "title": "Current", "text": "Current earnings method", "revision": 1}], "receipts": []}
        runtime.execute("prepare_conclusion", {"memory_query": "final judgment", "skill_ids": []})
        self.assertTrue(runtime.conclusion_ready)
        args = {"summary": "No supported choice in this narrow scope.", "scope": "One candidate", "horizon": "1 to 6 months",
            "recommendations": [], "no_opportunity_reason": "Current supporting facts do not meet the stated conditions.",
            "evidence_ids": ["E1"], "applied_skills": [{"skill_id": skill, "finding": "Checked available economic evidence.",
                "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
            "memory_application": {"memory_ids": ["K7"], "finding": "Claimed an inactive archived method."}}
        self.assertIn("K7", runtime.memory_pool)
        with self.assertRaisesRegex(ValueError, "retrieved_memory"):
            runtime.validate_conclusion(args)

    def test_revoked_memory_cannot_be_activated_or_read_from_the_pool(self):
        runtime = self.runtime()
        before = runtime.progress_fingerprint()
        requests = [("activate_memory", {"memory_ids": ["K575"]}),
                    ("read_memory", {"memory_id": "K575", "offset": 0, "max_chars": 200})]
        with patch("early_winter.investment_agent._receipts_valid", return_value=False):
            for name, arguments in requests:
                with self.subTest(tool=name), self.assertRaisesRegex(ValueError, "memory_source_changed"):
                    runtime.execute(name, arguments)
                self.assertEqual(runtime.progress_fingerprint(), before)

    def test_memory_tail_survives_final_preparation_without_being_persisted(self):
        marker = "CRITICAL_MEMORY_TAIL_DO_NOT_PERSIST"
        captured, choices = [], []
        def detailed_memory(query, **kwargs):
            return {"status": "ok", "memories": [{"id": "K9", "role": "counterexamples", "title": "Earnings caveat",
                "text": "x" * 1500 + marker + "y" * 600, "revision": 1}], "receipts": []}
        def model(**kwargs):
            index = len(choices)
            state = json.loads(kwargs["messages"][1]["content"])
            captured.append(state)
            choices.append(index)
            if index == 0:
                return call("query_yahoo", query("get_company_info", symbol="NVDA"), index)
            if index == 1:
                return call("read_memory", {"memory_id": "K9", "offset": 1500, "max_chars": 500}, index)
            if index == 2:
                return call("prepare_conclusion", {"memory_query": "earnings caveat", "skill_ids": []}, index)
            return call("submit_conclusion", {"summary": "Wait for the next earnings confirmation.", "scope": "NVDA",
                "horizon": "1 to 6 months", "no_opportunity_reason": "", "evidence_ids": ["E1"],
                "recommendations": [{"rank": 1, "direction": "Semiconductors", "instrument": "NVDA", "action": "wait",
                    "reason": "The economic basis needs earnings confirmation.", "comparison": "Only this candidate was reviewed.",
                    "key_evidence": ["E1"], "counterargument": "Earnings may weaken.", "invalidation": "Reported revenue falls.",
                    "entry_condition": "The next report confirms revenue growth.", "review_at": FUTURE}],
                "applied_skills": [{"skill_id": skill, "finding": "Evidence supports further conditional review.",
                    "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
                "memory_application": {"memory_ids": ["K9"], "finding": "The recalled caveat requires earnings confirmation."}}, index)
        result = run_investment_research("Research earnings", model=model, yahoo=self.yahoo,
            records_dir=self.path, memory_search=detailed_memory, max_steps=10)
        self.assertEqual(result["status"], "completed")
        selected = next(row for row in captured[-1]["memory"]["memories"] if row["id"] == "K9")
        self.assertEqual(selected["offset"], 1500)
        self.assertIn(marker, selected["text"])
        self.assertLessEqual(len(selected["text"]), 500)
        for saved in self.path.rglob("*.json"):
            self.assertNotIn(marker, saved.read_text(encoding="utf-8"), str(saved))

    def test_changed_memory_revision_drops_a_previously_selected_tail(self):
        runtime = self.runtime()
        current = {"id": "K9", "role": "methods", "title": "Earnings", "text": "x" * 1500 + "OLD_TAIL", "revision": 1}
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [dict(current)], "receipts": []}
        runtime.search_memory("earnings")
        runtime.execute("read_memory", {"memory_id": "K9", "offset": 1500, "max_chars": 300})
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        current.update(text="Updated earnings method", revision=2)
        runtime.execute("prepare_conclusion", {"memory_query": "earnings", "skill_ids": []})
        selected = next(row for row in self.state(runtime)["memory"]["memories"] if row["id"] == "K9")
        self.assertEqual(selected["revision"], 2)
        self.assertNotIn("OLD_TAIL", selected["text"])
        self.assertEqual(selected["text"], "Updated earnings method")

    def test_actual_overflow_filters_unicode_context_without_mutating_the_memory_pool(self):
        from early_winter.investment_agent_model import (
            ResponsesInvestmentAgentModel, InvestmentAgentModelError, MAX_REQUEST_BYTES)
        records = [
            {"id": "Kbig", "role": "methods", "title": "Earnings demand method",
             "text": "earnings demand " + "證據" * 50000, "revision": 1},
            {"id": "Kcounter", "role": "counterexamples", "title": "Earnings demand counterexample",
             "text": "earnings demand can fall: " + "反證" * 2000, "revision": 1},
            {"id": "Kpin", "role": "methods", "title": "Earnings demand detail",
             "text": "earnings demand " + "細節" * 4000 + "PINNED_TAIL", "revision": 1}]
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": deepcopy(records), "receipts": []}
        runtime.search_memory("earnings demand")
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        runtime.execute("read_memory", {"memory_id": "Kpin", "offset": len(records[2]["text"]) - 200, "max_chars": 300})
        runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
        # A formerly retrieved record may remain archived, but cannot be claimed
        # as part of the current model's delivered final analysis.
        runtime.memory_pool["Karchive"] = {"id": "Karchive", "role": "methods", "title": "Old unrelated method",
                                            "text": "Historical unrelated content", "revision": 1}
        original_pool, original_selected = deepcopy(runtime.memory_pool), deepcopy(runtime.memory)
        messages = runtime.messages("earnings demand", [], steps_left=3, tools_left=5)
        definitions = runtime.definitions()
        provider = ResponsesInvestmentAgentModel("test-credential", None, self.path / "overflow-check")
        with self.assertRaises(InvestmentAgentModelError) as oversized:
            provider.prepare_request(messages=messages, tools=definitions)
        self.assertEqual(oversized.exception.code, "context_limit")
        fitted = fit_model_messages(provider, messages, definitions, runtime=runtime)
        payload = provider.prepare_request(messages=fitted, tools=definitions)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), MAX_REQUEST_BYTES)
        state = json.loads(fitted[1]["content"])
        delivered = {row["id"]: row for row in state["memory"]["memories"]}
        self.assertTrue({"Kcounter", "Kpin"}.issubset(delivered))
        self.assertEqual(delivered["Kpin"]["text"], records[2]["text"][-200:])
        self.assertEqual(delivered["Kpin"]["offset"], len(records[2]["text"]) - 200)
        self.assertEqual(delivered["Kpin"]["total_chars"], len(records[2]["text"]))
        self.assertTrue(all(row["revision"] == 1 for row in delivered.values()))
        self.assertEqual(runtime.delivered_memory_ids, set(delivered))
        self.assertTrue({"compare", "scenario-analyzer", "catalyst-calendar", "thesis-tracker", "company-valuation"}
                        .issubset(runtime.delivered_skill_ids))
        self.assertEqual(state["evidence_catalog"][0]["id"], "E1")
        self.assertIn("forwardPE", state["evidence_catalog"][0]["content_excerpt"])
        self.assertEqual(runtime.memory_pool, original_pool)
        self.assertEqual(runtime.memory, original_selected)
        args = {"summary": "No acceptable timing within this reviewed scope.", "scope": "NVDA", "horizon": "1 to 6 months",
            "recommendations": [], "no_opportunity_reason": "Current evidence does not meet the stated earnings condition.",
            "evidence_ids": ["E1"], "applied_skills": [{"skill_id": skill, "finding": "Checked present economic evidence.",
                "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
            "memory_application": {"memory_ids": ["Kcounter"], "finding": "Applied the delivered counterexample."}}
        self.assertEqual(runtime.validate_conclusion(args)["status"], "completed")
        args["memory_application"]["memory_ids"] = ["Karchive"]
        with self.assertRaisesRegex(ValueError, "retrieved_memory"):
            runtime.validate_conclusion(args)

    def test_escaped_memory_overflow_uses_the_real_outer_request_size(self):
        from early_winter.investment_agent_model import (
            ResponsesInvestmentAgentModel, InvestmentAgentModelError, MAX_REQUEST_BYTES)
        escaped_text = "earnings demand " + (chr(92) + chr(34)) * 3000
        records = [{"id": "Kescape" + str(index), "role": "methods", "title": "Earnings demand evidence",
                    "text": escaped_text, "revision": 1} for index in range(8)]
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": deepcopy(records), "receipts": []}
        runtime.search_memory("earnings demand")
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
        original_pool, original_selected = deepcopy(runtime.memory_pool), deepcopy(runtime.memory)
        messages = runtime.messages("earnings demand", [], steps_left=3, tools_left=5)
        self.assertLess(len(messages[1]["content"]), MAX_REQUEST_BYTES)
        provider = ResponsesInvestmentAgentModel("test-credential", None, self.path / "escaped-overflow-check")
        definitions = runtime.definitions()
        with self.assertRaises(InvestmentAgentModelError) as oversized:
            provider.prepare_request(messages=messages, tools=definitions)
        self.assertEqual(oversized.exception.code, "context_limit")
        fitted = fit_model_messages(provider, messages, definitions, runtime=runtime)
        payload = provider.prepare_request(messages=fitted, tools=definitions)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), MAX_REQUEST_BYTES)
        delivered = json.loads(fitted[1]["content"])["memory"]["memories"]
        self.assertTrue(delivered)
        self.assertTrue(all("earnings demand" in row["text"] for row in delivered))
        self.assertEqual(runtime.delivered_memory_ids, {row["id"] for row in delivered})
        self.assertEqual(runtime.memory_pool, original_pool)
        self.assertEqual(runtime.memory, original_selected)

    def test_deferred_giant_memory_can_be_paged_before_concluding(self):
        from early_winter.investment_agent_model import ResponsesInvestmentAgentModel, MAX_REQUEST_BYTES
        giant = {"id": "Kgiant", "role": "methods", "title": "Earnings demand method",
                 "text": "earnings demand " + "unbroken" * 20000, "revision": 1}
        runtime = self.runtime()
        runtime.memory_search = lambda *args, **kwargs: {"status": "ok", "memories": [deepcopy(giant)], "receipts": []}
        runtime.search_memory("earnings demand")
        runtime.execute("query_yahoo", query("get_company_info", symbol="NVDA"))
        runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
        original_pool = deepcopy(runtime.memory_pool)
        provider = ResponsesInvestmentAgentModel("test-credential", None, self.path / "deferred-page-check")
        messages = runtime.messages("earnings demand", [], steps_left=5, tools_left=8)
        fitted = fit_model_messages(provider, messages, runtime.definitions(), runtime=runtime)
        payload = provider.prepare_request(messages=fitted, tools=runtime.definitions())
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), MAX_REQUEST_BYTES)
        state = json.loads(fitted[1]["content"])
        self.assertEqual(state["memory"]["memories"], [])
        self.assertIn("Kgiant", state["context_capacity"]["deferred_memory_ids"])
        self.assertTrue(any(row["id"] == "Kgiant" and not row["active"] for row in state["memory_catalog"]))
        self.assertEqual(runtime.delivered_memory_ids, set())
        args = {"summary": "No acceptable timing in the reviewed scope.", "scope": "NVDA", "horizon": "1 to 6 months",
            "recommendations": [], "no_opportunity_reason": "The earnings condition has not been established.",
            "evidence_ids": ["E1"], "applied_skills": [{"skill_id": skill, "finding": "Checked current economic evidence.",
                "evidence_ids": ["E1"]} for skill in ("compare", "scenario-analyzer", "company-valuation")],
            "memory_application": {"memory_ids": [], "finding": "No memory was delivered yet."}}
        # An optional method too large for this turn does not erase a supported
        # market judgment. Claiming to have used its undelivered text still fails.
        self.assertEqual(runtime.validate_conclusion(args)["status"], "completed")
        args["memory_application"]["memory_ids"] = ["Kgiant"]
        with self.assertRaisesRegex(ValueError, "retrieved_memory"):
            runtime.validate_conclusion(args)
        runtime.execute("read_memory", {"memory_id": "Kgiant", "offset": 0, "max_chars": 500})
        runtime.execute("prepare_conclusion", {"memory_query": "earnings demand", "skill_ids": []})
        paged = fit_model_messages(provider,
            runtime.messages("earnings demand", [], steps_left=3, tools_left=5), runtime.definitions(), runtime=runtime)
        provider.prepare_request(messages=paged, tools=runtime.definitions())
        delivered = json.loads(paged[1]["content"])["memory"]["memories"]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["id"], "Kgiant")
        self.assertEqual(delivered[0]["text"], giant["text"][:500])
        self.assertEqual(delivered[0]["offset"], 0)
        self.assertEqual(delivered[0]["total_chars"], len(giant["text"]))
        self.assertEqual(runtime.delivered_memory_ids, {"Kgiant"})
        args["memory_application"] = {"memory_ids": ["Kgiant"], "finding": "Applied the explicitly read relevant page."}
        self.assertEqual(runtime.validate_conclusion(args)["status"], "completed")
        self.assertEqual(runtime.memory_pool, original_pool)


if __name__ == "__main__":
    unittest.main()
