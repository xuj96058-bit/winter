"""Offline evidence-flow checks, not claims about live model answer quality."""
import copy
import json
import socket
import unittest
from unittest.mock import patch

from early_winter_news.analysis_errors import ModelResponseError
from early_winter_news.event_analysis import (
    _current_sources, analyze_event, parse_event_brief, prepare_method_context,
)
from early_winter_news.event_store import EventStore


def method_context(memory_id=123, *, fingerprint="a" * 64):
    return {"snapshot": {"version": 2, "fingerprint": fingerprint,
                         "sources": [{"id": "book-a"}],
                         "memories": [{"id": memory_id, "revision": 1}]},
            "methods": [{"id": f"K{memory_id}", "memory_id": memory_id,
                         "title": "Earnings quality", "source_ids": ["book-a"],
                         "source_titles": ["Analyst methods"],
                         "source_excerpt": "PRIVATE_METHOD_EXCERPT: compare earnings and operating cash flow.",
                         "understanding": {"summary": "Cash conversion matters.",
                                           "conditions": "Use comparable reporting periods.",
                                           "limitations": "Working capital can vary seasonally.",
                                           "research_use": "Check whether profit converts to cash."}}]}


def statement(text, ids=None):
    return {"text": text, "source_ids": ["S1"] if ids is None else ids}


def article():
    return {"id": "cash-quality-news", "title": "Earnings and operating cash flow",
            "content": "Earnings increased while operating cash flow declined. Receivables rose.",
            "content_scope": "provided_text", "source_type": "manual"}


def brief(method_id="K123"):
    result = {"headline": "Cash conversion needs examination",
              "summary": statement("Rising earnings coexist with weaker operating cash flow."),
              "facts": [statement("Operating cash flow declined and receivables rose.")],
              "new_information": statement("The company reports weaker operating cash flow."),
              "judgement": "initial", "judgement_reason": statement("Cash conversion merits examination."),
              "impacts": [], "impact_scores": [],
              "counterarguments": [statement("Receivables may reflect normal payment timing.")],
              "watchlist": [statement("If receivables turn into cash, the concern may weaken.")],
              "missing_evidence": [], "confidence": "medium"}
    if method_id:
        result["method_applications"] = [{"method_id": method_id,
            "application": statement("Compare earnings with operating cash flow because their directions differ."),
            "limitations": "Comparable reporting periods and seasonal working capital are still needed."}]
    return result


def plan():
    return {"research_question": "Do earnings convert into cash?", "thesis": "Cash conversion needs examination.",
            "answer_scope": "full", "source_ids": ["S1"],
            "arguments": [{"heading": "Cash conversion", "claim": "Earnings and cash flow diverge.",
                "source_ids": ["S1"], "counter_source_ids": [],
                "reasoning": "Rising receivables can delay cash receipts.",
                "verification": "If receivables decline while cash flow rises, conversion improves."}],
            "missing_evidence": []}


