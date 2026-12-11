"""Deterministic evidence retrieval and revocable chat; no API calls."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_chat import (
    build_knowledge_context, capture_source_snapshot, is_book_learning_request,
    load_book_chat_message, save_book_chat_message, validate_source_snapshot)


class KnowledgeChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")

    def source(self, content, title="書籍甲"):
        return self.store.import_source(title + ".txt", content.encode("utf-8"), title=title)

    def memories(self, source):
        return self.store.source_detail(source["id"])["memories"]

    def learn(self, note, text="目前的理解"):
        ticket = self.store.begin_memory_learning(note["id"])
        return self.store.complete_memory_learning(ticket, {"summary": text, "conditions": "條件",
            "limitations": "尚未驗證", "research_use": "研究假設", "source_quote": note["text"][:30]})

    def summarize(self, source, text="目前有效摘要"):
        ticket = self.store.begin_source_summary(source["id"])
        return self.store.complete_source_summary(ticket, {"summary": text, "limitations": "未驗證", "themes": []})

    def test_chinese_and_english_retrieval_returns_grounded_ids_revisions_locators(self):
        source = self.source("風險管理：限制總倉位。\n\n錘子線具有長下影線，須在下降趨勢觀察。\n\nBullish engulfing requires prior bearish body.")
        notes = self.memories(source)
        learned = self.learn(notes[1], "長下影線不等於必然反轉")
        self.summarize(source)
        cjk = build_knowledge_context(self.store, [source["id"]], "锤子线的下影与趋势如何理解？", max_memories=1)
        self.assertEqual(cjk["memories"][0]["memory_id"], notes[1]["id"])
        self.assertEqual(cjk["memories"][0]["revision"], learned["revision"])
        self.assertIn("段落", cjk["memories"][0]["locator"])
        self.assertIn("必然", cjk["memories"][0]["understanding"]["summary"])
        self.assertEqual(cjk["books"][0]["ready_count"], 1)
        self.assertEqual(cjk["books"][0]["total_count"], 3)
        self.assertEqual(cjk["books"][0]["original_total_count"], 3)
        self.assertEqual(cjk["books"][0]["original_ready_count"], 1)
        self.assertEqual(cjk["books"][0]["derived_total_count"], 0)
        self.assertEqual(cjk["books"][0]["derived_ready_count"], 0)
        self.assertEqual(cjk["books"][0]["summary"]["summary"], "目前有效摘要")
        self.assertTrue(cjk["coverage"]["partial"])
        english = build_knowledge_context(self.store, [source["id"]], "What is bullish engulfing?", max_memories=1)
        self.assertEqual(english["memories"][0]["memory_id"], notes[2]["id"])
        self.assertTrue(validate_source_snapshot(self.store, cjk["snapshot"]))

    def test_stale_understanding_and_summary_are_not_sent_after_edit(self):
        source = self.source("原文的錘子線條件")
        note = self.memories(source)[0]
        self.learn(note, "獨特的舊理解敏感文字")
        self.summarize(source, "獨特的舊摘要敏感文字")
        before = build_knowledge_context(self.store, [source["id"]], "錘子線")
        self.store.update_memory(note["id"], "使用者修訂的新錘子線條件", expected_revision=note["revision"])
        after = build_knowledge_context(self.store, [source["id"]], "錘子線")
        serialized = json.dumps(after, ensure_ascii=False)
        self.assertNotIn("獨特的舊", serialized)
        self.assertEqual(after["memories"][0]["understanding"], {})
        self.assertEqual(after["books"][0]["summary"], {})
        self.assertFalse(validate_source_snapshot(self.store, before["snapshot"]))

    def test_unselected_sources_and_mixed_derivations_cannot_leak(self):
        a = self.source("錘子線甲書內容")
        b = self.source("乙書的獨有私密內容", "書籍乙")
        mixed = self.store.add_derived_memory("混合的乙書私密推論", parent_memory_ids=[self.memories(a)[0]["id"], self.memories(b)[0]["id"]])
        only_a = build_knowledge_context(self.store, [a["id"]], "私密推論", max_memories=8)
        self.assertNotIn("乙書", json.dumps(only_a, ensure_ascii=False))
        self.assertNotIn(mixed["id"], [x["memory_id"] for x in only_a["memories"]])
        both = build_knowledge_context(self.store, [a["id"], b["id"]], "私密推論")
        self.assertIn(mixed["id"], [x["memory_id"] for x in both["memories"]])
        self.store.delete_source(b["id"])
        with self.assertRaises(ValueError):
            build_knowledge_context(self.store, [b["id"]], "私密")
        self.assertFalse(validate_source_snapshot(self.store, both["snapshot"]))

    def test_budget_is_valid_json_with_explicit_coverage_and_excerpt_truncation(self):
        source = self.source("錘子線" + ('長下影\\\"\n' * 400))
        for i in range(9):
            self.store.add_memory(source["id"], "不同記憶" + str(i) + "趨勢" * 600, title="記憶" + str(i))
        context = build_knowledge_context(self.store, [source["id"]], "錘子線", max_chars=2400, max_memories=8)
        encoded = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self.assertLessEqual(len(encoded), 2400)
        self.assertEqual(json.loads(encoded), context)
        self.assertTrue(context["coverage"]["partial"])
        self.assertGreater(context["coverage"]["omitted_count"], 0)
        self.assertTrue(context["memories"])
        self.assertTrue(context["memories"][0]["truncated"])
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))

    def test_small_budget_compacts_hybrid_diagnostics_before_dropping_ranked_evidence(self):
        from early_winter.workbench.knowledge_chat import rank_documents
        source = self.source("錘子線" + ("長下影\\\"\n" * 400))
        def rank_with_index_receipt(*args, **kwargs):
            kwargs["retrieval_mode"] = "bm25"
            matches, profile = rank_documents(*args, **kwargs)
            profile["retrieval"].update(effective_mode="hybrid", requested_mode="hybrid",
                embedding_model="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                model_name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                model_fingerprint="a" * 64, index_version="b" * 64, index_namespace="c" * 64,
                eligible_chunks=80, indexed_chunks=80, semantic_hits=0, min_similarity=.45,
                rrf_k=10, vector_backend="qdrant_local", retrieval_profile="reading",
                selection_policy="original_lexical_guard_fair_budget_v2")
            return matches, profile
        trace = {}
        with patch("early_winter.workbench.knowledge_chat.rank_documents", side_effect=rank_with_index_receipt):
            small = build_knowledge_context(self.store, [source["id"]], "錘子線",
                max_chars=2400, retrieval_mode="hybrid", retrieval_trace=trace)
            normal = build_knowledge_context(self.store, [source["id"]], "錘子線",
                max_chars=18000, retrieval_mode="hybrid")
        self.assertTrue(small["memories"])
        self.assertIn("錘子線", small["memories"][0]["text"])
        self.assertLessEqual(len(json.dumps(small, ensure_ascii=False, separators=(",", ":"))), 2400)
        self.assertTrue(small["retrieval_diagnostics"]["details_truncated"])
        self.assertEqual(trace["diagnostics"]["index_version"], "b" * 64)
        self.assertEqual(normal["retrieval_diagnostics"]["index_version"], "b" * 64)
        self.assertNotIn("details_truncated", normal["retrieval_diagnostics"])
        self.assertTrue(validate_source_snapshot(self.store, small["snapshot"]))

    def test_repetitive_agent_hypotheses_cannot_bury_original_book_evidence(self):
        source = self.source("錘子線原文，下降趨勢與收盤確認。")
        original_ids = [self.memories(source)[0]["id"]]
        for index in range(7):
            original_ids.append(self.store.add_memory(source["id"], "錘子線前趨勢確認條件 " + str(index))["id"])
        derived_ids = []
        for index in range(6):
            derived_ids.append(self.store.add_derived_memory(("錘子線 前趨勢 收盤確認 策略回測 " * 40) + str(index),
                parent_memory_ids=[original_ids[0]], kind="hypothesis")["id"])
        learned = self.store.memory_detail(derived_ids[0])["memory"]
        self.learn(learned)
        context = build_knowledge_context(self.store, [source["id"]], "請依本書原文說明錘子線的前趨勢和收盤確認", max_chars=40000)
        ids = [item["memory_id"] for item in context["memories"]]
        self.assertEqual(len(ids), 8)
        self.assertTrue(set(ids[:6]).issubset(original_ids))
        self.assertEqual(sum(ident in derived_ids for ident in ids), 2)
        book = context["books"][0]
        self.assertEqual((book["original_total_count"], book["original_ready_count"]), (8, 0))
        self.assertEqual((book["derived_total_count"], book["derived_ready_count"]), (6, 1))
        research = build_knowledge_context(self.store, [source["id"]], "請比較策略回測結果", max_chars=40000)
        research_ids = [item["memory_id"] for item in research["memories"]]
        self.assertIn(research_ids[0], original_ids)
        self.assertGreater(sum(ident in derived_ids for ident in research_ids), 2)

    def test_managed_user_and_assistant_messages_bind_sources_without_external_text(self):
        source = self.source("錘子線的原文")
        context = build_knowledge_context(self.store, [source["id"]], "錘子線")
        snapshot = context["snapshot"]
        for role in ("user", "assistant"):
            reference = save_book_chat_message(self.store, snapshot, "需跟隨來源刪除的對話文字", role=role,
                metadata={"provider": "openai", "model": "example-model", "memory_ids": [context["memories"][0]["memory_id"], 999], "prompt": "不應保存的提示"})
            hydrated = load_book_chat_message(self.store, reference["run_id"])
            self.assertEqual(hydrated["status"], "ready")
            self.assertEqual(hydrated["role"], role)
            self.assertNotIn("content", reference)
            self.assertNotIn("不應保存", json.dumps(hydrated, ensure_ascii=False))
            with closing(self.store._open()) as db:
                bindings = [r[0] for r in db.execute("SELECT source_id FROM knowledge_run_sources WHERE run_id=?", (reference["run_id"],))]
            self.assertEqual(bindings, [source["id"]])
        self.assertNotIn("原文", json.dumps(snapshot, ensure_ascii=False))

    def test_source_delete_purges_chat_bodies_and_late_model_save_is_rejected(self):
        source = self.source("原文獨有token-412")
        snapshot = capture_source_snapshot(self.store, [source["id"]])
        reference = save_book_chat_message(self.store, snapshot, "聊天獨有secret-945")
        self.store.delete_source(source["id"])
        self.assertEqual(load_book_chat_message(self.store, reference["run_id"])["status"], "deleted")
        with self.assertRaises(ValueError):
            save_book_chat_message(self.store, snapshot, "模型晚回應")
        with closing(self.store._open()) as db:
            self.assertNotIn("secret-945", db.execute("SELECT body FROM runs WHERE id=?", (reference["run_id"],)).fetchone()[0])

    def test_memory_edit_and_delete_scrub_assistant_and_user_messages(self):
        for delete in (False, True):
            source = self.source("獨有原文" + str(delete), "來源" + str(delete))
            note = self.memories(source)[0]
            snapshot = capture_source_snapshot(self.store, [source["id"]])
            refs = [save_book_chat_message(self.store, snapshot, "不應保留的對話", role=role) for role in ("user", "assistant")]
            if delete:
                self.store.delete_memory(note["id"])
            else:
                self.store.update_memory(note["id"], "修改後的內容")
            for ref in refs:
                self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["content"], "")
                with closing(self.store._open()) as db:
                    self.assertNotIn("不應保留", db.execute("SELECT body FROM runs WHERE id=?", (ref["run_id"],)).fetchone()[0])

    def test_relearning_summary_update_and_addition_invalidate_and_scrub_on_load(self):
        source = self.source("錘子線目前原文")
        note = self.memories(source)[0]
        self.learn(note)
        for action in (lambda: self.learn(note, "第二版理解"), lambda: self.summarize(source),
                       lambda: self.store.add_memory(source["id"], "新增內容")):
            snapshot = capture_source_snapshot(self.store, [source["id"]])
            ref = save_book_chat_message(self.store, snapshot, "待失效文字")
            action()
            self.assertFalse(validate_source_snapshot(self.store, snapshot))
            self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["status"], "stale")
            with closing(self.store._open()) as db:
                self.assertNotIn("待失效文字", db.execute("SELECT body FROM runs WHERE id=?", (ref["run_id"],)).fetchone()[0])

    def test_unrelated_book_edits_do_not_hide_valid_chat_and_forged_snapshot_rejects(self):
        a = self.source("甲書錘子線")
        b = self.source("乙書吞沒", "乙書")
        snapshot = capture_source_snapshot(self.store, [a["id"]])
        ref = save_book_chat_message(self.store, snapshot, "甲書回答")
        self.store.update_memory(self.memories(b)[0]["id"], "乙書修改")
        self.assertTrue(validate_source_snapshot(self.store, snapshot))
        self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["status"], "ready")
        forged = deepcopy(snapshot); forged["sources"][0]["learning_version"] = "forged"
        self.assertFalse(validate_source_snapshot(self.store, forged))
        with self.assertRaises(ValueError):
            save_book_chat_message(self.store, forged, "不能保存")

    def test_status_queries_quotes_negations_and_comparisons_never_trigger_learning(self):
        yes = ["你可以幫我把我知識庫裏面的記憶全部都理解了嗎", "請學習整本書", "把剩餘記憶全部理解", "學習整本書",
               "请帮我蒸馏全部记忆", "请帮我学习全部记忆", "Please learn the entire book", "Can you understand all remaining memories?"]
        no = ["你已經全部學完了嗎", "你可以告訴我整本書學完了嗎", "全部理解了嗎", "如何學習整本書", "停止學習整本書",
              "不要學習全部記憶", "你可以不理解全部記憶", "請別學習整本書", "學習整本書需要多久", "學習整本書是什麼意思", "請比較全部書籍的理解", "這個範例是請學習整本書", "他說「請學習整本書」", '"Please learn the entire book"',
              "```請學習整本書```", "Can you not learn the whole book?", "Can you explain what learn the entire book means?", "Can you tell me whether you read the whole book?", "Show the status of all learning", "Explain hammer candles"]
        for prompt in yes:
            with self.subTest(prompt=prompt): self.assertTrue(is_book_learning_request(prompt))
        for prompt in no:
            with self.subTest(prompt=prompt): self.assertFalse(is_book_learning_request(prompt))


if __name__ == "__main__":
    unittest.main()
