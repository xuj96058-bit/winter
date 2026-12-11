"""Independent lifecycle regressions for book-guided research and its provenance."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter.workbench import chat
from memory_training import book_research as research
from memory_training.knowledge_store import KnowledgeStore


def strategy(holding=5):
    return {"pattern": {"name": "hammer", "body_max_ratio": .3,
                         "lower_shadow_min_body": 2., "upper_shadow_max_body": .5},
            "trend": {"lookback": 10, "max_return": -.01, "required": True},
            "confirmation": "next_close_above_high",
            "filters": {"volume_ratio_min": 0., "atr_pct_max": 0.},
            "exit": {"max_holding_sessions": holding, "stop_loss_pct": .03,
                     "take_profit_pct": .1, "bearish_engulfing": True},
            "position_fraction": .5}


class FakeEvaluator:
    def __init__(self, owner):
        self.owner, self.calls = owner, []

    def evaluate_strategy(self, spec, ident):
        self.calls.append((deepcopy(spec), ident))
        current = research.list_runs(self.owner.store)[0]
        location = self.owner.root / "research_history" / current["run_id"] / "candidates" / ident
        location.mkdir(parents=True, exist_ok=True)
        (location / "curve.csv").write_text("date,equity\n2020-01-02,100.0\n", encoding="utf-8")
        return {"artifact_dir": str(location), "metrics": {"total_return": 987654321., "sharpe": .2},
                "periods": {"development": {"total_return": .02, "sharpe": .1, "entry_count": 4, "closed_trades": 3},
                            "later_history": {"total_return": 876543210.}},
                "diagnostics": {"entry_signal_count": 765432109,
                                "ablations": [{"metrics": {"total_return": 654321098.},
                                               "later_history": {"total_return": 543210987.}}]},
                "fingerprint": "fixed-synthetic-evaluation"}


class BookResearchLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="book-lifecycle-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = KnowledgeStore(self.root / "knowledge.db")
        self.source_text = "SOURCE_CONTENT_MARKER 錘子形態必須連同前置趨勢、確認條件及風險控制一起研究。"
        self.source = self.store.import_source("book.txt", self.source_text.encode(), "BOOK_TITLE_MARKER")
        self.note = self.store.source_detail(self.source["id"])["memories"][0]
        self.requests, self.proposals = [], []
        self.evaluator = FakeEvaluator(self)

    def requester(self, instruction, data, schema):
        self.requests.append(deepcopy(data))
        if "text" in data:
            value = {"summary": "LEARNING_CONTENT_MARKER 形態需結合條件。", "conditions": "先觀察趨勢，再等待確認。",
                     "limitations": "尚未證明具有預測力。", "research_use": "建立待驗證的獨立規則。",
                     "source_quote": self.source_text}
        elif "items" in data:
            ids = sorted({i for item in data["items"] for i in item["memory_ids"]})
            value = {"summary": "SUMMARY_CONTENT_MARKER 本批只研究所選片段。",
                     "themes": [{"title": "條件", "text": "形態與趨勢需要共同驗證。", "memory_ids": ids[:16]}],
                     "limitations": "不代表整本書或有效策略。"}
        else:
            self.proposals.append(deepcopy(data))
            value = {"name": "MODEL_NAME_MARKER", "hypothesis": "PROPOSAL_CONTENT_MARKER 趨勢確認值得驗證。",
                     "expected_effect": "減少過早進場。", "failure_conditions": "訊號過少或成本過高。",
                     "strategy": strategy(holding=5 if data["round"] == 1 else 6),
                     "knowledge_links": [{"memory_id": self.note["id"], "claim": "來源描述前置條件。", "application": "加入趨勢篩選。"}],
                     "factor_descriptions": [{"name": name, "definition": "明確可計算的研究規則。",
                                               "usage": "規則參與訊號生成。", "origin": "Agent 選擇數值，來源提供觀點。"}
                                              for name in ("形態", "趨勢", "確認", "風控")],
                     "previous_feedback_ids": list(data["feedback_ids"])}
        return value, {"usage": {"total_tokens": 10, "ignored": "not-for-storage"}}

    def run_research(self, **kwargs):
        options = {"provider_id": "openai", "model": "gpt-6.1-sol", "api_key": "synthetic-test-secret",
                   "memory_ids": [self.note["id"]], "initial_candidates": 1, "rounds": 2,
                   "requester": self.requester, "evaluator": self.evaluator}
        options.update(kwargs)
        return research.run_book_research(self.store, self.root, self.source["id"], **options)

    def database_text(self):
        with closing(self.store._open()) as db:
            return "\n".join(db.iterdump())

    def seed_client(self, *, cap=2.):
        research._schema(self.store)
        job = self.store.begin_job(memory_ids=[self.note["id"]], source_ids=[self.source["id"]])
        numeric = {"run_id": "synthetic-transport", "provider": "openai", "model": "gpt-6.1-sol",
                   "max_calls": 12, "max_estimated_cost_usd": cap, "strategies": []}
        with closing(self.store._open()) as db, db:
            body_id = research.memory.log(db, "book_research", {"source_ids": [self.source["id"]]})
            db.execute("INSERT INTO knowledge_book_runs VALUES(?,?,?,?,?,?,?,?)",
                       ("synthetic-transport", self.source["id"], job["id"], body_id,
                        json.dumps(numeric), "running", research.memory.utc_now(), research.memory.utc_now()))
        return research.BookResearchClient(self.store, "synthetic-transport", "openai", "gpt-6.1-sol", "synthetic-test-secret")

    def test_round_two_receives_saved_feedback_ids_and_development_only_results(self):
        result = self.run_research()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(self.evaluator.calls), 2)
        first, second = result["strategies"]
        self.assertEqual(second["previous_feedback_ids"], [first["feedback_note_id"]])
        self.assertEqual(self.proposals[1]["feedback_ids"], [first["feedback_note_id"]])
        previous = self.proposals[1]["prior_attempts"]
        self.assertEqual(previous[0]["feedback"]["development"]["total_return"], .02)
        serialized = json.dumps(self.proposals[1])
        for sentinel in (987654321, 876543210, 765432109, 654321098, 543210987):
            self.assertNotIn(str(sentinel), serialized)
        self.assertEqual(previous[0]["feedback_id"], first["feedback_note_id"])
        parents = self.store.memory_detail(second["proposal_note_id"])["parents"]
        self.assertIn(first["feedback_note_id"], {item["id"] for item in parents})

    def test_deleted_source_during_request_discards_late_result_and_stops_followup(self):
        def deleting(instruction, data, schema):
            value, meta = self.requester(instruction, data, schema)
            self.store.delete_source(self.source["id"])
            return value, meta
        result = self.run_research(requester=deleting)
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.evaluator.calls, [])
        self.assertEqual(result["learning"], [])
        self.assertEqual(result["strategies"], [])
        self.assertEqual(result["api_summary"]["calls_failed"], 1)
        for marker in ("SOURCE_CONTENT_MARKER", "BOOK_TITLE_MARKER", "LEARNING_CONTENT_MARKER"):
            self.assertNotIn(marker, self.database_text())

    def test_edit_during_request_keeps_new_revision_and_no_stale_understanding(self):
        def editing(instruction, data, schema):
            value, meta = self.requester(instruction, data, schema)
            self.store.update_memory(self.note["id"], "NEW_REVISION_MARKER 趨勢條件修訂。")
            return value, meta
        result = self.run_research(requester=editing)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(len(self.requests), 1)
        current = self.store.memory_detail(self.note["id"])["memory"]
        self.assertEqual(current["revision"], 2)
        self.assertIn("NEW_REVISION_MARKER", current["text"])
        self.assertNotEqual(current["learning"]["status"], "ready")
        self.assertEqual(result["learning"], [])

    def test_completed_report_is_revoked_after_source_edit_but_numbers_survive(self):
        result = self.run_research()
        exported = {path: path.read_bytes() for path in (self.root / "research_history").rglob("*") if path.is_file()}
        self.assertTrue(exported)
        self.store.update_memory(self.note["id"], "修訂的條件。")
        revised = research.get_run(self.store, result["run_id"])
        self.assertEqual(revised["status"], "stale")
        self.assertEqual(revised["learning"], [])
        self.assertEqual(len(revised["strategies"]), 2)
        for item in revised["strategies"]:
            self.assertNotIn("hypothesis", item)
            self.assertNotIn("name", item)
            self.assertIn("strategy", item)
            self.assertIn("evaluation", item)
        for path, before in exported.items():
            self.assertEqual(path.read_bytes(), before)

    def test_source_deletion_scrubs_model_prose_and_retains_numeric_artifacts(self):
        result = self.run_research()
        exported = {path: path.read_bytes() for path in (self.root / "research_history").rglob("*") if path.is_file()}
        self.store.delete_source(self.source["id"])
        removed = research.get_run(self.store, result["run_id"])
        self.assertEqual(removed["status"], "deleted")
        self.assertEqual(removed["learning"], [])
        self.assertEqual(len(removed["strategies"]), 2)
        saved = self.database_text()
        for marker in ("SOURCE_CONTENT_MARKER", "BOOK_TITLE_MARKER", "LEARNING_CONTENT_MARKER",
                       "SUMMARY_CONTENT_MARKER", "MODEL_NAME_MARKER", "PROPOSAL_CONTENT_MARKER"):
            self.assertNotIn(marker, saved)
        for path, before in exported.items():
            self.assertEqual(path.read_bytes(), before)

    def test_exports_and_ledger_do_not_contain_model_prose_or_key(self):
        self.run_research()
        exported = "\n".join(path.read_text(encoding="utf-8") for path in (self.root / "research_history").rglob("*") if path.is_file())
        for marker in ("SOURCE_CONTENT_MARKER", "BOOK_TITLE_MARKER", "LEARNING_CONTENT_MARKER",
                       "SUMMARY_CONTENT_MARKER", "MODEL_NAME_MARKER", "PROPOSAL_CONTENT_MARKER", "synthetic-test-secret"):
            self.assertNotIn(marker, exported)
        self.assertNotIn("synthetic-test-secret", self.database_text())
        with closing(self.store._open()) as db:
            calls = [dict(row) for row in db.execute("SELECT * FROM knowledge_book_calls")]
        ledger = json.dumps(calls)
        self.assertNotIn("LEARNING_CONTENT_MARKER", ledger)
        self.assertNotIn("ignored", ledger)
        self.assertTrue(all(len(row["request_hash"]) == 64 for row in calls))

    def test_request_cap_is_reserved_before_transport_without_retry(self):
        result = self.run_research(max_calls=1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["api_summary"]["calls_reserved"], 1)
        self.assertEqual(self.evaluator.calls, [])

    def test_invalid_response_stops_with_single_charge_and_no_proposal(self):
        def invalid(instruction, data, schema):
            self.requests.append(deepcopy(data))
            return {"summary": "incomplete"}, {}
        result = self.run_research(requester=invalid)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["api_summary"]["calls_reserved"], 1)
        self.assertEqual(result["strategies"], [])
        self.assertEqual(self.evaluator.calls, [])

    def test_deletion_between_job_reservation_and_initial_run_cannot_restore_title(self):
        begin = self.store.begin_job
        def deleting(*args, **kwargs):
            job = begin(*args, **kwargs)
            self.store.delete_source(self.source["id"])
            return job
        with patch.object(self.store, "begin_job", side_effect=deleting):
            with self.assertRaises(ValueError):
                self.run_research()
        self.assertEqual(self.requests, [])
        self.assertNotIn("BOOK_TITLE_MARKER", self.database_text())

    def test_edit_between_feedback_and_evidence_does_not_attach_old_result_to_new_revision(self):
        original = research._derived
        def editing(store, run_id, parents, text, kind):
            item = original(store, run_id, parents, text, kind)
            if kind == "observation":
                store.update_memory(self.note["id"], "新版本，不應收到舊版研究結果。")
            return item
        with patch.object(research, "_derived", side_effect=editing):
            result = self.run_research()
        self.assertEqual(result["status"], "stale")
        self.assertEqual(len(self.evaluator.calls), 1)
        self.assertEqual(self.store.memory_detail(self.note["id"])["evidence"], [])

    def test_openai_transport_uses_strict_schema_and_redacts_key_without_raw_response_storage(self):
        client = self.seed_client()
        schema = {"type": "object", "properties": {"result": {"type": "string"}},
                  "required": ["result"], "additionalProperties": False}
        envelope = {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"result": "echo synthetic-test-secret"})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "vendor_text": "DROP_ME"},
            "raw_provider_metadata": "RAW_RESPONSE_MARKER"}
        with patch.object(chat, "_post_json", return_value=envelope) as send:
            value, metadata = client.request("Return JSON.", {"text": "UNSAVED_PROMPT_MARKER"}, schema)
        self.assertEqual(send.call_count, 1)
        endpoint, payload, headers = send.call_args.args
        self.assertEqual(endpoint, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer synthetic-test-secret")
        self.assertEqual(payload["max_completion_tokens"], research.MAX_OUTPUT_TOKENS)
        self.assertNotIn("max_tokens", payload)
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertTrue(payload["response_format"]["json_schema"]["strict"])
        self.assertEqual(payload["response_format"]["json_schema"]["schema"], schema)
        self.assertEqual(value["result"], "echo [redacted]")
        self.assertEqual(metadata["usage"], {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        for marker in ("synthetic-test-secret", "UNSAVED_PROMPT_MARKER", "RAW_RESPONSE_MARKER", "DROP_ME"):
            self.assertNotIn(marker, self.database_text())

    def test_two_dollar_cap_rejects_before_request_and_reserves_allowed_call_first(self):
        client = self.seed_client(cap=2.)
        with closing(self.store._open()) as db, db:
            db.execute("INSERT INTO knowledge_book_calls(run_id,request_hash,status,reserved_usd,created_at) VALUES(?,?,?,?,?)",
                       ("synthetic-transport", "0" * 64, "failed", 1.99, research.memory.utc_now()))
        with patch.object(chat, "_post_json") as blocked:
            with self.assertRaises(chat.ChatError):
                client.request("Return JSON.", {"text": "small"})
        blocked.assert_not_called()
        with closing(self.store._open()) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM knowledge_book_calls").fetchone()[0], 1)
            db.execute("UPDATE knowledge_book_calls SET reserved_usd=1.8")
        def sending(*args):
            with closing(self.store._open()) as db:
                rows = db.execute("SELECT status,reserved_usd FROM knowledge_book_calls ORDER BY id").fetchall()
            self.assertEqual(rows[-1]["status"], "reserved")
            self.assertEqual(len(rows), 2)
            self.assertGreater(rows[-1]["reserved_usd"], 0)
            self.assertLessEqual(sum(row["reserved_usd"] for row in rows), 2.)
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"result":"ok"}'}}]}
        with patch.object(chat, "_post_json", side_effect=sending) as allowed:
            client.request("Return JSON.", {"text": "small"})
        self.assertEqual(allowed.call_count, 1)

    def test_preflight_failure_occurs_before_job_or_paid_request(self):
        class MissingDataEvaluator:
            def preflight(self):
                raise ValueError("Synthetic frozen data mismatch")
        with self.assertRaises(ValueError):
            self.run_research(evaluator=MissingDataEvaluator())
        self.assertEqual(self.requests, [])
        with closing(self.store._open()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM knowledge_jobs").fetchone()[0], 0)
        self.assertEqual(research.list_runs(self.store), [])

    def test_simultaneous_same_source_run_is_rejected_before_second_request(self):
        attempted = False
        def competing(instruction, data, schema):
            nonlocal attempted
            if not attempted:
                attempted = True
                with self.assertRaises(ValueError):
                    self.run_research(requester=lambda *args: self.fail("Concurrent research must not call model"))
            return self.requester(instruction, data, schema)
        result = self.run_research(requester=competing)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(research.list_runs(self.store)), 1)
        with closing(self.store._open()) as db:
            jobs = [row[0] for row in db.execute("SELECT status FROM knowledge_jobs")]
        self.assertEqual(jobs.count("running"), 0)
        self.assertIn("cancelled", jobs)

    def test_provider_error_is_single_attempt_with_failed_reserved_ledger(self):
        with patch.object(chat, "_post_json", side_effect=chat.ChatError("Synthetic safe provider error")) as send:
            result = self.run_research(requester=None)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["api_summary"]["calls_reserved"], 1)
        self.assertEqual(result["api_summary"]["calls_failed"], 1)
        self.assertEqual(self.evaluator.calls, [])

    def test_unexpected_evaluator_errors_cancel_run_and_allow_new_source_research(self):
        for error_type in (AssertionError, RuntimeError):
            with self.subTest(error_type=error_type.__name__):
                with patch.object(self.evaluator, "evaluate_strategy", side_effect=error_type("UNSAFE_EVALUATOR_ERROR_MARKER")):
                    result = self.run_research()
                self.assertEqual(result["status"], "failed")
                self.assertNotIn("UNSAFE_EVALUATOR_ERROR_MARKER", result["error"])
                self.assertNotIn("UNSAFE_EVALUATOR_ERROR_MARKER", self.database_text())
                with closing(self.store._open()) as db:
                    row = db.execute("SELECT j.status FROM knowledge_jobs j JOIN knowledge_book_runs r ON r.job_id=j.id WHERE r.run_id=?",
                                     (result["run_id"],)).fetchone()
                self.assertEqual(row[0], "cancelled")
                retry = self.run_research()
                self.assertEqual(retry["status"], "complete")
                self.assertNotEqual(retry["run_id"], result["run_id"])

    def test_failing_progress_callback_cannot_strand_run_or_rethrow_during_error_notice(self):
        def broken_progress(message):
            raise RuntimeError("UNSAFE_CALLBACK_ERROR_MARKER")
        result = self.run_research(progress=broken_progress)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["api_summary"]["calls_reserved"], 0)
        self.assertNotIn("UNSAFE_CALLBACK_ERROR_MARKER", self.database_text())
        with closing(self.store._open()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM knowledge_jobs WHERE status='running'").fetchone()[0], 0)
        retry = self.run_research()
        self.assertEqual(retry["status"], "complete")


if __name__ == "__main__":
    unittest.main()