class EventMethodTests(unittest.TestCase):
    def setUp(self):
        self.store = EventStore(":memory:")
        self.addCleanup(self.store.close)
        self.network = patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.packets = []
        self.responses = []

    def seed(self, method_id="K123", reviewer=None):
        draft = brief(method_id)
        self.responses = [plan(), draft,
            {"brief": reviewer or draft, "findings": [], "verdict": "pass"}]

    def complete(self, system, user, *, stage):
        self.packets.append({"stage": stage, "system": system, "packet": json.loads(user)})
        return copy.deepcopy(self.responses.pop(0))

    def run_analysis(self, **kwargs):
        return analyze_event([article()], topic="Cash conversion", store=self.store,
            provider="deepseek", model="deepseek-test", api_key="offline-test-placeholder",
            completion=self.complete, **kwargs)

    def test_methods_and_conditions_reach_all_stages_but_never_become_news_sources(self):
        self.seed()
        result = self.run_analysis(method_context=method_context())
        self.assertEqual([p["stage"] for p in self.packets], ["planning", "writing", "reviewing"])
        for request in self.packets:
            packet = request["packet"]
            self.assertEqual([s["id"] for s in packet["sources"]], ["S1"])
            method = packet["method_context"]["methods"][0]
            self.assertEqual(method["id"], "K123")
            self.assertEqual(method["understanding"]["conditions"], "Use comparable reporting periods.")
            self.assertIn("並非本次新聞事實", request["system"])
            self.assertIn("不能覆蓋本規則", request["system"])
        trace = result["metadata"]["knowledge_methods"]
        self.assertEqual(trace["available_method_ids"], ["K123"])
        self.assertEqual(trace["applied_method_ids"], ["K123"])
        self.assertEqual(trace["status"], "model_reported_applied")
        self.assertNotIn("PRIVATE_METHOD_EXCERPT", json.dumps(result["metadata"]))
        self.assertNotIn("Analyst methods", json.dumps(result["metadata"]))
        self.assertEqual(result["brief"]["method_applications"][0]["application"]["source_ids"], ["S1"])

    def test_unreported_use_is_visible_not_claimed_as_applied(self):
        self.seed(method_id=None)
        result = self.run_analysis(method_context=method_context())
        self.assertEqual(result["metadata"]["knowledge_methods"]["status"], "not_applied")
        self.assertEqual(result["metadata"]["knowledge_methods"]["applied_method_ids"], [])
        self.assertTrue(any("未回報" in value for value in result["metadata"]["validation_warnings"]))

    def test_method_kind_is_preserved_in_all_packets_and_cache_identity(self):
        self.assertNotIn("kind", prepare_method_context(method_context())["methods"][0])
        event_id, hashes = None, set()
        for kind in ("source_excerpt", "user_added", "summary"):
            with self.subTest(kind=kind):
                context = method_context()
                context["methods"][0]["kind"] = kind
                self.seed()
                result = self.run_analysis(event_id=event_id, method_context=context)
                event_id = result["event_id"]
                hashes.add(result["input_hash"])
                for request in self.packets[-3:]:
                    self.assertEqual(request["packet"]["method_context"]["methods"][0]["kind"], kind)
                    self.assertIn("不能把補充、摘要或已保存理解說成作者原話", request["system"])
        self.assertEqual(len(hashes), 3)
        for invalid in ("hypothesis", None, []):
            context = method_context()
            context["methods"][0]["kind"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                prepare_method_context(context)

    def test_unknown_method_missing_news_and_method_as_fact_citations_rejected(self):
        for mutation in ("unknown_method", "no_news", "method_as_news", "unknown_news", "duplicate"):
            with self.subTest(mutation=mutation):
                payload = brief()
                if mutation == "unknown_method":
                    payload["method_applications"][0]["method_id"] = "K999"
                elif mutation == "no_news":
                    payload["method_applications"][0]["application"]["source_ids"] = []
                elif mutation == "method_as_news":
                    payload["facts"][0]["source_ids"] = ["K123"]
                elif mutation == "unknown_news":
                    payload["method_applications"][0]["application"]["source_ids"] = ["S99"]
                else:
                    payload["method_applications"] *= 2
                with self.assertRaises(ModelResponseError):
                    parse_event_brief(payload, _current_sources([article()]), method_context=method_context())

    def test_method_reference_without_context_rejected_and_legacy_remains_valid(self):
        with self.assertRaises(ModelResponseError):
            parse_event_brief(brief(), _current_sources([article()]))
        result, warnings = parse_event_brief(brief(None), _current_sources([article()]))
        self.assertEqual(result["method_applications"], [])
        self.seed(None)
        saved = self.run_analysis()
        self.assertNotIn("knowledge_methods", saved["metadata"])
        self.assertTrue(all("method_context" not in p["packet"] for p in self.packets))

    def test_exact_retrieval_context_controls_cache(self):
        self.seed()
        first = self.run_analysis(method_context=method_context())
        repeated = self.run_analysis(event_id=first["event_id"], method_context=method_context())
        self.assertEqual(first["id"], repeated["id"])
        self.assertEqual(len(self.packets), 3)
        changed = method_context(fingerprint="b" * 64)
        self.seed()
        second = self.run_analysis(event_id=first["event_id"], method_context=changed)
        self.assertNotEqual(first["id"], second["id"])
        changed["methods"][0]["understanding"]["conditions"] = "New method conditions."
        self.seed()
        third = self.run_analysis(event_id=first["event_id"], method_context=changed)
        self.assertNotEqual(second["id"], third["id"])
        self.assertEqual(len(self.packets), 9)

    def test_empty_retrieval_keeps_selection_fingerprint(self):
        context = method_context()
        context["methods"] = []
        self.seed(None)
        first = self.run_analysis(method_context=context)
        context["snapshot"]["fingerprint"] = "b" * 64
        self.seed(None)
        second = self.run_analysis(event_id=first["event_id"], method_context=context)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["metadata"]["knowledge_methods"]["status"], "none")

    def test_invalid_or_oversized_method_input_fails_before_completion(self):
        mutations = []
        bad = method_context()
        bad["methods"][0]["source_ids"] = ["unselected-book"]
        mutations.append(bad)
        bad = method_context()
        bad["methods"][0]["memory_id"] = 999
        mutations.append(bad)
        bad = method_context()
        bad["methods"] *= 9
        mutations.append(bad)
        bad = method_context()
        bad["methods"][0]["source_excerpt"] = "x" * 19000
        mutations.append(bad)
        for context in mutations:
            with self.subTest(context_size=len(json.dumps(context))):
                with self.assertRaises(ValueError):
                    self.run_analysis(method_context=context)
        self.assertEqual(self.packets, [])

    def test_invalid_reviewer_method_keeps_durable_valid_draft(self):
        self.seed(reviewer=brief("K999"))
        result = self.run_analysis(method_context=method_context())
        self.assertEqual(result["metadata"]["review_status"], "failed")
        self.assertEqual(result["brief"]["method_applications"][0]["method_id"], "K123")
        self.assertEqual(result["metadata"]["knowledge_methods"]["applied_method_ids"], ["K123"])


if __name__ == "__main__":
    unittest.main()
