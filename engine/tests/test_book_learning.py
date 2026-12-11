"""Whole-book worker lifecycle using isolated databases and fake transports."""
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from memory_training.knowledge_store import KnowledgeStore
from memory_training import book_research
from early_winter.workbench import book_learning as module
from early_winter.workbench import knowledge_learning as learning


def understanding(text):
    return {"summary": "學到條件與限制。", "conditions": "使用前先確認情境。", "limitations": "尚未驗證。",
            "research_use": "形成待測假設。", "source_quote": text}


class BookLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="whole-book-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.source = self.store.import_source("fixture.txt", "SOURCE_MARKER 第一段原文。".encode(), "BOOK_MARKER")
        self.original = self.store.source_detail(self.source["id"])["memories"][0]
        self.second = self.store.add_memory(self.source["id"], "USER_MARKER 第二段補充。")
        self.third = self.store.add_memory(self.source["id"], "第三段獨立條件。")
        self.derived = self.store.add_derived_memory("衍生研究假設。", parent_memory_ids=[self.original["id"]])
        self.requests = []

    def requester(self, provider, model, key, instruction, data):
        self.requests.append(deepcopy(data))
        if "text" in data:
            value = understanding(data["text"])
        else:
            ids = sorted({ident for item in data["items"] for ident in item["memory_ids"]})
            value = {"summary": "整理目前已理解內容。", "themes": [{"title": "條件與例外", "text": "分清適用範圍。", "memory_ids": ids[:16]}],
                     "limitations": "未完成內容不視為已學會。"}
        return value, {"usage": {"total_tokens": 7, "prompt_tokens": 5, "completion_tokens": 2,
                                  "provider_text": "PRIVATE_USAGE_MARKER", "input_tokens": True}}

    def start(self, **kwargs):
        options = {"requester": self.requester, "background": False}
        options.update(kwargs)
        return module.start_learning(self.store, self.source["id"], "openai", "gpt-6.1-sol", "synthetic-secret", **options)

    def resume(self, job_id, **kwargs):
        options = {"requester": self.requester, "background": False}
        options.update(kwargs)
        return module.resume_learning(self.store, job_id, "openai", "gpt-6.1-sol", "synthetic-secret", **options)

    def note_ids_requested(self):
        return [item["memory_id"] for item in self.requests if "text" in item]

    def ledger_text(self):
        with closing(self.store._open()) as db:
            return json.dumps({name: [dict(row) for row in db.execute("SELECT * FROM " + name)]
                               for name in ("knowledge_book_learning", "knowledge_book_learning_calls", "knowledge_book_learning_tickets")})

    def test_default_learns_all_original_and_user_notes_once_then_one_summary(self):
        result = self.start()
        self.assertEqual(result["status"], "complete")
        self.assertEqual((result["total_count"], result["ready_count"], result["pending_count"]), (3, 3, 0))
        self.assertEqual(result["completed_count"], 3)
        self.assertEqual(self.note_ids_requested(), [self.original["id"], self.second["id"], self.third["id"]])
        self.assertEqual(sum("items" in item for item in self.requests), 1)
        self.assertEqual(result["max_calls"], 19)
        self.assertEqual(result["calls_reserved"], 4)
        self.assertEqual(result["usage"], {"total_tokens": 28, "prompt_tokens": 20, "completion_tokens": 8})
        self.assertEqual(self.store.memory_detail(self.derived["id"])["memory"]["learning"]["status"], "pending")
        self.assertEqual(self.store.source_detail(self.source["id"])["sections"][0]["text"], self.original["text"])

    def test_ready_notes_skip_and_optional_derived_scope(self):
        ticket = self.store.begin_memory_learning(self.original["id"])
        self.store.complete_memory_learning(ticket, understanding(self.original["text"]))
        result = self.start(include_derived=True)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["total_count"], 4)
        self.assertEqual(result["ready_count"], 4)
        self.assertEqual(result["initial_pending_count"], 3)
        self.assertNotIn(self.original["id"], self.note_ids_requested())
        self.assertIn(self.derived["id"], self.note_ids_requested())

    def test_polling_and_starting_already_ready_source_make_no_model_calls(self):
        first = self.start()
        count = len(self.requests)
        for _ in range(3):
            self.assertEqual(module.get_learning(self.store, self.source["id"])["job_id"], first["job_id"])
        second = self.start()
        self.assertEqual(second["status"], "complete")
        self.assertEqual(second["calls_reserved"], 0)
        self.assertEqual(len(self.requests), count)

    def test_stop_preserves_completed_notes_and_resume_skips_them(self):
        def stop_second(*args):
            value, meta = self.requester(*args)
            if args[-1].get("memory_id") == self.second["id"]:
                current = module.get_learning(self.store, self.source["id"])
                module.stop_learning(self.store, current["job_id"])
            return value, meta
        result = self.start(requester=stop_second)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["ready_count"], 1)
        self.assertEqual(result["completed_count"], 1)
        self.assertEqual(result["calls_discarded"], 1)
        resumed = self.resume(result["job_id"])
        self.assertEqual(resumed["job_id"], result["job_id"])
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(resumed["completed_count"], 3)
        self.assertEqual(self.note_ids_requested().count(self.original["id"]), 1)
        self.assertEqual(resumed["calls_reserved"], 5)

    def test_model_failure_is_not_retried_and_resume_keeps_prior_success(self):
        def fail_second(*args):
            if args[-1].get("memory_id") == self.second["id"]:
                self.requests.append(deepcopy(args[-1]))
                raise RuntimeError("synthetic-secret PRIVATE_ERROR_MARKER")
            return self.requester(*args)
        result = self.start(requester=fail_second)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["calls_reserved"], 2)
        self.assertEqual(result["calls_failed"], 1)
        self.assertEqual(result["ready_count"], 1)
        self.assertNotIn("PRIVATE_ERROR_MARKER", self.ledger_text())
        self.assertNotIn("synthetic-secret", self.ledger_text())
        resumed = self.resume(result["job_id"])
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(self.note_ids_requested().count(self.original["id"]), 1)

    def test_summary_failure_resumes_summary_only(self):
        def fail_summary(*args):
            if "items" in args[-1]:
                self.requests.append(deepcopy(args[-1]))
                raise RuntimeError("Synthetic summary failure")
            return self.requester(*args)
        result = self.start(requester=fail_summary)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["phase"], "summary")
        self.assertEqual(result["ready_count"], 3)
        before = self.note_ids_requested()
        resumed = self.resume(result["job_id"])
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(self.note_ids_requested(), before)
        self.assertEqual(resumed["calls_reserved"], 5)

    def test_budget_reserves_before_transport_and_needs_explicit_extension(self):
        def check_reserved(*args):
            current = module.get_learning(self.store, self.source["id"])
            self.assertEqual(current["calls_reserved"], len(self.requests) + 1)
            return self.requester(*args)
        result = self.start(max_calls=2, requester=check_reserved)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "budget_exhausted")
        self.assertEqual(result["ready_count"], 2)
        self.assertEqual(result["calls_reserved"], 2)
        self.assertFalse(result["can_resume"])
        with self.assertRaises(ValueError):
            self.resume(result["job_id"])
        resumed = self.resume(result["job_id"], max_calls=4)
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(resumed["calls_reserved"], 4)
        self.assertEqual(self.note_ids_requested(), [self.original["id"], self.second["id"], self.third["id"]])

    def test_source_deletion_during_request_never_restores_content_or_continues(self):
        def deleting(*args):
            value, meta = self.requester(*args)
            self.store.delete_source(self.source["id"])
            return value, meta
        result = self.start(requester=deleting)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["source_status"], "deleted")
        self.assertFalse(result["can_resume"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.store.memory_detail(self.original["id"])["memory"]["text"], "")
        with closing(self.store._open()) as db:
            content = "\n".join(db.iterdump())
        self.assertNotIn("SOURCE_MARKER", content)

    def test_edit_cancels_late_result_and_resume_uses_current_revision(self):
        def editing(*args):
            value, meta = self.requester(*args)
            self.store.update_memory(self.original["id"], "新的修訂原文。")
            return value, meta
        result = self.start(requester=editing)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["completed_count"], 0)
        self.assertNotEqual(self.store.memory_detail(self.original["id"])["memory"]["learning"]["status"], "ready")
        resumed = self.resume(result["job_id"])
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(resumed["completed_count"], 3)
        self.assertEqual(self.store.memory_detail(self.original["id"])["memory"]["learning"]["body"]["source_quote"], "新的修訂原文。")

    def test_new_original_memory_cancels_fixed_scope_instead_of_claiming_complete(self):
        def adding(*args):
            value, meta = self.requester(*args)
            self.store.add_memory(self.source["id"], "新增且尚未授權給原工作的一段。")
            return value, meta
        result = self.start(requester=adding)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["total_count"], 4)
        self.assertEqual(result["ready_count"], 0)
        self.assertEqual(len(self.requests), 1)
        resumed = self.resume(result["job_id"])
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(resumed["ready_count"], 4)

    def test_completed_progress_counts_current_versions_after_edit_and_resume(self):
        def stop_second(*args):
            value, meta = self.requester(*args)
            if args[-1].get("memory_id") == self.second["id"]:
                job = module.get_learning(self.store, self.source["id"])
                module.stop_learning(self.store, job["job_id"])
            return value, meta
        paused = self.start(requester=stop_second)
        self.assertEqual(paused["completed_count"], 1)
        self.store.update_memory(self.original["id"], "原先完成的一段已有新版本。")
        current = module.get_learning(self.store, self.source["id"])
        self.assertEqual(current["completed_count"], 0)
        resumed = self.resume(paused["job_id"])
        self.assertEqual(resumed["completed_count"], 3)
        self.assertEqual(resumed["status"], "complete")

    def test_background_duplicate_start_and_late_response_after_immediate_resume(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args):
            value, meta = self.requester(*args)
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Synthetic wait timeout")
            value["summary"] = "OLD_RESPONSE_MARKER"
            return value, meta
        running = self.start(requester=delayed, background=True)
        self.assertTrue(entered.wait(5))
        with module._LOCK:
            old_thread = module._WORKERS[module._worker_key(self.store, running["job_id"])][1]
        duplicate = self.start(background=True)
        self.assertEqual(duplicate["job_id"], running["job_id"])
        self.assertEqual(len(self.requests), 1)
        module.stop_learning(self.store, running["job_id"])
        resumed = self.resume(running["job_id"])
        self.assertEqual(resumed["status"], "complete")
        release.set()
        old_thread.join(5)
        self.assertFalse(old_thread.is_alive())
        current = module.get_learning(self.store, self.source["id"])
        self.assertEqual(current["status"], "complete")
        self.assertNotEqual(self.store.memory_detail(self.original["id"])["memory"]["learning"]["body"]["summary"], "OLD_RESPONSE_MARKER")

    def test_stop_after_response_before_commit_fences_owned_ticket(self):
        original_complete = KnowledgeStore.complete_memory_learning
        stopped = False
        def before_commit(store, ticket, body, metadata=None):
            nonlocal stopped
            if not stopped:
                stopped = True
                current = module.get_learning(self.store, self.source["id"])
                module.stop_learning(self.store, current["job_id"])
            return original_complete(store, ticket, body, metadata=metadata)
        with patch.object(KnowledgeStore, "complete_memory_learning", before_commit):
            result = self.start()
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["ready_count"], 0)
        self.assertEqual(result["calls_reserved"], 1)

    def test_orphan_detection_is_explicitly_resumable_without_automatic_calls(self):
        def stopping(*args):
            value, meta = self.requester(*args)
            current = module.get_learning(self.store, self.source["id"])
            module.stop_learning(self.store, current["job_id"])
            return value, meta
        paused = self.start(requester=stopping)
        with closing(self.store._open()) as db, db:
            row = db.execute("SELECT guard_job_id FROM knowledge_book_learning WHERE job_id=?", (paused["job_id"],)).fetchone()
            db.execute("UPDATE knowledge_jobs SET status='running' WHERE id=?", (row[0],))
            db.execute("UPDATE knowledge_book_learning SET status='running',owner_pid=?,owner_token='prior-process' WHERE job_id=?", (os.getpid(), paused["job_id"]))
        count = len(self.requests)
        interrupted = module.get_learning(self.store, self.source["id"])
        self.assertEqual(interrupted["status"], "interrupted")
        self.assertTrue(interrupted["can_resume"])
        self.assertEqual(len(self.requests), count)
        self.assertEqual(self.resume(paused["job_id"])["status"], "complete")

    def test_live_other_process_is_not_interrupted_by_absent_local_registry(self):
        result = self.start()
        with closing(self.store._open()) as db, db:
            row = db.execute("SELECT guard_job_id FROM knowledge_book_learning WHERE job_id=?", (result["job_id"],)).fetchone()
            db.execute("UPDATE knowledge_jobs SET status='running' WHERE id=?", (row[0],))
            db.execute("UPDATE knowledge_book_learning SET status='running',owner_pid=123456,owner_token='other-process',owner_identity='valid-process-start' WHERE job_id=?", (result["job_id"],))
        with patch.object(module, "_process_identity", return_value="valid-process-start"):
            live = module.get_learning(self.store, self.source["id"])
        self.assertEqual(live["status"], "running")
        module.stop_learning(self.store, result["job_id"])

    def test_ledger_never_persists_keys_prompts_raw_text_or_unknown_usage(self):
        def echoed(*args):
            value, meta = self.requester(*args)
            if "text" in args[-1]:
                value["summary"] = "synthetic-secret"
            return value, meta
        result = self.start(requester=echoed)
        self.assertEqual(result["status"], "complete")
        text = self.ledger_text()
        for value in ("synthetic-secret", "SOURCE_MARKER", "USER_MARKER", "BOOK_MARKER", "PRIVATE_USAGE_MARKER"):
            self.assertNotIn(value, text)
        with closing(self.store._open()) as db:
            self.assertNotIn("synthetic-secret", "\n".join(db.iterdump()))

    def test_running_whole_book_learning_rejects_strategy_research_before_model_or_evaluation(self):
        attempted = False
        owner = self
        class NeverEvaluate:
            def evaluate_strategy(self, *args):
                owner.fail("Research must not evaluate while whole-book learning owns the source")
        def competing(*args):
            nonlocal attempted
            if not attempted:
                attempted = True
                with self.assertRaises(ValueError):
                    book_research.run_book_research(self.store, Path(self.temp.name), self.source["id"],
                        provider_id="openai", model="gpt-6.1-sol", api_key="synthetic-secret",
                        memory_ids=[self.original["id"]], initial_candidates=1, rounds=1,
                        requester=lambda *values: self.fail("Concurrent research must not call provider"),
                        evaluator=NeverEvaluate())
            return self.requester(*args)
        result = self.start(requester=competing)
        self.assertTrue(attempted)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(book_research.list_runs(self.store), [])

    def test_running_strategy_research_rejects_whole_book_learning_before_provider(self):
        attempted = False
        owner = self
        class HaltEvaluator:
            def evaluate_strategy(self, *args):
                raise ValueError("Synthetic evaluator stops after testing source-lock ownership")
        def research_request(instruction, data, schema):
            nonlocal attempted
            if not attempted:
                attempted = True
                with owner.assertRaises(ValueError):
                    owner.start(requester=lambda *args: owner.fail("Concurrent whole-book learning must not call provider"))
            if "knowledge" not in data:
                return owner.requester("openai", "gpt-6.1-sol", "synthetic-secret", instruction, data)
            spec = {"pattern": {"name": "hammer", "body_max_ratio": .3, "lower_shadow_min_body": 2., "upper_shadow_max_body": .5},
                    "trend": {"lookback": 10, "max_return": -.01, "required": True},
                    "confirmation": "next_close_above_high", "filters": {"volume_ratio_min": 0., "atr_pct_max": 0.},
                    "exit": {"max_holding_sessions": 5, "stop_loss_pct": .03, "take_profit_pct": .1, "bearish_engulfing": True},
                    "position_fraction": .5}
            return {"name": "Synthetic candidate", "hypothesis": "A bounded test hypothesis.",
                    "expected_effect": "To be tested.", "failure_conditions": "Insufficient evidence.", "strategy": spec,
                    "knowledge_links": [{"memory_id": owner.original["id"], "claim": "Source conditions.", "application": "Filter signals."}],
                    "factor_descriptions": [{"name": name, "definition": "A finite rule.", "usage": "Signal generation.", "origin": "Agent parameter choice."}
                                            for name in ("pattern", "trend", "confirmation", "risk")],
                    "previous_feedback_ids": []}, {}
        result = book_research.run_book_research(self.store, Path(self.temp.name), self.source["id"],
            provider_id="openai", model="gpt-6.1-sol", api_key="synthetic-secret",
            memory_ids=[self.original["id"]], initial_candidates=1, rounds=1,
            requester=research_request, evaluator=HaltEvaluator())
        self.assertTrue(attempted)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(module.get_learning(self.store, self.source["id"]))
        # A stopped research run releases the source for an explicit new job.
        self.assertEqual(self.start()["status"], "complete")

    def test_unrelated_book_addition_does_not_cancel_current_scope(self):
        other = self.store.import_source("other.txt", "Unrelated book content.".encode(), "Other source")
        added = False
        def adding_elsewhere(*args):
            nonlocal added
            if not added:
                added = True
                self.store.add_memory(other["id"], "Unrelated addition.")
            return self.requester(*args)
        result = self.start(requester=adding_elsewhere)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["ready_count"], 3)


if __name__ == "__main__":
    unittest.main()
