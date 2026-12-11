"""Real local tools + synthetic model actions; never call a remote service."""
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
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import task_runner as runner
from early_winter.workbench.task_store import TaskLedger


KEY = "test-credential-only-never-a-real-key"


def action(name, arguments, ident="call_1"):
    return {"kind": "tool", "name": name, "arguments": arguments, "call_id": ident,
            "usage": {"input_tokens": 100, "output_tokens": 20}}


def report(identifier="K1", text=None):
    return action("save_research_result", {
        "title": "資本開支研究", "text": text or f"原文要求檢查資本開支與現金回收。[{identifier}]",
        "citations": [identifier], "gaps": ["本次尚未取得公司的最新財報。"]}, "save_1")


class ResearchTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.knowledge = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.source = self.knowledge.import_source("method.txt",
            "PRIVATE-SOURCE-MARKER 資本開支必須檢查現金流與付款來源，不可把投資當成已回收現金。".encode(), "方法")
        self.note = self.knowledge.source_detail(self.source["id"])["memories"][0]
        self.options = dict(provider_id="openai", model="gpt-6.1-sol", api_key=KEY,
                            source_ids=[self.source["id"]], retrieval_mode="bm25", background=False)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def scripted(self, responses):
        captured = []
        def step(*args):
            captured.append(deepcopy(args))
            item = responses[len(captured)-1]
            return item(*args) if callable(item) else deepcopy(item)
        return step, captured

    def search(self):
        return action("search_knowledge", {"query": "資本開支 現金流", "limit": 3})

    def start(self, step, **changes):
        return runner.start_task(self.knowledge, "用已選方法研究資本開支與現金流的關係。",
                                 model_step=step, **{**self.options, **changes})

    def test_real_retrieval_to_cited_saved_draft_and_no_requests_on_read(self):
        step, calls = self.scripted([self.search(), report("K" + str(self.note["id"]))])
        task = self.start(step)
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["steps_used"], 2)
        self.assertEqual(task["result"]["review_status"], "draft")
        self.assertEqual(task["result"]["citations"], ["K" + str(self.note["id"])])
        self.assertTrue(any(e["name"] == "save_research_result" and e["status"] == "completed" for e in task["events"]))
        self.assertIn("PRIVATE-SOURCE-MARKER", calls[1][3][-1]["content"])
        for _ in range(3):
            self.assertEqual(runner.get_task(self.knowledge, task["id"])["status"], "completed")
            runner.list_tasks(self.knowledge)
        self.assertEqual(len(calls), 2)
        with closing(self.knowledge._open()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM runs WHERE kind='research_task'").fetchone()[0], 1)
            self.assertNotIn(KEY, " ".join(row[0] for row in db.execute("SELECT body FROM runs")))

    def test_deleted_source_revokes_objective_history_and_result(self):
        step, _ = self.scripted([self.search(), report("K" + str(self.note["id"]))])
        task = self.start(step)
        self.knowledge.delete_source(self.source["id"])
        stale = runner.get_task(self.knowledge, task["id"])
        self.assertEqual(stale["status"], "stale")
        self.assertIsNone(stale["result"])
        self.assertEqual(stale["events"], [])
        with closing(self.knowledge._open()) as db:
            saved = " ".join(row[0] for row in db.execute("SELECT body FROM runs"))
            self.assertNotIn("PRIVATE-SOURCE-MARKER", saved)
            self.assertNotIn("用已選方法研究", saved)

    def test_native_responses_adapter_executes_real_tools_and_replays_receipt(self):
        from early_winter.workbench import chat
        actions = [self.search(), report("K" + str(self.note["id"]))]
        requests = []

        def post(endpoint, payload, headers):
            requests.append(deepcopy(payload))
            self.assertTrue(endpoint.endswith("/responses"))
            self.assertFalse(payload["store"])
            chosen = actions[len(requests) - 1]
            if len(requests) == 2:
                receipt = next(item for item in payload["input"] if item.get("type") == "function_call_output")
                self.assertEqual(receipt["call_id"], actions[0]["call_id"])
                self.assertIn("PRIVATE-SOURCE-MARKER", receipt["output"])
                self.assertEqual(next(item for item in payload["input"] if item.get("type") == "reasoning")["encrypted_content"],
                                 "synthetic-opaque-continuation")
            return {"status": "completed", "output": [
                {"type": "reasoning", "id": "rs_" + str(len(requests)),
                 "encrypted_content": "synthetic-opaque-continuation", "summary": []},
                {"type": "function_call", "id": "fc_" + str(len(requests)),
                 "call_id": chosen["call_id"], "name": chosen["name"],
                 "arguments": json.dumps(chosen["arguments"], ensure_ascii=False), "status": "completed"}],
                "usage": {"input_tokens": 30, "output_tokens": 10}}

        with patch.object(chat, "_post_json", side_effect=post):
            task = self.start(None)
            self.assertEqual(task["status"], "completed", task)
            self.assertEqual(task["result"]["citations"], ["K" + str(self.note["id"])])
            self.assertEqual(runner.get_task(self.knowledge, task["id"])["status"], "completed")
        self.assertEqual(len(requests), 2)
        self.assertNotIn("synthetic-opaque-continuation", json.dumps(task))

    def test_source_change_during_model_call_rejects_late_action(self):
        def changed(*args):
            self.knowledge.update_memory(self.note["id"], "修改後的來源內容", expected_revision=self.note["revision"])
            return self.search()
        step, calls = self.scripted([changed])
        task = self.start(step)
        self.assertEqual(task["status"], "stale")
        self.assertEqual(len(calls), 1)

    def test_pause_settles_paid_response_without_executing_tool_resume_reuses_it(self):
        def paused(*args):
            ident = TaskLedger(self.knowledge).identifiers()[0]
            runner.cancel_task(self.knowledge, ident)
            return self.search()
        first, calls = self.scripted([paused])
        task = self.start(first)
        self.assertEqual(task["status"], "paused")
        self.assertTrue(task["resumable"])
        self.assertEqual(len(task["events"]), 1)
        second, continued = self.scripted([report("K" + str(self.note["id"]))])
        done = runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False, model_step=second)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(continued), 1)
        self.assertEqual(done["steps_used"], 2)

    def test_budget_stops_without_fabricating_result(self):
        actions = [action("search_knowledge", {"query": q, "limit": 2}, str(i))
                   for i, q in enumerate(("資本開支", "現金流", "付款來源"))]
        step, calls = self.scripted(actions)
        task = self.start(step, max_steps=3)
        self.assertEqual(task["status"], "incomplete")
        self.assertEqual(task["error_code"], "budget_exhausted")
        self.assertEqual(len(calls), 3)
        self.assertIsNone(task["result"])

    def test_method_execution_receipt_can_be_cited_without_hiding_missing_inputs(self):
        eid = "K" + str(self.note["id"])
        execute = action("run_method_checks", {"mode": "execute", "sector": "ai_infrastructure",
            "method_ids": ["wk04"], "evidence_ids": [eid], "inputs_json": "{}"}, "method_1")
        saved = action("save_research_result", {"title": "方法檢查", "text": f"原文要求核對現金流。[{eid}]\n方法執行後仍缺公司模型，不能完成數值分析。[M1]",
            "citations": [eid, "M1"], "gaps": ["缺少有來源的公司財務模型。"]}, "save_2")
        step, _ = self.scripted([self.search(), execute, saved])
        task = self.start(step)
        self.assertEqual(task["status"], "completed", task)
        receipt = next(source for source in task["result"]["sources"] if source["id"] == "M1")
        self.assertEqual(receipt["kind"], "method_result")
        self.assertEqual(receipt["evidence_ids"], [eid])

    def test_external_search_and_planning_share_request_budget(self):
        from early_winter.workbench.task_tools import ResearchTools
        searches = []
        def searcher(query, **kwargs):
            searches.append(query)
            return {"sources": [], "usage": {"input_tokens": 40, "output_tokens": 10}, "warnings": []}
        def factory(*args, **kwargs):
            return ResearchTools(*args, **kwargs, searcher=searcher)
        actions = [action("search_external_evidence", {"query": query}, "s" + str(index))
                   for index, query in enumerate(["現金流原文", "資本開支公告"])]
        actions.append(action("save_research_result", {"title": "資料缺口", "text": "本次搜尋未取得可引用資料。",
            "citations": [], "gaps": ["需要公司官方資料。"]}, "save_3"))
        step, _ = self.scripted(actions)
        task = self.start(step, source_ids=[], search_enabled=True, search_api_key="fake-search-key",
                          max_steps=5, tools_factory=factory)
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["steps_used"], 5)
        self.assertEqual(task["search_calls"], 2)
        self.assertEqual(len(searches), 2)
        self.assertEqual([e["usage"].get("input_tokens") for e in task["events"] if e["name"] == "search_external_evidence"], [40, 40])

    def test_failed_search_is_shown_failed_and_can_save_evidence_gap(self):
        from early_winter.workbench.task_tools import ResearchTools
        def searcher(*args, **kwargs):
            raise RuntimeError("do not expose " + KEY)
        def factory(*args, **kwargs):
            return ResearchTools(*args, **kwargs, searcher=searcher)
        step, _ = self.scripted([action("search_external_evidence", {"query": "缺失證據"}),
            action("save_research_result", {"title": "未取得證據", "text": "本次搜尋失敗，不能支持事件結論。",
                "citations": [], "gaps": ["搜尋未完成。"]}, "save_4")])
        task = self.start(step, source_ids=[], search_enabled=True, search_api_key="fake-search-key", tools_factory=factory)
        self.assertEqual(task["status"], "completed", task)
        event = next(item for item in task["events"] if item["name"] == "search_external_evidence")
        self.assertEqual(event["status"], "failed")
        self.assertNotIn(KEY, json.dumps(task))

    def test_repeated_identical_call_uses_cache_then_stops(self):
        step, calls = self.scripted([self.search()] * 3)
        task = self.start(step)
        self.assertEqual(task["error_code"], "no_progress")
        self.assertEqual(len(calls), 3)
        tools = [event for event in task["events"] if event["kind"] == "tool"]
        self.assertEqual([item["status"] for item in tools], ["completed", "cached", "cached"])

    def test_unknown_tool_and_disabled_search_never_execute(self):
        step, calls = self.scripted([
            action("exec_shell", {"command": "DO_NOT_EXECUTE"}),
            action("search_external_evidence", {"query": "secret network request"}),
            action("save_research_result", {"title": "範圍限制", "text": "目前沒有可用證據。",
                "citations": [], "gaps": ["網絡補證未啟用。"]}, "save_2")])
        task = self.start(step, source_ids=[])
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["search_calls"], 0)
        self.assertTrue(all(not any(t["name"] == "search_external_evidence" for t in call[4]) for call in calls))
        self.assertEqual([e["status"] for e in task["events"] if e["kind"] == "tool"][:2], ["unavailable", "unavailable"])

    def test_invalid_citation_is_rejected_then_model_can_repair(self):
        step, calls = self.scripted([self.search(), report("K99999"), report("K" + str(self.note["id"]))])
        task = self.start(step)
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual(task["result"]["citations"], ["K" + str(self.note["id"])])
        self.assertIn('"status":"error"', calls[2][3][-1]["content"])

    def test_plain_final_answer_is_not_marked_as_saved(self):
        step, _ = self.scripted([{"kind": "final", "text": "我已完成並保存研究。", "usage": {}}])
        task = self.start(step)
        self.assertEqual(task["status"], "incomplete")
        self.assertEqual(task["error_code"], "draft_required")
        self.assertIsNone(task["result"])

    def test_model_failure_is_not_retried_or_leaked(self):
        def fail(*args):
            raise RuntimeError("remote error " + KEY)
        step, calls = self.scripted([fail])
        task = self.start(step)
        self.assertEqual(task["status"], "failed")
        self.assertFalse(task["resumable"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn(KEY, json.dumps(task))
        with closing(self.knowledge._open()) as db:
            self.assertNotIn(KEY, " ".join(row[0] for row in db.execute("SELECT body FROM runs")))

    def test_cancelled_plain_final_is_terminal_and_cannot_replay_bad_history(self):
        def final_after_stop(*args):
            ident = TaskLedger(self.knowledge).identifiers()[0]
            runner.cancel_task(self.knowledge, ident)
            return {"kind": "final", "text": "尚未保存。", "usage": {}}
        step, _ = self.scripted([final_after_stop])
        task = self.start(step)
        self.assertEqual(task["status"], "incomplete")
        self.assertFalse(task["resumable"])
        self.assertEqual(task["error_code"], "draft_required")

    def test_failure_keeps_numeric_usage(self):
        from early_winter.workbench.task_model import TaskModelError
        def truncated(*args):
            raise TaskModelError("truncated", usage={"input_tokens": 90, "output_tokens": 4096})
        step, _ = self.scripted([truncated])
        task = self.start(step)
        self.assertEqual(task["events"][0]["usage"], {"input_tokens": 90, "output_tokens": 4096})

    def test_paused_orphan_remote_call_is_not_resumable(self):
        def paused(*args):
            ident = TaskLedger(self.knowledge).identifiers()[0]
            runner.cancel_task(self.knowledge, ident)
            return self.search()
        step, _ = self.scripted([paused])
        task = self.start(step)
        def lost(row, body):
            body["events"][-1]["status"] = "running"
            body["pending"] = None
        TaskLedger(self.knowledge).mutate(task["id"], lost)
        current = runner.get_task(self.knowledge, task["id"])
        self.assertEqual(current["status"], "interrupted")
        self.assertEqual(current["error_code"], "uncertain_request")
        self.assertFalse(current["resumable"])

    def test_echoed_credentials_are_removed_from_managed_draft(self):
        step, _ = self.scripted([self.search(), report("K" + str(self.note["id"]),
            f"測試內容 {KEY}。[K{self.note['id']}]")])
        task = self.start(step)
        self.assertEqual(task["status"], "completed")
        self.assertNotIn(KEY, task["result"]["text"])

    def test_orphaned_remote_reservation_cannot_be_reissued_by_resume(self):
        def paused(*args):
            ident = TaskLedger(self.knowledge).identifiers()[0]
            runner.cancel_task(self.knowledge, ident)
            return self.search()
        step, _ = self.scripted([paused])
        task = self.start(step)
        ledger = TaskLedger(self.knowledge)
        def orphan(row, body):
            row.update(status="running", owner_pid=0, owner_token="lost")
            body["pending"] = None
            body["events"][-1]["status"] = "running"
        ledger.mutate(task["id"], orphan)
        current = runner.get_task(self.knowledge, task["id"])
        self.assertEqual(current["status"], "interrupted")
        self.assertFalse(current["resumable"])
        self.assertIn("結果未確認", current["error_message"])
        with self.assertRaises(ValueError):
            runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False)


if __name__ == "__main__":
    unittest.main()
