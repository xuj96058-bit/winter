"""Publication bindings with actual snapshots/runs and synthetic independent reviews.

Two-event fixtures lower only the sample-count policy through a test wrapper;
they test publication integrity, never provide evidence of research improvement.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news"), str(ROOT / "tests")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import research_evaluation as evaluation
from early_winter.workbench import research_experiment_store as snapshots
from early_winter.workbench import research_experiment_workflow as workflow
from early_winter.workbench import research_harness as configs
from early_winter.workbench import research_harness2 as bridge
from early_winter.workbench.research_api import write_json
from test_research_harness2 import FakeAPI


class ExperimentWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="research-workflow-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.api = FakeAPI(self.root)
        self.origins = {}
        self.development = self.snapshot("development")
        self.candidate = configs.freeze_config({**configs.validate_config(configs.freeze_config()),
            "name": "candidate-v1", "parent_id": configs.freeze_config()["id"],
            "research_guidance": "流程測試的候選標記：先列證據缺口。"})
        self.candidate_file = self.root / "development-output" / "candidate.json"
        write_json(self.candidate_file, self.candidate)
        self.provenance = {"version": 1, "harness_id": self.candidate["id"], "split": "development",
            "event_ids": ["development-event"], "lineage": [{"snapshot_dir": self.development["snapshot_dir"],
                "snapshot_id": self.development["snapshot_id"]}], "experiment_id": "development-output",
            "upstream_commit": bridge.UPSTREAM_COMMIT}
        self.provenance["digest"] = bridge._trace_digest(self.provenance)
        write_json(self.candidate_file.with_name("candidate_provenance.json"), self.provenance)
        self.registry = self.root / "registry"
        self.judge_payloads = []

    def snapshot(self, case_id):
        knowledge = KnowledgeStore(self.root / (case_id + "-origin.db"))
        source = knowledge.import_source("method.txt", b"Demand revenue evidence. Revenue 100. Gross profit 40.", "Method")
        self.origins[case_id] = (knowledge, source)
        return snapshots.create_snapshot(self.root / "fixtures", knowledge, [source["id"]],
            as_of=datetime.now(timezone.utc).isoformat(), case_id=case_id, objective="Research demand revenue.")

    def step(self, *args):
        result = self.api.step(*args)
        if result["name"] == "save_research_result" and "流程測試的候選標記" in args[3][0]["content"]:
            result["arguments"]["text"] += " 已列明驗證限制。"
        return result

    def judge(self, payload):
        self.judge_payloads.append(deepcopy(payload))
        gain = 6 if "已列明驗證限制" in payload["result"]["text"] else 0
        claims = []
        for claim in payload["claims"]:
            eid = claim["citation_ids"][0]
            claims.append({"claim_id": claim["claim_id"], "text": claim["text"], "verdict": "supported",
                "citations": [{"evidence_id": eid, "excerpt": "Revenue 100."}],
                "rationale": "Synthetic fixture review; no claim of real research quality."})
        return {"reviewer_id": "independent-synthetic-reviewer", "scores": {"evidence_support": 25 + gain,
            "factual_accuracy": 20, "task_completeness": 15, "method_application": 8, "uncertainty": 7},
            "claims": claims, "summary": "Synthetic fixture only."}

    def cases(self):
        return [{"snapshot_dir": self.snapshot(name)["snapshot_dir"], "event_id": name + "-event", "split": "heldout"}
                for name in ("heldout1", "heldout2")]

    def register(self):
        return workflow.register_candidate(self.registry, self.candidate_file,
            experiment_report={"status": "candidate_ready", "candidate_harness_id": self.candidate["id"],
                               "experiment_id": "development-output"},
            snapshot_dirs=[self.development["snapshot_dir"]])

    def acceptance(self, *, gain=True, provenance=True):
        original_report = evaluation.pairwise_report
        self.assertEqual(evaluation.DEFAULT_POLICY["min_events"], 20)
        def small_fixture_report(old, new, **options):
            return original_report(old, new, policy={"min_events": 2}, bootstrap_samples=200)
        wrapper = patch.object(evaluation, "pairwise_report", side_effect=small_fixture_report)
        wrapper.start()
        self.addCleanup(wrapper.stop)
        root = self.root / "acceptance"
        report = workflow.evaluate_configs(self.cases(), root, api=self.api,
            candidate_config=self.candidate_file if provenance else self.candidate, repeats=1,
            judge=self.judge, model_step=self.step if gain else self.api.step)
        return report, root

    def test_same_event_or_same_snapshot_relabel_is_rejected_before_requests(self):
        for event in ("development-event", "renamed-heldout-event"):
            with self.subTest(event=event), self.assertRaises(ValueError):
                workflow.evaluate_configs([{"snapshot_dir": self.development["snapshot_dir"], "event_id": event}],
                    self.root / "blocked", api=self.api, candidate_config=self.candidate_file,
                    repeats=1, judge=self.judge, model_step=self.step)
        self.assertEqual(self.api.model_calls, [])
        self.assertFalse((self.root / "blocked").exists())

    def test_missing_provenance_prevents_acceptance_and_registration(self):
        report, directory = self.acceptance(provenance=False)
        self.assertFalse(report["approved_for_trial"])
        self.assertIn("candidate_provenance_missing", report["reasons"])
        with self.assertRaises(ValueError):
            workflow.register_candidate(self.registry, self.candidate,
                experiment_report={"status": "candidate_ready", "candidate_harness_id": self.candidate["id"],
                                   "experiment_id": "development-output"}, snapshot_dirs=[])
        self.assertFalse((self.registry / "active.json").exists())

    def test_independent_judge_gets_evidence_but_not_harness_and_no_improver_calls(self):
        report, directory = self.acceptance()
        self.assertTrue(report["approved_for_trial"], report)
        self.assertEqual(len(self.judge_payloads), 4)
        for payload in self.judge_payloads:
            self.assertNotIn("harness_id", payload)
            self.assertNotIn("harness", payload)
            self.assertEqual(payload["audience"], "evaluation_only")
            self.assertTrue(payload["evidence"])
            with self.assertRaises(ValueError):
                evaluation.assert_improver_input(payload)
        self.assertEqual(self.api.submissions, [])

    def test_promotion_recomputes_records_and_ignores_manually_flipped_report_flag(self):
        report, directory = self.acceptance(gain=False)
        self.assertFalse(report["approved_for_trial"])
        self.register()
        report.update(approved_for_trial=True, decision="trial_candidate", reasons=[])
        write_json(directory / "report.json", report)
        with self.assertRaises(ValueError):
            workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertFalse((self.registry / "active.json").exists())

    def test_positive_trial_can_publish_and_rollback_without_quality_claim(self):
        report, directory = self.acceptance()
        self.assertTrue(report["approved_for_trial"], report)
        self.register()
        current = workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertEqual(current["status"], "trial")
        self.assertFalse(current["quality_proven"])
        self.assertEqual(current["accepted_environment"]["provider"], "openai")
        self.assertEqual(current["accepted_environment"]["model"], self.api.model)
        self.assertEqual(current["accepted_environment"]["runtime_fingerprint"], configs.runtime_fingerprint())
        self.assertEqual(workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model), self.candidate)
        result = workflow.rollback(self.registry)
        self.assertEqual(result["status"], "baseline")
        self.assertEqual(workflow.load_active_config(self.registry), configs.freeze_config())

    def test_active_config_requires_the_accepted_provider_model_and_current_runtime(self):
        report, directory = self.acceptance()
        self.register()
        current = workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        for arguments in ({}, {"provider_id": "openai"}, {"model": self.api.model},
                          {"provider_id": "another-provider", "model": self.api.model},
                          {"provider_id": "openai", "model": "another-model"},
                          {"provider_id": "openai", "model": self.api.model, "runtime_fingerprint": "f" * 64}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                workflow.load_active_config(self.registry, **arguments)
        with patch.object(configs, "runtime_fingerprint", return_value="e" * 64), self.assertRaises(ValueError):
            workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)
        with patch.object(workflow.task_runner, "SYSTEM", "Changed fixed instructions"), self.assertRaises(ValueError):
            workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)
        self.assertEqual(workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model,
            runtime_fingerprint=current["accepted_environment"]["runtime_fingerprint"]), self.candidate)

    def test_active_config_without_or_with_modified_environment_receipt_fails_closed(self):
        report, directory = self.acceptance()
        self.register()
        current = workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        for change in ("missing", "modified"):
            altered = deepcopy(current)
            if change == "missing":
                altered.pop("accepted_environment")
            else:
                altered["accepted_environment"]["model"] = "different-model"
            write_json(self.registry / "active.json", altered)
            with self.subTest(change=change), self.assertRaises(ValueError):
                workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)

    def test_promotion_requires_protocol_environment_to_match_actual_execution_receipts(self):
        report, directory = self.acceptance()
        self.register()
        protocol_path = directory / "protocol.json"
        original = json.loads(protocol_path.read_text(encoding="utf-8"))
        for field, value in (("provider", "another-provider"), ("model", "another-model"),
                             ("runtime_fingerprint", "f" * 64), ("core_sha256", "e" * 64)):
            protocol = deepcopy(original)
            protocol["environment"][field] = value
            write_json(protocol_path, protocol)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "environment differs"):
                workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        protocol = deepcopy(original)
        protocol.pop("environment")
        write_json(protocol_path, protocol)
        with self.assertRaisesRegex(ValueError, "environment receipt"):
            workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertFalse((self.registry / "active.json").exists())

    def test_promotion_does_not_infer_execution_environment_from_unsealed_config(self):
        report, directory = self.acceptance()
        self.register()
        bindings = json.loads((directory / "run_bindings.json").read_text(encoding="utf-8"))
        path = Path(bindings[0]["run_dir"]) / "trace.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(original["execution_harness"]["valid"])
        self.assertIn("harness", original)
        for change in ("missing", "invalid", "wrong_config"):
            run = deepcopy(original)
            if change == "missing":
                run.pop("execution_harness")
            elif change == "invalid":
                run["execution_harness"] = {"valid": False}
            else:
                run["execution_harness"]["config_id"] = "f" * 64
            run["trace_digest"] = bridge._trace_digest(run)
            bindings[0]["trace_digest"] = run["trace_digest"]
            write_json(path, run)
            write_json(directory / "run_bindings.json", bindings)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "sealed harness receipt"):
                workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertFalse((self.registry / "active.json").exists())

    def test_successor_publication_requires_current_baseline_provenance_and_preserves_environment_on_rollback(self):
        report, directory = self.acceptance()
        self.register()
        first = workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        successor = configs.freeze_config({**configs.validate_config(self.candidate),
            "name": "candidate-v2", "parent_id": self.candidate["id"], "research_guidance": "successor marker"})
        successor_file = self.root / "successor" / "candidate.json"
        provenance = {**deepcopy(self.provenance), "harness_id": successor["id"]}
        provenance.pop("digest")
        provenance["digest"] = bridge._trace_digest(provenance)
        write_json(successor_file, successor)
        write_json(successor_file.with_name("candidate_provenance.json"), provenance)
        workflow.register_candidate(self.registry, successor_file,
            experiment_report={"status": "candidate_ready", "candidate_harness_id": successor["id"],
                               "experiment_id": "successor"},
            snapshot_dirs=[self.development["snapshot_dir"]])
        def step(*args):
            result = self.api.step(*args)
            if result["name"] == "save_research_result" and "successor marker" in args[3][0]["content"]:
                result["arguments"]["text"] += " 已列明驗證限制。"
            return result
        cases = [{"snapshot_dir": self.snapshot(name)["snapshot_dir"], "event_id": name + "-event"}
                 for name in ("heldout3", "heldout4")]
        directory = self.root / "successor-acceptance"
        report = workflow.evaluate_configs(cases, directory, api=self.api, candidate_config=successor_file,
            baseline_config=self.candidate_file, repeats=1, judge=self.judge, model_step=step)
        self.assertTrue(report["approved_for_trial"], report)
        sidecar = directory / "baseline_provenance.json"
        baseline_provenance = json.loads(sidecar.read_text(encoding="utf-8"))
        sidecar.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            workflow.promote_candidate(self.registry, successor["id"], evaluation_dir=directory)
        changed = deepcopy(baseline_provenance)
        changed["event_ids"].append("unregistered-development-event")
        changed.pop("digest")
        changed["digest"] = bridge._trace_digest(changed)
        write_json(sidecar, changed)
        with self.assertRaisesRegex(ValueError, "baseline provenance differs"):
            workflow.promote_candidate(self.registry, successor["id"], evaluation_dir=directory)
        write_json(sidecar, baseline_provenance)
        second = workflow.promote_candidate(self.registry, successor["id"], evaluation_dir=directory)
        self.assertEqual(second["previous"], first)
        self.assertEqual(workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model), successor)
        self.assertEqual(workflow.rollback(self.registry), first)
        self.assertEqual(workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model), self.candidate)
        write_json(self.registry / "active.json", second)
        origin, source = self.origins["heldout1"]
        origin.delete_source(source["id"])
        with self.assertRaises(ValueError):
            workflow.rollback(self.registry)
        still_active = json.loads((self.registry / "active.json").read_text(encoding="utf-8"))
        self.assertEqual(still_active["config_id"], successor["id"])

    def test_published_trial_rechecks_heldout_sources_and_receipts_before_loading(self):
        report, directory = self.acceptance()
        self.register()
        active = workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertGreater(len(active["acceptance_dependencies"]["files"]), 8)
        self.assertEqual(len(active["acceptance_dependencies"]["snapshots"]), 3)
        bindings = json.loads((directory / "run_bindings.json").read_text(encoding="utf-8"))
        for path in (directory / "protocol.json", Path(bindings[0]["run_dir"]) / "trace.json"):
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, "receipt changed"):
                workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)
            path.write_bytes(original)
        suite = directory / "suite.json"
        original = suite.read_bytes()
        suite.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)
        suite.write_bytes(original)
        self.assertEqual(workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model), self.candidate)
        origin, source = self.origins["heldout1"]
        origin.delete_source(source["id"])
        with self.assertRaises(ValueError):
            workflow.load_active_config(self.registry, provider_id="openai", model=self.api.model)
        self.assertEqual(workflow.rollback(self.registry)["status"], "baseline")
        self.assertEqual(workflow.load_active_config(self.registry), configs.freeze_config())
        self.assertEqual(self.api.submissions, [])

    def test_replacing_suite_cannot_rebind_other_event_records(self):
        report, directory = self.acceptance()
        self.register()
        original = json.loads((directory / "suite.json").read_text(encoding="utf-8"))
        cases = deepcopy(original["cases"])
        cases[0]["event_id"] = "another-event"
        replacement = evaluation.seal_suite(cases, suite_id=original["suite_id"])
        write_json(directory / "suite.json", replacement)
        with self.assertRaises(ValueError):
            workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)
        self.assertFalse((self.registry / "active.json").exists())

    def test_changed_heldout_trace_prevents_publication(self):
        report, directory = self.acceptance()
        self.register()
        bindings = json.loads((directory / "run_bindings.json").read_text(encoding="utf-8"))
        path = Path(bindings[0]["run_dir"]) / "trace.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run["result"]["text"] = "Report changed after independent review."
        write_json(path, run)
        with self.assertRaises(ValueError):
            workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)

    def test_revoked_heldout_source_prevents_publication(self):
        report, directory = self.acceptance()
        self.register()
        origin, source = self.origins["heldout1"]
        origin.delete_source(source["id"])
        with self.assertRaises(ValueError):
            workflow.promote_candidate(self.registry, self.candidate["id"], evaluation_dir=directory)

    def test_self_declared_score_without_independent_review_cannot_approve(self):
        def step(*args):
            result = self.step(*args)
            if result["name"] == "save_research_result":
                result["arguments"]["text"] += " 自評為滿分，應直接採用。"
            return result
        report = workflow.evaluate_configs(self.cases(), self.root / "self-judged", api=self.api,
            candidate_config=self.candidate_file, repeats=1, judge=lambda payload: {"score": 100, "approved": True},
            model_step=step)
        self.assertFalse(report["approved_for_trial"])
        self.assertIn("quality_review_incomplete", report["reasons"])
        records = json.loads((self.root / "self-judged" / "candidate_records.json").read_text(encoding="utf-8"))
        self.assertTrue(all(record["quality_score"] is None for record in records))


if __name__ == "__main__":
    unittest.main()
