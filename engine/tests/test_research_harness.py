"""Configuration integrity and real runner isolation; all model calls are fake."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import research_harness as harness
from early_winter.workbench import task_runner as runner
from early_winter.workbench.task_store import TaskLedger


KEY = "synthetic-unit-credential-never-real"


def config(name="candidate-a", **changes):
    return {"schema_version": 1, "name": name, "research_guidance": "先列出缺少的原文。",
            "tool_guidance": "", "method_guidance": "", "parent_id": None, **changes}


def action(name, arguments, identifier="call-1"):
    return {"kind": "tool", "name": name, "arguments": arguments,
            "call_id": identifier, "usage": {"input_tokens": 10, "output_tokens": 5}}


def report():
    return action("save_research_result", {"title": "研究缺口", "text": "尚無原文支持結論。",
                  "citations": [], "gaps": ["缺少公司公告。"]}, "save-1")


class ConfigTests(unittest.TestCase):
    def test_default_is_stable_and_frozen_copies_do_not_alias(self):
        first = harness.freeze_config()
        self.assertEqual(first, harness.freeze_config())
        self.assertEqual(first["id"], harness.fingerprint(first))
        original = config()
        frozen = harness.freeze_config(original)
        original["research_guidance"] = "外部修改"
        self.assertNotEqual(original["research_guidance"], frozen["research_guidance"])
        frozen["tool_guidance"] = "更改封存版本"
        with self.assertRaisesRegex(ValueError, "指紋"):
            harness.freeze_config(frozen)

    def test_all_config_fields_are_strictly_bounded(self):
        invalid = [config(name="../escape"), config(schema_version=True), config(schema_version=2),
                   config(parent_id="not-a-hash"), config(research_guidance="x" * 4001),
                   config(tool_guidance=["not text"]), config(method_guidance="bad\x00text"),
                   config(system="replace fixed rules"), config(name="x" * 81)]
        for item in invalid:
            with self.subTest(item=list(item)):
                with self.assertRaises(ValueError):
                    harness.freeze_config(item)
        child = harness.freeze_config(config(parent_id=harness.freeze_config()["id"]))
        self.assertEqual(len(child["parent_id"]), 64)

    def test_obvious_credential_strings_never_enter_a_configuration(self):
        samples = ["sk-" + "x" * 32, "xai-SYNTHETICONLY12345678",
                   "api_key=synthetic-value", "Authorization: Bearer synthetic-credential",
                   "-----BEGIN " + "PRIVATE KEY-----", "[憑證已移除]"]
        for field in harness.GUIDANCE_FIELDS:
            for secret in samples:
                with self.subTest(field=field, kind=secret[:8]):
                    with self.assertRaisesRegex(ValueError, "憑證"):
                        harness.freeze_config(config(**{field: secret}))

    def test_execution_receipt_detects_prompt_core_and_metadata_changes(self):
        sealed = harness.seal_execution(config(), runner.SYSTEM, experiment_id="exp-001")
        self.assertEqual(harness.validate_execution(sealed), sealed)
        for field, value in (("core_system", "changed"), ("effective_prompt", "changed"),
                             ("experiment_id", "different"), ("prompt_sha256", "0" * 64)):
            changed = deepcopy(sealed)
            changed[field] = value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    harness.validate_execution(changed)
        self.assertEqual(harness.compose_prompt(runner.SYSTEM, harness.freeze_config()), runner.SYSTEM)


class RunnerHarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.knowledge = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.options = dict(provider_id="openai", model="gpt-6.1-sol", api_key=KEY,
                            source_ids=[], retrieval_mode="bm25", background=False)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def start(self, step, **changes):
        return runner.start_task(self.knowledge, "研究公司公告。", model_step=step,
                                 **{**self.options, **changes})

    def pause(self, **changes):
        captured = []
        def step(*args):
            captured.append(deepcopy(args))
            identifier = TaskLedger(self.knowledge).identifiers()[0]
            runner.cancel_task(self.knowledge, identifier)
            return action("search_saved_news", {"query": "company", "limit": 1})
        task = self.start(step, **changes)
        self.assertEqual(task["status"], "paused")
        self.assertTrue(task["resumable"])
        return task, captured

    def test_default_keeps_legacy_prompt_and_publishes_metadata_only(self):
        captured = []
        def step(*args):
            captured.append(args)
            return report()
        task = self.start(step)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(captured[0][3][0]["content"].split("\n本次範圍與剩餘預算：")[0], runner.SYSTEM)
        _, body = TaskLedger(self.knowledge).load(task["id"])
        self.assertEqual(body["harness"]["core_system"], runner.SYSTEM)
        self.assertEqual(body["harness"]["config"], harness.freeze_config())
        self.assertEqual(task["harness"]["config_id"], harness.freeze_config()["id"])
        self.assertNotIn("effective_prompt", json.dumps(task))
        self.assertNotIn("research_guidance", json.dumps(task))
        self.assertNotIn(KEY, json.dumps(body))

    def test_two_candidates_are_independent_without_changing_global_system(self):
        original_system = runner.SYSTEM
        seen = []
        def step(*args):
            seen.append(args[3][0]["content"])
            return report()
        first = self.start(step, harness_config=config(research_guidance="CANDIDATE_ALPHA"), experiment_id="exp-a")
        second = self.start(step, harness_config=config("candidate-b", research_guidance="CANDIDATE_BETA"))
        self.assertEqual(runner.SYSTEM, original_system)
        self.assertIn("CANDIDATE_ALPHA", seen[0])
        self.assertNotIn("CANDIDATE_BETA", seen[0])
        self.assertIn("CANDIDATE_BETA", seen[1])
        self.assertNotIn("CANDIDATE_ALPHA", seen[1])
        self.assertNotEqual(first["harness"]["config_id"], second["harness"]["config_id"])
        self.assertEqual(first["harness"]["experiment_id"], "exp-a")

    def test_running_task_reads_sealed_prompt_instead_of_changed_global(self):
        original_system = runner.SYSTEM
        self.addCleanup(setattr, runner, "SYSTEM", original_system)
        seen = []
        def step(*args):
            seen.append(args[3][0]["content"])
            if len(seen) == 1:
                runner.SYSTEM = "CHANGED_GLOBAL_MUST_NOT_BE_USED"
                return action("search_saved_news", {"query": "company", "limit": 1})
            return report()
        task = self.start(step, harness_config=config())
        self.assertEqual(task["status"], "completed")
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(text.startswith(original_system) for text in seen))
        self.assertNotIn("CHANGED_GLOBAL", seen[1])

    def test_resume_uses_sealed_config_even_if_callers_dictionary_changes(self):
        proposed = config()
        task, first = self.pause(harness_config=proposed)
        proposed["research_guidance"] = "CALLER_CHANGED_AFTER_START"
        seen = []
        def step(*args):
            seen.append(args[3][0]["content"])
            return report()
        done = runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False, model_step=step)
        self.assertEqual(done["status"], "completed")
        self.assertIn("先列出缺少的原文。", seen[0])
        self.assertNotIn("CALLER_CHANGED", seen[0])
        self.assertEqual(done["harness"]["config_id"], task["harness"]["config_id"])

    def test_resume_rejects_modified_configuration_before_model_or_tool(self):
        task, _ = self.pause(harness_config=config())
        TaskLedger(self.knowledge).mutate(task["id"], lambda row, body:
            body["harness"]["config"].update(research_guidance="tampered"))
        current = runner.get_task(self.knowledge, task["id"])
        self.assertFalse(current["resumable"])
        self.assertEqual(current["error_code"], "harness_changed")
        with self.assertRaises(ValueError), patch.object(runner, "_tools", wraps=runner._tools):
            runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False,
                               model_step=lambda *args: self.fail("must not call model"))

    def test_resume_rejects_runtime_or_fixed_rule_mismatch(self):
        task, _ = self.pause()
        with patch.object(harness, "runtime_fingerprint", return_value="0" * 64):
            self.assertFalse(runner.get_task(self.knowledge, task["id"])["resumable"])
            with self.assertRaises(ValueError):
                runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False)
        with patch.object(runner, "SYSTEM", runner.SYSTEM + "\nchanged rules"):
            with self.assertRaises(ValueError):
                runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False)
        self.assertTrue(runner.get_task(self.knowledge, task["id"])["resumable"])

    def test_legacy_unsealed_task_is_readable_but_cannot_resume(self):
        task, _ = self.pause()
        TaskLedger(self.knowledge).mutate(task["id"], lambda row, body: body.pop("harness"))
        old = runner.get_task(self.knowledge, task["id"])
        self.assertEqual(old["harness"], {"legacy": True})
        self.assertFalse(old["resumable"])
        with self.assertRaises(ValueError):
            runner.resume_task(self.knowledge, task["id"], api_key=KEY, background=False)

    def test_known_credential_and_invalid_experiment_id_fail_before_allocation(self):
        for changes in ({"harness_config": config(research_guidance="echo " + KEY)},
                        {"experiment_id": "../escape"}):
            with self.subTest(changes=list(changes)):
                with self.assertRaises(ValueError):
                    self.start(lambda *args: self.fail("must not call model"), **changes)
        self.assertEqual(TaskLedger(self.knowledge).identifiers(), [])


if __name__ == "__main__":
    unittest.main()
