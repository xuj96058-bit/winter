"""Actual upstream recursion + isolated Earlywinter tools, with fake API replies."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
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
from early_winter.workbench import research_api as channel
from early_winter.workbench import research_experiment_store as snapshots
from early_winter.workbench import research_harness as configs
from early_winter.workbench import research_harness2 as bridge
from early_winter.workbench import task_model
from early_winter.workbench.task_store import TaskLedger


KEY = "synthetic-harness-in-memory-credential"


def payload(text="unit request"):
    return {"model": "gpt-6.1-sol", "input": text, "service_tier": "default", "max_output_tokens": 4096}


def model_action(name, args, identifier):
    return {"kind": "tool", "name": name, "arguments": args, "call_id": identifier,
            "usage": {"input_tokens": 100, "output_tokens": 20}}


class FakeAPI:
    """Structured fake channel; model rollouts still use actual local tools."""
    model = "gpt-6.1-sol"
    _key = KEY

    def __init__(self, root):
        self.budget = channel.Budget(Path(root) / "budget.json", max_usd=100, max_requests=100)
        self.model_calls = []
        self.submissions = []

    def _charge(self, text, label):
        receipt = self.budget.reserve(payload(text), label)
        self.budget.settle(receipt, {"input_tokens": 100, "output_tokens": 20})

    def step(self, provider_id, model, key, messages, definitions):
        if (provider_id, model, key) != ("openai", self.model, self._key):
            raise AssertionError("unexpected channel identity")
        self.model_calls.append(deepcopy(messages))
        self._charge(json.dumps(messages, ensure_ascii=False), "mock-research")
        observed = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if not observed:
            return model_action("search_knowledge", {"query": "Demand revenue", "limit": 2}, "find")
        evidence = next((result["evidence"] for result in observed if result.get("evidence")), None)
        if not evidence:
            raise AssertionError("real knowledge search did not return evidence")
        identifier = evidence[0]["id"]
        return model_action("save_research_result", {"title": "公司研究",
            "text": "原文記載收入為 100，尚缺後續資料。[" + identifier + "]",
            "citations": [identifier], "gaps": ["缺少下一期正式公告。"]}, "save")

    def submit(self, name, properties, prompt, *, system, label):
        self.submissions.append({"name": name, "label": label, "prompt": prompt, "system": system})
        self._charge(prompt, label)
        if name == "submit_experience":
            return {"cue": "公司事件研究", "lesson": "先列證據缺口。", "evidence": "base/find 與 agg1/find",
                    "limitations": "只有單一試驗，尚未獨立驗收。"}
        return {"research_guidance": "先列待核對的證據缺口。",
                "tool_guidance": "搜尋後讀取工具實際回覆，再決定是否需要原文。",
                "method_guidance": "數字須核對期間與單位，缺資料時保留缺口。",
                "notes": "依 base/find 的觀察提出先列缺口的假設；可能增加步驟，需再驗收。"}


class HarnessIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="harness2-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.knowledge = KnowledgeStore(self.root / "origin.db")
        self.source = self.knowledge.import_source("method.txt", b"Demand revenue evidence. Revenue 100. Gross profit 40.", "Method")
        self.note = self.knowledge.source_detail(self.source["id"])["memories"][0]
        self.asof = datetime.now(timezone.utc).isoformat()
        self.manifest = snapshots.create_snapshot(self.root / "fixtures", self.knowledge,
            [self.source["id"]], as_of=self.asof, case_id="event1", objective="Research demand revenue.")
        self.snapshot_dir = Path(self.manifest["snapshot_dir"])
        self.api = FakeAPI(self.root)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def adapter(self, name="manual"):
        return bridge.ResearchAdapter(self.snapshot_dir, self.root / name, api=self.api,
            model_step=self.api.step, experiment_id=name)

    def digest(self, path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def test_real_upstream_step_has_four_rollouts_three_stages_and_sealed_configs(self):
        original_hash = self.digest(self.knowledge.path)
        snapshot_hash = self.digest(self.snapshot_dir / "knowledge.sqlite3")
        report = bridge.run_experiment(self.snapshot_dir, self.root / "experiment1", api=self.api,
            model_step=self.api.step, submit=self.api.submit, reflect=False)
        self.assertEqual(report["status"], "candidate_ready", report)
        self.assertEqual(len(report["recursion"]["stages"]), 3)
        self.assertTrue(all(not stage["fell_back"] for stage in report["recursion"]["stages"]), report)
        self.assertEqual(len(self.api.submissions), 3)
        self.assertEqual(len(self.api.model_calls), 8)
        rollout_dirs = sorted((self.root / "experiment1" / "rollouts").iterdir())
        self.assertEqual(len(rollout_dirs), 4)
        config_ids = []
        for run_dir in rollout_dirs:
            trace = json.loads((run_dir / "trace.json").read_text(encoding="utf-8"))
            self.assertEqual(trace["status"], "completed")
            self.assertEqual([a["action"] for a in trace["actions"]], ["search_knowledge", "save_research_result"])
            clone = KnowledgeStore(run_dir / "knowledge.sqlite3")
            record, body = TaskLedger(clone).load(trace["task_id"])
            sealed = configs.validate_execution(body["harness"])
            self.assertEqual(sealed["config"]["id"], trace["harness_id"])
            config_ids.append(sealed["config"]["id"])
            self.assertEqual(sealed["experiment_id"], "experiment1")
            self.assertEqual(len(TaskLedger(clone).identifiers()), 1)
        self.assertIn(configs.freeze_config()["id"], config_ids)
        self.assertGreater(len(set(config_ids)), 1)
        self.assertEqual(original_hash, self.digest(self.knowledge.path))
        self.assertEqual(snapshot_hash, self.digest(self.snapshot_dir / "knowledge.sqlite3"))
        self.assertEqual(report["quality_claim"], "not_independently_verified")
        self.assertEqual(report["promotion"], "not_requested")
        self.assertTrue(bridge._upstream("core.recursion").__file__.startswith(str(bridge.VENDOR)))
        for path in (self.root / "experiment1").rglob("*.json"):
            self.assertNotIn(KEY, path.read_text(encoding="utf-8"))

    def test_different_run_ids_are_isolated_and_repeated_id_never_calls_model(self):
        adapter = self.adapter()
        one = adapter.execute("event1", None, "one")
        two = adapter.execute("event1", None, "two")
        calls = len(self.api.model_calls)
        self.assertEqual(adapter.execute("event1", None, "one"), one)
        self.assertEqual(len(self.api.model_calls), calls)
        self.assertNotEqual(one, two)
        with closing(sqlite3.connect(one / "knowledge.sqlite3")) as db, db:
            db.execute("INSERT INTO state(key,value) VALUES('isolated_marker','only-one')")
        for path in (two / "knowledge.sqlite3", self.knowledge.path, self.snapshot_dir / "knowledge.sqlite3"):
            with closing(sqlite3.connect(path)) as db:
                self.assertIsNone(db.execute("SELECT value FROM state WHERE key='isolated_marker'").fetchone())

    def test_missing_or_uncertain_execution_receipts_never_resend(self):
        adapter = self.adapter()
        path = adapter.execute("event1", None, "one")
        calls = len(self.api.model_calls)
        execution = json.loads((path / "execution.json").read_text(encoding="utf-8"))
        (path / "execution.json").unlink()
        with self.assertRaises(ValueError):
            adapter.execute("event1", None, "one")
        execution["status"] = "running"
        channel.write_json(path / "execution.json", execution)
        with self.assertRaises(ValueError):
            adapter.execute("event1", None, "one")
        execution["status"] = "settled"
        channel.write_json(path / "execution.json", execution)
        (path / "trace.json").unlink()
        with self.assertRaises((ValueError, OSError)):
            adapter.execute("event1", None, "one")
        self.assertEqual(len(self.api.model_calls), calls)

    def test_failed_remote_outcome_is_retained_and_not_reexecuted(self):
        calls = []
        def failed(*args):
            calls.append(args)
            identifier = self.api.budget.reserve(payload(), "unknown-model-request")
            self.api.budget.settle(identifier, failed=True)
            raise RuntimeError("simulated unknown outcome")
        adapter = bridge.ResearchAdapter(self.snapshot_dir, self.root / "failed", api=self.api,
            model_step=failed, experiment_id="failed")
        path = adapter.execute("event1", None, "unknown")
        trace = adapter.read_run(path)
        self.assertEqual(trace["status"], "failed")
        self.assertTrue(trace["errors"]["uncertain_request"])
        self.assertIsNone(trace["usage"]["cost_usd"])
        self.assertFalse(adapter.delivered(path))
        self.assertEqual(adapter.execute("event1", None, "unknown"), path)
        self.assertEqual(len(calls), 1)

    def test_tampered_cached_trace_is_rejected_without_reexecuting(self):
        adapter = self.adapter()
        path = adapter.execute("event1", None, "one")
        calls = len(self.api.model_calls)
        trace = json.loads((path / "trace.json").read_text(encoding="utf-8"))
        trace["result"]["text"] = "modified after completion"
        channel.write_json(path / "trace.json", trace)
        with self.assertRaises(ValueError):
            adapter.execute("event1", None, "one")
        self.assertEqual(len(self.api.model_calls), calls)

    def test_changed_harness_identity_on_cached_run_is_rejected(self):
        adapter = self.adapter()
        adapter.execute("event1", None, "one")
        config = configs.freeze_config({**configs.validate_config(configs.freeze_config()),
            "name": "changed", "research_guidance": "先檢查來源。"})
        directory = bridge._upstream("core.tree").write_tree(bridge.surface(), bridge.config_tree(config), self.root / "changed", stubs=False)
        calls = len(self.api.model_calls)
        with self.assertRaises(ValueError):
            adapter.execute("event1", directory, "one")
        self.assertEqual(len(self.api.model_calls), calls)

    def test_off_surface_components_and_extra_proposal_fields_are_rejected(self):
        adapter = self.adapter()
        tree = bridge.config_tree(configs.freeze_config())
        tree["scripts/change_policy.py"] = "raise AssertionError('must never execute')"
        with self.assertRaises(ValueError):
            adapter.validate_tree(tree)
        directory = bridge._upstream("core.tree").write_tree(bridge.surface(), tree, self.root / "bad-tree", stubs=False)
        with self.assertRaises(ValueError):
            adapter.execute("event1", directory, "bad")
        self.assertEqual(self.api.model_calls, [])
        context = self.root / "editor-context"
        context.mkdir()
        (context / "request.md").write_text("Only three text guidance components.", encoding="utf-8")
        def bad_submit(*args, **kwargs):
            return {**self.api.submit(*args, **kwargs), "scripts": "not permitted"}
        proposer = bridge.ResponsesProposer(self.api, self.root / "proposals", configs.freeze_config(), submit=bad_submit)
        with self.assertRaises(bridge._upstream("core.proposer").ProposerError):
            proposer.call("Propose one change.", context, "bad-proposal")
        self.assertFalse((self.root / "proposals" / "bad-proposal").exists())

    def test_holdout_runs_never_reflect_or_enter_improvement_library(self):
        library_root = self.root / "experience"
        for split in ("holdout", "selection"):
            with self.assertRaises(ValueError):
                bridge.run_experiment(self.snapshot_dir, self.root / "holdout1", api=self.api,
                    model_step=self.api.step, submit=self.api.submit, library_root=library_root,
                    split=split, reflect=True)
        self.assertFalse((self.root / "holdout1").exists())
        self.assertEqual(self.api.submissions, [])
        self.assertEqual(self.api.model_calls, [])
        with self.assertRaises(ValueError):
            bridge.ExperienceStore(library_root).add(snapshot_dir=self.snapshot_dir, event_id="event1",
                harness=configs.freeze_config(), experience={"cue": "cue", "lesson": "lesson",
                    "evidence": "run/action", "limitations": "unverified"},
                experiment_id="holdout1", split="holdout")


class ResearchChannelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="research-budget-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def budget(self, **limits):
        return channel.Budget(self.root / "budget.json", **limits)

    def definition(self):
        return {"type": "function", "name": "submit_result", "description": "Submit result", "parameters": {
            "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"],
            "additionalProperties": False}}

    def response(self, *, usage=None):
        result = {"status": "completed", "output": [{"type": "function_call", "id": "fc_1",
            "call_id": "call_1", "name": "submit_result", "arguments": '{"text":"done"}', "status": "completed"}]}
        if usage is not None:
            result["usage"] = usage
        return result

    def call(self, api):
        return api("openai", api.model, KEY, [{"role": "user", "content": "Test request."}], [self.definition()])

    def test_unknown_usage_preserves_reservation_and_does_not_retry(self):
        budget = self.budget()
        calls = []
        def transport(*args):
            calls.append(args)
            return self.response()
        api = channel.ResearchAPI(KEY, budget, transport=transport)
        self.assertEqual(self.call(api)["arguments"], {"text": "done"})
        self.assertEqual(len(calls), 1)
        summary = budget.summary()
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["unknown_requests"], 1)
        entry = json.loads(budget.path.read_text(encoding="utf-8"))["entries"][0]
        self.assertEqual(entry["charged_upper_usd"], entry["reserved_usd"])
        self.assertGreater(entry["charged_upper_usd"], 0)
        self.assertNotIn(KEY, budget.path.read_text(encoding="utf-8"))

    def test_transport_failure_is_one_attempt_with_unknown_cost(self):
        budget = self.budget()
        calls = []
        def transport(*args):
            calls.append(args)
            raise RuntimeError("simulated transport failure " + KEY)
        api = channel.ResearchAPI(KEY, budget, transport=transport)
        with self.assertRaises(task_model.TaskModelError) as raised:
            self.call(api)
        self.assertNotIn(KEY, str(raised.exception))
        self.assertEqual(len(calls), 1)
        self.assertEqual(budget.summary()["unknown_requests"], 1)

    def test_request_budget_prevents_second_network_request(self):
        budget = self.budget(max_requests=1)
        calls = []
        def transport(*args):
            calls.append(args)
            return self.response(usage={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40})
        api = channel.ResearchAPI(KEY, budget, transport=transport)
        self.call(api)
        with self.assertRaises(channel.BudgetExceeded):
            self.call(api)
        self.assertEqual(len(calls), 1)
        self.assertEqual(budget.summary()["requests"], 1)

    def test_usd_budget_rejects_before_transport(self):
        budget = self.budget(max_usd=0.00001)
        api = channel.ResearchAPI(KEY, budget, transport=lambda *args: self.fail("transport must not run"))
        with self.assertRaises(channel.BudgetExceeded):
            self.call(api)
        self.assertEqual(budget.summary()["requests"], 0)

    def test_overrun_blocks_later_requests_and_receipt_settles_only_once(self):
        budget = self.budget()
        identifier = budget.reserve(payload(), "test")
        budget.settle(identifier, {"input_tokens": 300000, "output_tokens": 20})
        with self.assertRaises(channel.BudgetExceeded):
            budget.reserve(payload(), "later")
        with self.assertRaises(ValueError):
            budget.settle(identifier, {"input_tokens": 1, "output_tokens": 1})

    def test_credentials_are_rejected_in_context_and_never_persisted(self):
        budget = self.budget()
        api = channel.ResearchAPI(KEY, budget, transport=lambda *args: self.fail("transport must not run"))
        with self.assertRaises(ValueError):
            api("openai", api.model, KEY, [{"role": "user", "content": "echo " + KEY}], [self.definition()])
        self.assertEqual(budget.summary()["requests"], 0)
        self.assertNotIn(KEY, budget.path.read_text(encoding="utf-8"))

    def test_submit_uses_actual_native_function_schema_and_restores_label(self):
        budget = self.budget()
        calls = []
        def transport(endpoint, request, headers):
            calls.append(deepcopy(request))
            self.assertEqual(request["tools"][0]["type"], "function")
            self.assertEqual(request["tools"][0]["name"], "submit_result")
            self.assertFalse(request["tools"][0]["parameters"]["additionalProperties"])
            return self.response(usage={"input_tokens": 30, "output_tokens": 10})
        api = channel.ResearchAPI(KEY, budget, transport=transport)
        result = api.submit("submit_result", {"text": {"type": "string"}}, "Return a result.",
                            system="Use the requested tool.", label="improver:test")
        self.assertEqual(result, {"text": "done"})
        self.assertEqual(api.label, "research")
        self.assertEqual(len(calls), 1)
        self.assertNotIn(KEY, budget.path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
