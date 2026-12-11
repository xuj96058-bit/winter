"""Semantic discovery against isolated data; providers are always mocked."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_graph import KnowledgeGraph, _terms
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import knowledge_semantics as semantics
from early_winter.workbench.chat import ChatError
from early_winter.workbench.knowledge_chat import build_knowledge_context

KEY = "synthetic-semantic-key-never-valid"
EARLY = "2025-01-01T00:00:00+00:00"
LATE = "2025-03-01T00:00:00+00:00"


class SemanticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="semantic-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.graph = KnowledgeGraph(self.store)
        self.a, self.anchor = self.source("AlphaMomentum persists.", "甲")
        self.b, self.other = self.source("Prices keep rising.", "乙")
        self.scope = [self.a["id"], self.b["id"]]

    def source(self, text, title):
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            source = self.store.import_source(title + ".txt", text.encode(), title)
        return source, self.store.source_detail(source["id"])["memories"][0]

    def body(self, data, *, confidence=.95, kind="supports"):
        anchor, target = data["anchor"], data["candidates"][0]
        return {"relations": [{"from_id": target["id"], "to_id": anchor["id"], "kind": kind,
            "reason": "兩段以不同措辭表達持續性，支持範圍限於提供的敘述。", "conditions": "同一觀察時段且未計成本；並非績效驗證。",
            "from_quote": target["text"][:100], "to_quote": anchor["text"][:100], "confidence": confidence}]}

    def request(self, _provider, _model, _key, _instruction, data):
        return self.body(data), {"usage": {"total_tokens": 30}}

    def infer(self, **kwargs):
        return semantics.infer_semantic_links(self.store, self.anchor["id"], self.scope,
            "deepseek", "deepseek-chat", KEY, **kwargs)

    def test_nonlexical_inference_is_automatically_recalled_with_evidence(self):
        self.assertFalse(_terms(self.anchor["text"]) & _terms(self.other["text"]))
        self.assertEqual(self.graph.suggest_relations(self.anchor["id"]), [])
        send = Mock(side_effect=self.request)
        result = self.infer(requester=send)
        self.assertEqual((result["analysed_count"], result["inferred_count"], result["calls"]), (1, 1, 1))
        edge = self.graph.list_relations()[0]
        self.assertEqual((edge["origin"], edge["status"]), ("agent", "inferred"))
        self.assertEqual(edge["inference"]["from_quote"], self.other["text"])
        context = build_knowledge_context(self.store, self.scope, "AlphaMomentum")
        self.assertEqual({row["memory_id"] for row in context["memories"]}, {self.anchor["id"], self.other["id"]})
        self.assertEqual(context["relations"][0]["inference"]["confidence"], .95)
        self.assertEqual(context["relations"][0]["status"], "inferred")
        self.assertIn("尚未經使用者確認", context["relation_notice"])
        self.assertNotIn(KEY, json.dumps(context))
        only_a = build_knowledge_context(self.store, [self.a["id"]], "AlphaMomentum")
        self.assertEqual(only_a["relations"], [])

    def test_confidence_and_manual_review_never_become_user_confirmation(self):
        for score, auto, expected in ((.8, True, "candidate"), (.95, False, "candidate"), (.2, True, None)):
            with self.subTest(score=score, auto=auto):
                def send(*args):
                    return self.body(args[-1], confidence=score), {}
                result = self.infer(requester=send, auto_link=auto)
                rows = self.graph.list_relations()
                if expected:
                    self.assertEqual(rows[0]["status"], expected)
                    self.assertEqual(result["candidate_count"], 1)
                    self.graph.remove_relation(rows[0]["id"])
                    # Explicit revision change creates fresh inputs for the next scenario.
                    self.store.update_memory(self.other["id"], self.other["text"] + str(score))
                else:
                    self.assertEqual(rows, [])
                self.assertEqual(build_knowledge_context(self.store, self.scope, "AlphaMomentum")["relations"], [])

    def test_rerun_is_idempotent_and_user_removal_is_respected(self):
        self.infer(requester=self.request)
        self.assertEqual(self.infer(requester=self.request)["inferred_count"], 0)
        self.assertEqual(len(self.graph.list_relations()), 1)
        self.graph.remove_relation(self.graph.list_relations()[0]["id"])
        self.assertEqual(self.infer(requester=self.request)["inferred_count"], 0)
        self.assertEqual(self.graph.list_relations(), [])

    def test_plan_is_read_only_and_paging_covers_different_words(self):
        for index in range(15):
            self.store.add_memory(self.b["id"], f"Astronomy record {index}")
        with patch.object(semantics.learning, "request_json") as send:
            before = self.store.path.read_bytes()
            first = semantics.plan_semantic_links(self.store, self.anchor["id"], self.scope)
            next_page = semantics._prepare(self.store, self.anchor["id"], self.scope, limit=12, offset=12)
            first_page = semantics._prepare(self.store, self.anchor["id"], self.scope, limit=12, offset=0)
            self.assertEqual((first["selected_count"], first["estimated_calls"], first["eligible_count"]), (12, 12, 16))
            self.assertTrue(first["truncated"])
            self.assertEqual(next_page["selected_count"], 4)
            self.assertFalse({i["id"] for i in first_page["inputs"][1:]} & {i["id"] for i in next_page["inputs"][1:]})
            send.assert_not_called()
            self.assertEqual(before, self.store.path.read_bytes())

    def test_scope_includes_complete_provenance_and_omits_future_memory(self):
        c, third = self.source("Private forbidden input", "丙")
        mixed = self.store.add_derived_memory("Mixed forbidden input", parent_memory_ids=[self.other["id"], third["id"]])
        with patch("memory_training.memory_agent.utc_now", return_value="2099-01-01T00:00:00+00:00"):
            future = self.store.add_memory(self.b["id"], "Future hidden input")
        send = Mock(side_effect=self.request)
        self.infer(requester=send)
        data = send.call_args.args[-1]
        self.assertEqual([i["id"] for i in data["candidates"]], [self.other["id"]])
        self.assertNotIn("forbidden", json.dumps(data))
        self.assertNotIn("Future", json.dumps(data))

    def test_malformed_or_unsupported_relations_are_rejected_whole(self):
        changes = [dict(from_id=99999), dict(from_id=True), dict(to_id=self.other["id"]),
            dict(kind="supersedes"), dict(kind="derived_from"), dict(kind=[]), dict(from_quote="made up"),
            dict(confidence=float("nan")), dict(confidence=True), dict(confidence=1.1), dict(conditions=""),
            dict(reason="x" * 1201), dict(extra="injected")]
        for change in changes:
            with self.subTest(change=change):
                def bad(*args):
                    body = self.body(args[-1])
                    body["relations"][0].update(change)
                    return body, {}
                with self.assertRaises(ChatError):
                    self.infer(requester=bad)
                self.assertEqual(self.graph.list_relations(), [])

    def test_invalid_second_batch_never_leaves_partial_edges(self):
        for index in range(6):
            self.store.add_memory(self.b["id"], f"different concept {index}")
        calls = []
        def send(*args):
            calls.append(args[-1])
            return (self.body(args[-1]) if len(calls) == 1 else {"relations": "invalid"}), {}
        with self.assertRaises(ChatError):
            self.infer(requester=send)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.graph.list_relations(), [])

    def test_each_request_is_isolated_to_one_pair_with_no_third_source_content(self):
        c, third = self.source("ThirdSourcePrivateMarker", "丙")
        self.scope.append(c["id"])
        requests = []
        def send(*args):
            data = deepcopy(args[-1])
            requests.append(data)
            self.assertEqual(len(data["candidates"]), 1)
            if data["candidates"][0]["id"] == self.other["id"]:
                self.assertNotIn("ThirdSourcePrivateMarker", json.dumps(data))
                return self.body(data), {}
            self.assertNotIn(self.other["text"], json.dumps(data))
            return {"relations": []}, {}
        result = self.infer(requester=send)
        self.assertEqual((result["calls"], len(requests)), (2, 2))
        edge = self.graph.list_relations()[0]
        self.assertEqual(set(edge["source_ids"]), {self.a["id"], self.b["id"]})
        self.store.delete_source(c["id"])
        context = build_knowledge_context(self.store, [self.a["id"], self.b["id"]], "AlphaMomentum")
        self.assertNotIn("ThirdSourcePrivateMarker", json.dumps(context))

    def test_late_output_after_edit_delete_or_untouched_endpoint_change_is_rejected(self):
        third = self.store.add_memory(self.b["id"], "Extra untouched candidate")
        def send(*args):
            self.store.update_memory(third["id"], "Changed while model was running")
            return self.body(args[-1]), {}
        with self.assertRaises(ValueError):
            self.infer(requester=send)
        self.assertEqual(self.graph.list_relations(), [])
        def delete(*args):
            self.store.delete_source(self.b["id"])
            return self.body(args[-1]), {}
        with self.assertRaises(ValueError):
            self.infer(requester=delete)
        self.assertEqual(self.graph.list_relations(), [])

    def test_no_second_request_after_input_changes(self):
        for index in range(6):
            self.store.add_memory(self.b["id"], f"second batch {index}")
        def send(*args):
            self.store.update_memory(self.anchor["id"], "Edited anchor")
            return self.body(args[-1]), {}
        requester = Mock(side_effect=send)
        with self.assertRaises(ValueError):
            self.infer(requester=requester)
        self.assertEqual(requester.call_count, 1)
        self.assertEqual(self.graph.list_relations(), [])

    def test_empty_response_succeeds_without_forcing_links(self):
        result = self.infer(requester=lambda *_: ({"relations": []}, {}))
        self.assertEqual((result["inferred_count"], result["skipped_count"]), (0, 1))

    def test_errors_and_echoed_keys_never_leak_or_persist(self):
        with self.assertRaises(ChatError) as caught:
            self.infer(requester=Mock(side_effect=RuntimeError(KEY)))
        self.assertNotIn(KEY, str(caught.exception))
        def echo(*args):
            body = self.body(args[-1])
            body["relations"][0]["reason"] = KEY
            return body, {}
        with self.assertRaises(ChatError):
            self.infer(requester=echo)
        self.assertNotIn(KEY.encode(), self.store.path.read_bytes())

    def test_missing_key_or_invalid_limits_make_no_requests(self):
        send = Mock()
        for limit in (0, 25, True):
            with self.assertRaises(ValueError):
                self.infer(requester=send, limit=limit)
        with self.assertRaises(ChatError):
            semantics.infer_semantic_links(self.store, self.anchor["id"], self.scope,
                "deepseek", "deepseek-chat", "", requester=send)
        send.assert_not_called()

    def test_long_excerpts_are_bounded_and_marked_partial(self):
        self.store.update_memory(self.other["id"], "A" * 9000)
        send = Mock(side_effect=self.request)
        result = self.infer(requester=send)
        data = send.call_args.args[-1]
        self.assertLessEqual(len(data["candidates"][0]["text"]), semantics.EXCERPT_CHARS)
        self.assertTrue(data["candidates"][0]["truncated"])
        self.assertEqual(result["excerpted_count"], 1)
        self.assertIn("僅依提供節錄", self.graph.list_relations()[0]["inference"]["conditions"])

    def test_generated_links_cannot_leak_into_historical_context_or_over_budget(self):
        with patch("memory_training.memory_agent.utc_now", return_value=LATE):
            self.infer(requester=self.request)
        old = build_knowledge_context(self.store, self.scope, "AlphaMomentum", as_of="2025-02-01T00:00:00+00:00")
        self.assertEqual(old["relations"], [])
        for cap in (2500, 4000, 18000):
            context = build_knowledge_context(self.store, self.scope, "AlphaMomentum", max_chars=cap)
            self.assertLessEqual(len(json.dumps(context, ensure_ascii=False, separators=(",", ":"))), cap)
            ids = {item["memory_id"] for item in context["memories"]}
            for edge in context["relations"]:
                self.assertTrue({edge["from_id"], edge["to_id"]}.issubset(ids))


if __name__ == "__main__":
    unittest.main()
