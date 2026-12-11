"""Factor replay adapter checks using real policies and small account fixtures."""
from copy import deepcopy
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "vendor/ndxbots/src")]
from memory_training import candidate_evaluator as module
from memory_training.factor_strategy import FactorStrategyPolicy, compute_factors, strategy_signature
from memory_training.failure_events import build_events


def strategy():
    return {"factors": [{"name": "trend", "expression": [
        {"op": "feature", "name": "benchmark_close"},
        {"op": "lag", "input": 0, "window": 5},
        {"op": "div", "left": 0, "right": 1}], "weight": 1}],
        "lower_threshold": -.5, "upper_threshold": .5, "confirmation_sessions": 2}


class FactorCandidateEvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.evaluator = module.CandidateEvaluator(ROOT, self.folder / "loop")
        self.spec = strategy()
        evaluator = self.evaluator
        evaluator.dates = pd.bdate_range("2025-01-01", periods=5)
        evaluator.cutoff = evaluator.dates[1].date().isoformat()
        evaluator.start = evaluator.dates[2].date().isoformat()
        evaluator.end = evaluator.dates[-1].date().isoformat()
        evaluator.settings = SimpleNamespace(initial_cash=100)
        evaluator.scoring = deepcopy(module.DEFAULT_SCORING_PROTOCOL)
        evaluator.rates = pd.Series(0., index=evaluator.dates)
        evaluator.rate_frame = evaluator.rates.rename("daily_return").rename_axis("date").reset_index()
        history = pd.bdate_range(end=evaluator.dates[-1], periods=100)
        evaluator.observations = pd.DataFrame({
            "benchmark_close": [100 + .1 * i + math.sin(i / 5) for i in range(100)],
            "benchmark_vol20": .2, "benchmark_drawdown63": -.02,
        }, index=history).rename_axis("date")
        evaluator.base_fingerprint = "test-frozen-data-and-code"
        evaluator.identity = {"version": module.VERSION, "research_status": module.STATUS,
                              "settings": {"initial_cash": 100}}
        curve = pd.DataFrame({"date": evaluator.dates, "equity": [100., 110., 88., 99., 90.],
                              "port_ret": [0., .1, -.2, .125, 90 / 99 - 1],
                              "gross_exp": .5, "turnover": [9, 9, 1, 2, 3],
                              "cost": [9, 9, .1, .2, .3]})
        self.tables = {name: pd.DataFrame({"date": evaluator.dates, "agent_reason": "fixture"})
                       for name in module.BOOTSTRAP_TABLES if name != "curve"}
        self.tables.update(curve=curve, decisions=pd.DataFrame({"date": evaluator.dates, "multiplier": .5}))
        base = evaluator.output / "_baselines"
        for name in ("baseline", "fixed_half"):
            (base / name).mkdir(parents=True)
            for table, value in self.tables.items():
                module.csv(base / name / f"{table}.csv", value)

    @staticmethod
    def save_case(directory, result, observations, metadata, settings):
        directory.mkdir()
        for name, value in result.items():
            if name == "decisions":
                value = value.merge(observations.reset_index(), on="date", validate="one_to_one")
            module.csv(directory / f"{name}.csv", value)
        module.write_json(directory / "audit.json", {"fixture": True})
        return {"fixture_valid": True}

    def evaluate(self, candidate_id="factor1", *, strategy_spec=None, tables=None):
        with patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_base_result", return_value={"metrics": {}}), \
                patch.object(self.evaluator, "_assert_unchanged"), \
                patch.object(module, "save_validation_case", side_effect=self.save_case), \
                patch.object(self.evaluator, "_simulate", return_value=deepcopy(self.tables if tables is None else tables)) as replay:
            result = self.evaluator.evaluate_strategy(self.spec if strategy_spec is None else strategy_spec, candidate_id)
        return result, replay

    def test_saved_policy_signals_diagnostics_and_account_metrics_agree(self):
        result, replay = self.evaluate()
        replay.assert_called_once()
        wrapper = replay.call_args.args[0]
        self.assertIsInstance(wrapper, module.BootstrapThenPolicy)
        self.assertIsInstance(wrapper.policy, FactorStrategyPolicy)
        self.assertEqual(wrapper({"date": self.evaluator.cutoff})["multiplier"], 1.)
        self.assertEqual(result["strategy"], self.spec)
        self.assertEqual(result["strategy_signature"], strategy_signature(self.spec))
        self.assertEqual(result["family"], "factor_strategy")
        self.assertAlmostEqual(result["metrics"]["total_return"], 90 / 110 - 1)
        self.assertAlmostEqual(result["metrics"]["total_costs"], .6)
        diagnostics = result["factor_diagnostics"]
        self.assertEqual(diagnostics["combination_score"]["total_rows"], 3)
        self.assertEqual(diagnostics["combination_score"]["finite_rows"], 3)
        self.assertEqual(diagnostics["start"], self.evaluator.start)
        directory = Path(result["artifact_dir"])
        self.assertEqual(module._read(directory / "strategy.json"), self.spec)
        self.assertEqual(module._read(directory / "factor_diagnostics.json"), diagnostics)
        signals = pd.read_csv(directory / "factor_signals.csv", parse_dates=["date"], index_col="date",
                              float_precision="round_trip")
        pd.testing.assert_frame_equal(signals, wrapper.policy.signals, check_exact=True, check_freq=False)
        decisions = pd.read_csv(directory / "primary/decisions.csv")
        self.assertIn("combination_score", decisions)
        self.assertIn("factor:trend", decisions)
        self.assertTrue(build_events(directory))
        self.assertFalse(module._read(directory / "protocol.json")["network_used"])

    def test_same_strategy_resumes_without_replay_or_recomputing_signals(self):
        first, _ = self.evaluate()
        with patch.object(module, "FactorStrategyPolicy", side_effect=AssertionError("cache must not rebuild policy")):
            second, replay = self.evaluate()
        replay.assert_not_called()
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["metrics"], second["metrics"])

    def test_formula_weight_or_parameters_cannot_overwrite_existing_candidate(self):
        self.evaluate()
        variants = []
        changed = deepcopy(self.spec)
        changed["factors"][0]["expression"][1]["window"] = 10
        variants.append(changed)
        changed = deepcopy(self.spec)
        changed["factors"][0]["weight"] = -1
        variants.append(changed)
        changed = deepcopy(self.spec)
        changed["confirmation_sessions"] = 1
        variants.append(changed)
        for spec in variants:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "identity mismatch"):
                self.evaluate(strategy_spec=spec)

    def test_factor_artifact_tampering_rejects_cache_and_read_only_verification(self):
        result, _ = self.evaluate()
        directory = Path(result["artifact_dir"])
        for relative in ("factor_signals.csv", "factor_diagnostics.json", "strategy.json", "primary/decisions.csv"):
            path = directory / relative
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.subTest(relative=relative):
                with self.assertRaisesRegex(ValueError, "artifact changed"):
                    self.evaluate()
                with patch.object(self.evaluator, "_prepare"), self.assertRaisesRegex(ValueError, "artifact changed"):
                    self.evaluator.verify_saved(result)
            path.write_bytes(original)

    def test_read_only_verification_rejects_changed_state_and_unsafe_paths(self):
        result, _ = self.evaluate()
        with patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_simulate", side_effect=AssertionError("must not replay")):
            verified = self.evaluator.verify_saved({**result, "cache_hit": True})
            self.assertEqual(verified, result)
            changed = deepcopy(result)
            changed["metrics"]["sharpe"] += .5
            with self.assertRaisesRegex(ValueError, "differs from sealed"):
                self.evaluator.verify_saved(changed)
            for field, value in (("candidate_id", "../escape"), ("artifact_dir", str(self.folder)),
                                 ("family", "unknown"), ("baseline_fingerprint", "changed")):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    self.evaluator.verify_saved({**result, field: value})
            verified["strategy"]["factors"][0]["weight"] = -1
            self.assertEqual(self.evaluator.verify_saved(result)["strategy"], self.spec)

    def test_common_account_bootstrap_is_enforced_for_factor_replay(self):
        tables = deepcopy(self.tables)
        tables["curve"].loc[0, "equity"] = 99
        with self.assertRaises(AssertionError):
            self.evaluate(tables=tables)
        self.assertFalse((self.evaluator.output / "candidates/factor1").exists())
        self.assertEqual(len(list((self.evaluator.output / "_incomplete").iterdir())), 1)

    def test_invalid_strategy_or_candidate_id_fails_before_loading_sources(self):
        invalid = deepcopy(self.spec)
        invalid["factors"][0]["expression"][1]["window"] = -1
        with patch.object(self.evaluator, "_prepare", side_effect=AssertionError("must validate first")):
            for candidate_id in ("../escape", "a/b", "NUL", "", "x" * 81):
                with self.subTest(candidate_id=candidate_id), self.assertRaises(ValueError):
                    self.evaluator.evaluate_strategy(self.spec, candidate_id)
            for spec in ({}, invalid, {**self.spec, "source_code": "print('unsafe')"}):
                with self.assertRaises(ValueError):
                    self.evaluator.evaluate_strategy(spec, "safe")

    def test_missing_signals_have_finite_json_diagnostics(self):
        self.evaluator.observations["benchmark_close"] = 100.
        result, _ = self.evaluate()
        diagnostics = result["factor_diagnostics"]
        self.assertEqual(diagnostics["combination_score"]["finite_rows"], 0)
        self.assertEqual(diagnostics["combination_score"]["coverage"], 0.)
        self.assertIsNone(diagnostics["combination_score"]["std"])
        self.assertEqual(json.loads(json.dumps(diagnostics, allow_nan=False)), diagnostics)

    def test_read_only_baseline_verification_checks_manifest_and_state_metrics(self):
        directory = self.evaluator.output / "_baselines"
        metrics = {"baseline": {"total_return": .1}}
        module.write_json(directory / "protocol.json", {"fixture": True})
        result = {"fingerprint": self.evaluator.base_fingerprint, "metrics": metrics}
        module._seal(directory, self.evaluator.base_fingerprint, result)
        with patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_simulate", side_effect=AssertionError("must not replay")):
            self.assertEqual(self.evaluator.verify_baselines(metrics), metrics)
            with self.assertRaisesRegex(ValueError, "metrics differ"):
                self.evaluator.verify_baselines({})
            path = directory / "baseline/curve.csv"
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                self.evaluator.verify_baselines(metrics)

    def test_legacy_policy_saved_results_can_also_be_verified(self):
        with patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_base_result", return_value={"metrics": {}}), \
                patch.object(self.evaluator, "_assert_unchanged"), \
                patch.object(module, "HalfCenteredPolicy", return_value=lambda state: {}), \
                patch.object(module, "save_validation_case", side_effect=self.save_case), \
                patch.object(self.evaluator, "_simulate", return_value=deepcopy(self.tables)):
            result = self.evaluator.evaluate(asdict(module.HalfCenteredConfig()), "legacy")
            self.assertEqual(self.evaluator.verify_saved(result), result)


if __name__ == "__main__":
    unittest.main()
