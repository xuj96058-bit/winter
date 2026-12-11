"""Session CLI boundaries; all model and replay collaborators are inert mocks."""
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


class SessionResearchCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "session-run"
        self.client, self.evaluator = Mock(name="session_client"), Mock(name="evaluator")
        self.session_factory = Mock(return_value=self.client)
        self.external_factory = Mock(side_effect=AssertionError("External API client must not be constructed"))
        self.evaluator_factory = Mock(return_value=self.evaluator)
        self.run_loop = Mock(name="run_loop")
        self.summary = {"mode": "codex_session", "billing_source": "current Codex session",
                        "external_api_calls": 0, "calls_completed": 0, "calls_pending": 1,
                        "quota_accounting": "Actual account quota consumption is not measured locally."}
        self.client.summary.return_value = self.summary
        session_module = ModuleType("memory_training.session_research_client")
        session_module.SessionResearchClient = self.session_factory
        external_module = ModuleType("memory_training.research_client")
        external_module.ResearchClient = self.external_factory
        external_module.ResearchClientError = ResearchClientError
        evaluator_module = ModuleType("memory_training.candidate_evaluator")
        evaluator_module.CandidateEvaluator = self.evaluator_factory
        loop_module = ModuleType("memory_training.research_loop")
        loop_module.run_loop = self.run_loop
        self.modules = {module.__name__: module for module in
                        (session_module, external_module, evaluator_module, loop_module)}
        self.args = ["run_session_research_loop.py", "--output", str(self.output)]
        self.stdout, self.stderr = io.StringIO(), io.StringIO()

    def execute(self, *, args=None, as_script=False):
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules, self.modules))
            stack.enter_context(patch.object(sys, "path", list(sys.path)))
            stack.enter_context(patch.object(sys, "argv", self.args if args is None else args))
            stack.enter_context(redirect_stdout(self.stdout))
            stack.enter_context(redirect_stderr(self.stderr))
            namespace = runpy.run_path(str(ROOT / "scripts/run_session_research_loop.py"),
                                      run_name="__main__" if as_script else "session_cli_test")
            if not as_script:
                return namespace["main"]()

    def assert_no_extra_work(self):
        self.external_factory.assert_not_called()
        self.client.request.assert_not_called()
        self.evaluator.baselines.assert_not_called()
        self.evaluator.evaluate.assert_not_called()

    def test_safe_stop_reports_session_activity_without_exception_body_or_fake_dollars(self):
        secret = "SIMULATED_PRIVATE_SESSION_RESPONSE"
        self.run_loop.side_effect = ResearchClientError(secret)
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.stdout.getvalue(), "")
        result = json.loads(self.stderr.getvalue())
        self.assertEqual(result, {"status": "stopped", "error_type": "ResearchClientError",
                                  "model_activity": self.summary})
        self.assertNotIn(secret, self.stderr.getvalue())
        self.assertNotIn("usd", self.stderr.getvalue().lower())
        self.assertNotIn("cost", self.stderr.getvalue().lower())
        self.client.summary.assert_called_once_with()
        self.run_loop.assert_called_once()
        self.session_factory.assert_called_once_with(self.output, max_calls=4, timeout_seconds=900)
        self.assert_no_extra_work()

    def test_success_forwards_session_identity_and_local_request_limit_once(self):
        events = Path(self.temp.name) / "events.json"
        args = self.args + ["--events", str(events), "--arms", "no_memory", "raw", "distilled",
                            "--rounds", "2", "--candidates-per-round", "2", "--memory-limit", "2",
                            "--max-calls", "8", "--response-timeout", "30"]
        summary = {**self.summary, "calls_pending": 0, "calls_completed": 8}
        self.run_loop.return_value = {"status": "complete", "api_summary": summary}
        self.assertEqual(self.execute(args=args), 0)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "status": "complete", "report": str(self.output / "report.html"), "model_activity": summary})
        config = {"arms": ["no_memory", "raw", "distilled"], "rounds": 2,
                  "candidates_per_round": 2, "memory_limit": 2, "max_calls": 8,
                  "response_timeout": 30., "provider": "codex_session", "model": "codex/current-session",
                  "billing_source": "current Codex session"}
        self.run_loop.assert_called_once_with(ROOT, self.output, events, config, self.client, self.evaluator)
        self.session_factory.assert_called_once_with(self.output, max_calls=8, timeout_seconds=30.)
        self.evaluator_factory.assert_called_once_with(ROOT, self.output / "evaluations")
        self.client.summary.assert_not_called()
        self.assert_no_extra_work()

    def test_invalid_bounds_and_external_provider_options_stop_before_initialization(self):
        cases = [("--rounds", "0"), ("--rounds", "4"), ("--candidates-per-round", "0"),
                 ("--memory-limit", "4"), ("--arms", "unknown"),
                 ("--model", "external/model"), ("--max-cost-usd", "1")]
        for flags in cases:
            with self.subTest(flags=flags), self.assertRaises(SystemExit) as caught:
                self.execute(args=self.args + list(flags))
            self.assertEqual(caught.exception.code, 2)
        self.session_factory.assert_not_called()
        self.evaluator_factory.assert_not_called()
        self.run_loop.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assert_no_extra_work()

    def test_factor_mode_forwards_explicit_frozen_input_budget(self):
        self.run_loop.return_value = {"status": "complete", "api_summary": self.summary}
        self.assertEqual(self.execute(args=self.args + ['--candidate-mode', 'factor_strategy']), 0)
        config = self.run_loop.call_args.args[3]
        self.assertEqual(config['candidate_mode'], 'factor_strategy')
        self.assertEqual(config['max_input_chars'], 131072)
        self.session_factory.assert_called_once_with(self.output, max_calls=4,
                                                     timeout_seconds=900, max_input_chars=131072)

    def test_unexpected_script_error_stays_type_only_without_retry(self):
        secret = "SIMULATED_UNTRUSTED_FILE_OR_RESPONSE_TEXT"
        self.run_loop.side_effect = RuntimeError(secret)
        with self.assertRaises(SystemExit) as caught:
            self.execute(as_script=True)
        self.assertEqual(caught.exception.code, 1)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertIn("Session research stopped: RuntimeError.", self.stderr.getvalue())
        self.assertNotIn(secret, self.stderr.getvalue())
        self.run_loop.assert_called_once()
        self.client.summary.assert_not_called()
        self.assert_no_extra_work()


if __name__ == "__main__":
    unittest.main()
