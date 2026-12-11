"""CLI failure classification and exit behavior, without provider or replay calls."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from memory_training.research_client import ResearchClientError


class ResearchCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "run"
        self.client = Mock(name="client")
        self.evaluator = Mock(name="evaluator")
        self.client_factory = Mock(return_value=self.client)
        self.evaluator_factory = Mock(return_value=self.evaluator)
        self.run_loop = Mock(name="run_loop")
        self.summary = {"failure_categories": {"provider_terms_restriction": 1},
                        "calls_reserved": 1, "calls_failed": 1,
                        "calls_with_observed_cost": 0, "reserved_cost_usd": .02}
        self.client.summary.return_value = self.summary
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        self.args = ["run_research_loop.py", "--model", "test/model",
                     "--output", str(self.output)]
        client_module = ModuleType("memory_training.research_client")
        client_module.ResearchClient = self.client_factory
        client_module.ResearchClientError = ResearchClientError
        evaluator_module = ModuleType("memory_training.candidate_evaluator")
        evaluator_module.CandidateEvaluator = self.evaluator_factory
        loop_module = ModuleType("memory_training.research_loop")
        loop_module.run_loop = self.run_loop
        self.modules = {module.__name__: module for module in
                        (client_module, evaluator_module, loop_module)}

    def execute(self, *, as_script=False, args=None):
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules, self.modules))
            stack.enter_context(patch.object(sys, "path", list(sys.path)))
            stack.enter_context(patch.object(sys, "argv", self.args if args is None else args))
            stack.enter_context(redirect_stdout(self.stdout))
            stack.enter_context(redirect_stderr(self.stderr))
            namespace = runpy.run_path(str(ROOT / "scripts/run_research_loop.py"),
                                      run_name="__main__" if as_script else "research_cli_test")
            if not as_script:
                return namespace["main"]()

    def assert_no_direct_provider_or_replay_calls(self):
        self.client.request.assert_not_called()
        self.evaluator.baselines.assert_not_called()
        self.evaluator.evaluate.assert_not_called()

    def test_client_failure_prints_safe_category_without_exception_text_or_retry(self):
        secret = "SIMULATED_PRIVATE_PROVIDER_BODY_AND_KEY"
        self.run_loop.side_effect = ResearchClientError(secret)
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.stdout.getvalue(), "")
        result = json.loads(self.stderr.getvalue())
        self.assertEqual(result, {"status": "stopped", "error_type": "ResearchClientError",
                                  "api": self.summary})
        self.assertNotIn(secret, self.stdout.getvalue() + self.stderr.getvalue())
        self.run_loop.assert_called_once()
        self.client.summary.assert_called_once_with()
        self.client_factory.assert_called_once()
        self.evaluator_factory.assert_called_once()
        self.assert_no_direct_provider_or_replay_calls()

    def test_success_keeps_exit_zero_and_forwards_one_bounded_run(self):
        events = Path(self.temp.name) / "events.json"
        args = self.args + ["--events", str(events), "--arms", "no_memory", "raw", "distilled",
                            "--rounds", "2", "--candidates-per-round", "2", "--memory-limit", "2",
                            "--max-calls", "7", "--max-cost-usd", "0.25", "--max-output-tokens", "512"]
        api_summary = {"calls_reserved": 6, "calls_completed": 6, "failure_categories": {}}
        self.run_loop.return_value = {"status": "complete", "api_summary": api_summary}
        self.assertEqual(self.execute(args=args), 0)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "status": "complete", "report": str(self.output / "report.html"), "api": api_summary})
        config = {"model": "test/model", "arms": ["no_memory", "raw", "distilled"],
                  "rounds": 2, "candidates_per_round": 2, "memory_limit": 2,
                  "max_calls": 7, "max_cost_usd": .25, "max_output_tokens": 512}
        self.run_loop.assert_called_once_with(ROOT, self.output, events, config, self.client, self.evaluator)
        self.client_factory.assert_called_once_with(self.output / "api_ledger.db", model="test/model",
            max_calls=7, max_cost_usd=.25, max_output_tokens=512)
        self.evaluator_factory.assert_called_once_with(ROOT, self.output / "evaluations")
        self.client.summary.assert_not_called()
        self.assert_no_direct_provider_or_replay_calls()

    def test_unexpected_script_error_stays_type_only_and_exits_one(self):
        secret = "SIMULATED_UNTRUSTED_EXCEPTION_TEXT"
        self.run_loop.side_effect = RuntimeError(secret)
        with self.assertRaises(SystemExit) as caught:
            self.execute(as_script=True)
        self.assertEqual(caught.exception.code, 1)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertIn("Research loop stopped: RuntimeError.", self.stderr.getvalue())
        self.assertNotIn(secret, self.stderr.getvalue())
        self.run_loop.assert_called_once()
        self.client.summary.assert_not_called()
        self.assert_no_direct_provider_or_replay_calls()

    def test_argument_error_does_not_construct_clients_or_start_run(self):
        with self.assertRaises(SystemExit) as caught:
            self.execute(args=["run_research_loop.py", "--output", str(self.output)])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--model", self.stderr.getvalue())
        self.client_factory.assert_not_called()
        self.evaluator_factory.assert_not_called()
        self.run_loop.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_factor_mode_preserves_explicit_token_limit_and_freezes_input_budget(self):
        self.run_loop.return_value = {"status": "complete", "api_summary": self.summary}
        self.assertEqual(self.execute(args=self.args + ['--candidate-mode', 'factor_strategy',
                                                       '--max-output-tokens', '8192']), 0)
        config = self.run_loop.call_args.args[3]
        self.assertEqual(config['candidate_mode'], 'factor_strategy')
        self.assertEqual(config['max_input_chars'], 131072)
        self.assertEqual(self.client_factory.call_args.kwargs['max_output_tokens'], 8192)
        self.assertEqual(self.client_factory.call_args.kwargs['max_input_chars'], 131072)


if __name__ == "__main__":
    unittest.main()
