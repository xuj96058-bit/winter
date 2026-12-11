"""CLI controls and a genuine local Harness² fixture run, with network forbidden."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from scripts import run_research_experiment as cli
from early_winter.workbench import research_experiment_store as snapshots
from early_winter.workbench import research_harness2
from memory_training.knowledge_store import KnowledgeStore


class ExperimentCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="experiment-cli-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def invoke(self, *arguments):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(list(map(str, arguments)))
        return code, output.getvalue(), error.getvalue()

    def test_offline_demo_runs_real_four_rollouts_three_stages_and_reflection(self):
        output = self.root / "demo"
        with patch.object(cli, "_api", side_effect=AssertionError("credential channel forbidden")):
            code, stdout, stderr = self.invoke("demo", "--offline", "--out", output)
        self.assertEqual(code, 0, stderr)
        summary = json.loads((output / "demo.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["mode"], "offline_fixture")
        self.assertEqual(summary["rollout_count"], 4)
        self.assertEqual(summary["stage_count"], 3)
        self.assertIsNotNone(summary["experience_id"])
        self.assertIsNone(summary["reflection_error"])
        self.assertFalse(summary["quality_proven"])
        self.assertFalse(summary["approved_for_trial"])
        self.assertEqual(summary["budget"]["requests"], 0)
        traces = list((output / "optimization" / "rollouts").glob("*/trace.json"))
        self.assertEqual(len(traces), 4)
        for path in traces:
            trace = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(trace["status"], "completed")
            self.assertEqual([action["action"] for action in trace["actions"]],
                             ["search_knowledge", "save_research_result"])
            self.assertTrue(trace["result"]["citations"])
        for arm in ("baseline", "candidate"):
            review = json.loads((output / "development_review" / (arm + ".json")).read_text(encoding="utf-8"))
            self.assertEqual(review["split"], "development")
            self.assertIsNone(review["quality_score"])
            self.assertIn("independent_review_missing", review["blockers"])
        self.assertIn("synthetic_development_demo_not_evidence_of_improvement", stdout)
        self.assertNotIn("offline-synthetic-placeholder", stdout + stderr)

    def test_demo_requires_explicit_exclusive_mode(self):
        for flags in ([], ["--offline", "--live"]):
            code, _, stderr = self.invoke("demo", "--out", self.root / "demo", *flags)
            self.assertEqual(code, 2)
            self.assertIn("只能選擇", stderr)
        self.assertFalse((self.root / "demo").exists())

    def test_existing_output_is_not_overwritten(self):
        output = self.root / "existing"
        output.mkdir()
        marker = output / "keep.txt"
        marker.write_text("untouched", encoding="utf-8")
        code, _, _ = self.invoke("demo", "--offline", "--out", output)
        self.assertEqual(code, 2)
        self.assertEqual(marker.read_text(encoding="utf-8"), "untouched")

    def test_snapshot_does_not_initialize_or_migrate_origin(self):
        store = KnowledgeStore(self.root / "origin.sqlite3")
        source = store.import_source("source.txt", b"Aurora revenue evidence.", "Source")
        before = store.path.read_bytes()
        code, stdout, stderr = self.invoke("snapshot", "--knowledge", store.path,
            "--source-id", source["id"], "--as-of", datetime.now(timezone.utc).isoformat(),
            "--case-id", "case1", "--objective", "Research Aurora.", "--out", self.root / "snapshots")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(before, store.path.read_bytes())
        manifest = snapshots.load_manifest(self.root / "snapshots" / "case1")
        self.assertEqual(manifest["source_ids"], [source["id"]])
        self.assertIn("snapshot_created", stdout)

    def test_live_api_requires_explicit_mode_and_shared_budget(self):
        args = cli.parser().parse_args(["optimize", "--snapshot", "unused", "--out", "unused"])
        with self.assertRaises(cli.CLIError):
            cli._api(args)
        args.live = True
        with self.assertRaises(cli.CLIError):
            cli._api(args)

    def test_credentials_from_environment_are_not_written(self):
        args = cli.parser().parse_args(["optimize", "--snapshot", "unused", "--out", "unused",
            "--live", "--budget-file", str(self.root / "budget.json")])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-environment-credential"}, clear=True), \
                patch("early_winter.workbench.research_api.ResearchAPI") as constructor:
            cli._api(args)
        self.assertEqual(constructor.call_args.args[0], "synthetic-environment-credential")
        self.assertNotIn("synthetic-environment-credential", (self.root / "budget.json").read_text(encoding="utf-8"))

    def test_hidden_terminal_prompt_is_only_fallback(self):
        args = cli.parser().parse_args(["optimize", "--snapshot", "unused", "--out", "unused",
            "--live", "--budget-file", str(self.root / "budget.json")])
        with patch.dict(os.environ, {}, clear=True), patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(cli.getpass, "getpass", return_value="synthetic-prompt-credential") as prompt, \
                patch("early_winter.workbench.research_api.ResearchAPI") as constructor:
            cli._api(args)
        prompt.assert_called_once()
        self.assertEqual(constructor.call_args.args[0], "synthetic-prompt-credential")
        self.assertNotIn("synthetic-prompt-credential", (self.root / "budget.json").read_text(encoding="utf-8"))

    def test_noninteractive_missing_key_does_not_prompt_or_read_key_files(self):
        args = cli.parser().parse_args(["optimize", "--snapshot", "unused", "--out", "unused",
            "--live", "--budget-file", str(self.root / "budget.json")])
        with patch.dict(os.environ, {}, clear=True), patch.object(sys.stdin, "isatty", return_value=False), \
                patch.object(cli.getpass, "getpass", side_effect=AssertionError("prompt forbidden")):
            with self.assertRaises(cli.CLIError):
                cli._api(args)

    def test_no_credential_argument_and_no_budget_above_fifteen(self):
        captured = io.StringIO()
        with redirect_stderr(captured), self.assertRaises(SystemExit):
            cli.parser().parse_args(["demo", "--offline", "--out", "unused", "--api-key", "DO-NOT-ECHO"])
        self.assertNotIn("DO-NOT-ECHO", captured.getvalue())
        code, _, stderr = self.invoke("demo", "--offline", "--out", self.root / "demo", "--max-usd", "16")
        self.assertEqual(code, 2)
        self.assertIn("US$15", stderr)

    def test_optimize_registers_file_with_development_provenance(self):
        workflow = Mock()
        report = {"status": "candidate_ready", "candidate_harness_id": "candidate"}
        output, snapshot = self.root / "optimization", self.root / "snapshot"
        with patch.object(snapshots, "load_manifest", return_value={}), \
                patch.object(cli, "_api", return_value=Mock()), \
                patch.object(research_harness2, "run_experiment", return_value=report) as experiment, \
                patch.object(cli, "_workflow", return_value=workflow):
            code, _, stderr = self.invoke("optimize", "--snapshot", snapshot, "--out", output,
                "--registry", self.root / "registry", "--live", "--budget-file", self.root / "budget.json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(experiment.call_args.kwargs["split"], "development")
        self.assertIsNone(experiment.call_args.kwargs["base_config"])
        self.assertEqual(workflow.register_candidate.call_args.args[1], output / "candidate.json")
        self.assertEqual(workflow.register_candidate.call_args.kwargs["experiment_report"], output / "experiment.json")

    def test_optimize_preserves_custom_base_file_and_adjacent_lineage(self):
        base_file = self.root / "prior-experiment" / "candidate.json"
        # A nonexistent JSON file is deliberate: CLI must not decode it into a
        # bare config before the experiment validates its adjacent provenance.
        with patch.object(snapshots, "load_manifest", return_value={}), \
                patch.object(cli, "_api", return_value=Mock()), \
                patch.object(research_harness2, "run_experiment", return_value={"status": "candidate_ready"}) as experiment:
            code, _, stderr = self.invoke("optimize", "--snapshot", self.root / "snapshot",
                "--out", self.root / "optimization", "--base-config", base_file,
                "--live", "--budget-file", self.root / "budget.json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(experiment.call_args.kwargs["base_config"], base_file)
        self.assertIsInstance(experiment.call_args.kwargs["base_config"], Path)

    def test_evaluate_preserves_candidate_path_for_lineage(self):
        cases = self.root / "cases.json"
        cases.write_text(json.dumps([{"snapshot_dir": str(self.root / "snapshot"),
            "event_id": "independent-event", "split": "heldout"}]), encoding="utf-8")
        candidate = self.root / "candidate.json"
        workflow = Mock()
        workflow.evaluate_configs.return_value = {"decision": "insufficient_evidence"}
        with patch.object(snapshots, "load_manifest", return_value={}), \
                patch.object(cli, "_api", return_value=Mock()), patch.object(cli, "_workflow", return_value=workflow):
            code, _, stderr = self.invoke("evaluate", "--cases", cases, "--candidate", candidate,
                "--out", self.root / "acceptance", "--live", "--budget-file", self.root / "budget.json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(workflow.evaluate_configs.call_args.kwargs["candidate_config"], candidate)
        self.assertIsNone(workflow.evaluate_configs.call_args.kwargs["baseline_config"])

    def test_evaluate_preserves_custom_base_file_and_adjacent_lineage(self):
        cases = self.root / "cases.json"
        cases.write_text(json.dumps([{"snapshot_dir": str(self.root / "snapshot"),
            "event_id": "independent-event", "split": "heldout"}]), encoding="utf-8")
        base_file = self.root / "prior-experiment" / "candidate.json"
        workflow = Mock()
        workflow.evaluate_configs.return_value = {"decision": "insufficient_evidence"}
        with patch.object(snapshots, "load_manifest", return_value={}), \
                patch.object(cli, "_api", return_value=Mock()), patch.object(cli, "_workflow", return_value=workflow):
            code, _, stderr = self.invoke("evaluate", "--cases", cases,
                "--candidate", self.root / "candidate.json", "--base-config", base_file,
                "--out", self.root / "acceptance", "--live", "--budget-file", self.root / "budget.json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(workflow.evaluate_configs.call_args.kwargs["baseline_config"], base_file)
        self.assertIsInstance(workflow.evaluate_configs.call_args.kwargs["baseline_config"], Path)

    def test_evaluate_rejects_development_cases_before_requesting_credentials(self):
        cases = self.root / "cases.json"
        cases.write_text(json.dumps([{"snapshot_dir": "unused", "event_id": "dev", "split": "development"}]), encoding="utf-8")
        with patch.object(cli, "_api", side_effect=AssertionError("credential channel forbidden")):
            code, _, stderr = self.invoke("evaluate", "--cases", cases, "--candidate", "unused",
                "--out", self.root / "evaluation")
        self.assertEqual(code, 2)
        self.assertIn("heldout", stderr)

    def test_report_is_readonly_and_does_not_print_arbitrary_fields(self):
        report = self.root / "report.json"
        report.write_text(json.dumps({"status": "candidate_ready", "quality_proven": False,
                                     "private_field": "SHOULD-NOT-PRINT"}), encoding="utf-8")
        before = report.read_bytes()
        with patch.object(cli, "_api", side_effect=AssertionError("API forbidden")):
            code, stdout, stderr = self.invoke("report", self.root)
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("SHOULD-NOT-PRINT", stdout)
        self.assertEqual(report.read_bytes(), before)

    def test_promote_and_rollback_delegate_to_validated_workflow(self):
        workflow = Mock()
        workflow.promote_candidate.return_value = {"status": "trial", "config_id": "candidate"}
        workflow.rollback.return_value = {"status": "baseline"}
        with patch.object(cli, "_workflow", return_value=workflow):
            first = self.invoke("promote", "--registry", self.root / "registry", "--config-id", "candidate",
                "--evaluation-dir", self.root / "evaluation")
            second = self.invoke("rollback", "--registry", self.root / "registry")
        self.assertEqual(first[0], 0, first[2])
        self.assertEqual(second[0], 0, second[2])
        workflow.promote_candidate.assert_called_once()
        workflow.rollback.assert_called_once()

    def test_errors_do_not_echo_provider_or_credential_text(self):
        with patch.object(cli, "_json", side_effect=RuntimeError("SENSITIVE-CREDENTIAL")):
            code, stdout, stderr = self.invoke("report", self.root / "report.json")
        self.assertEqual(code, 2)
        self.assertNotIn("SENSITIVE-CREDENTIAL", stdout + stderr)
        self.assertIn("RuntimeError", stderr)


if __name__ == "__main__":
    unittest.main()
