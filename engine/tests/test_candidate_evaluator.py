"""Small offline fixtures for replay identity, immutable caches, and event export."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memory_training import candidate_evaluator as module
from memory_training.failure_events import build_events


class CandidateEvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.evaluator = module.CandidateEvaluator(ROOT, self.folder / "loop")
        self.params = asdict(module.HalfCenteredConfig())

    def fixture(self):
        evaluator = self.evaluator
        evaluator.dates = pd.bdate_range("2025-01-01", periods=5)
        evaluator.cutoff = evaluator.dates[1].date().isoformat()
        evaluator.start = evaluator.dates[2].date().isoformat()
        evaluator.end = evaluator.dates[-1].date().isoformat()
        evaluator.settings = SimpleNamespace(initial_cash=100)
        evaluator.scoring = deepcopy(module.DEFAULT_SCORING_PROTOCOL)
        evaluator.rates = pd.Series(0., index=evaluator.dates)
        evaluator.rate_frame = evaluator.rates.rename("daily_return").rename_axis("date").reset_index()
        evaluator.observations = pd.DataFrame(index=evaluator.dates)
        evaluator.base_fingerprint = "test-base-fingerprint"
        evaluator.identity = {"version": module.VERSION, "research_status": module.STATUS,
                              "settings": {"initial_cash": 100}}
        navs = [100., 110., 88., 99., 90.]
        curve = pd.DataFrame({"date": evaluator.dates, "equity": navs,
                              "port_ret": [0., .1, -.2, .125, 90 / 99 - 1],
                              "gross_exp": .5, "turnover": [9, 9, 1, 2, 3], "cost": [9, 9, .1, .2, .3]})
        tables = {name: pd.DataFrame({"date": evaluator.dates, "agent_reason": ["reason"] * 5})
                  for name in module.BOOTSTRAP_TABLES if name != "curve"}
        tables.update(curve=curve, decisions=pd.DataFrame({"date": evaluator.dates, "multiplier": .5}))
        base = evaluator.output / "_baselines"
        for name in ("baseline", "fixed_half"):
            (base / name).mkdir(parents=True)
            for table, value in tables.items():
                module.csv(base / name / f"{table}.csv", value)
        return tables

    @staticmethod
    def save_case(directory, result, observations, metadata, settings):
        directory.mkdir()
        for name, value in result.items():
            module.csv(directory / f"{name}.csv", value)
        module.write_json(directory / "audit.json", {"fixture": True})
        return {"fixture_valid": True}

    def evaluate_fixture(self, tables, cid="trial1"):
        with patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_base_result", return_value={"metrics": {}}), \
                patch.object(self.evaluator, "_assert_unchanged"), \
                patch.object(module, "HalfCenteredPolicy", return_value=lambda state: {}), \
                patch.object(module, "save_validation_case", side_effect=self.save_case), \
                patch.object(self.evaluator, "_simulate", return_value=deepcopy(tables)) as replay:
            result = self.evaluator.evaluate(self.params, cid)
        return result, replay

    def test_validation_metrics_and_event_layout_use_prior_account_anchor(self):
        result, replay = self.evaluate_fixture(self.fixture())
        replay.assert_called_once()
        self.assertAlmostEqual(result["metrics"]["total_return"], 90 / 110 - 1)
        self.assertAlmostEqual(result["metrics"]["total_costs"], .6)
        self.assertEqual(result["metrics"]["turnover"], 6.)
        self.assertEqual(result["metrics"]["max_underwater_sessions"], 3)
        self.assertEqual(result["research_status"], "retrospective development")
        directory = Path(result["artifact_dir"])
        events = build_events(directory)
        self.assertTrue(events)
        self.assertEqual(events[0]["identity"]["evaluation"]["start"], self.evaluator.start)
        protocol = module._read(directory / "protocol.json")
        self.assertTrue(protocol["all_available_history_is_development"])
        self.assertFalse(protocol["network_used"])
        self.assertTrue((directory / "primary/audit.json").is_file())

    def test_resume_does_not_replay_and_different_parameters_cannot_overwrite(self):
        tables = self.fixture()
        first, _ = self.evaluate_fixture(tables)
        second, replay = self.evaluate_fixture(tables)
        replay.assert_not_called()
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["metrics"], second["metrics"])
        self.params["confirmation_sessions"] = 8
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.evaluate_fixture(tables)

    def test_tampered_curve_or_metrics_rejected(self):
        tables = self.fixture()
        result, _ = self.evaluate_fixture(tables)
        directory = Path(result["artifact_dir"])
        for relative in ("primary/curve.csv", "result.json"):
            path = directory / relative
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, "artifact changed"):
                self.evaluate_fixture(tables)
            path.write_bytes(original)

    def test_added_file_and_failed_staging_never_become_a_valid_cache(self):
        tables = self.fixture()
        with patch.object(self.evaluator, "_simulate", side_effect=RuntimeError("interrupted")), \
                patch.object(self.evaluator, "_prepare"), \
                patch.object(self.evaluator, "_base_result", return_value={"metrics": {}}), \
                patch.object(module, "HalfCenteredPolicy", return_value=lambda state: {}):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.evaluator.evaluate(self.params, "trial1")
        self.assertFalse((self.evaluator.output / "candidates/trial1").exists())
        self.assertEqual(len(list((self.evaluator.output / "_incomplete").iterdir())), 1)
        result, _ = self.evaluate_fixture(tables)
        (Path(result["artifact_dir"]) / "unexpected.txt").write_text("changed")
        with self.assertRaisesRegex(ValueError, "file set changed"):
            self.evaluate_fixture(tables)

    def test_common_bootstrap_rejects_earlier_account_change(self):
        tables = self.fixture()
        tables["curve"].loc[0, "equity"] = 99
        with self.assertRaises(AssertionError):
            module._same_path(tables, self.evaluator.output / "_baselines/baseline", self.evaluator.cutoff)

    def test_network_guard_blocks_and_restores_even_after_exception(self):
        original = socket.create_connection
        with self.assertRaisesRegex(RuntimeError, "offline"):
            with module.offline_simulation():
                socket.create_connection(("example.invalid", 443))
        self.assertIs(socket.create_connection, original)

    def test_invalid_candidate_ids_and_parameter_fields_fail_before_loading(self):
        for cid in ("../escape", "C:\\file", "a/b", "", "CON", "NUL", "a" * 81):
            with self.subTest(cid=cid), self.assertRaises(ValueError):
                self.evaluator.evaluate(self.params, cid)
        for params in ({}, {**self.params, "extra": 1}, {**self.params, "enable_boost": 1}):
            with self.assertRaises(ValueError):
                self.evaluator.evaluate(params, "ok")

    def test_source_change_is_rejected_even_for_in_memory_evaluator(self):
        source = self.folder / "source.py"
        source.write_text("first")
        self.evaluator.identity_paths = {source}
        self.evaluator.root = self.folder
        self.evaluator.file_hashes = self.evaluator._file_hashes()
        source.write_text("second")
        with patch.object(module, "verify_inputs"), self.assertRaisesRegex(ValueError, "changed during"):
            self.evaluator._assert_unchanged()

    def test_provenance_is_read_only_and_rechecks_sources_and_data(self):
        source = self.folder / "source.py"
        source.write_text("first")
        data = self.folder / "data"
        entries = []
        for relative in ("panel/daily.parquet", "factors/daily.parquet", "strategy/scored.parquet",
                         "regime/daily.parquet", "intraday/calendar.parquet"):
            path = data / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"frozen test fixture")
            entries.append({"snapshot_path": relative, "snapshot_sha256": module.sha256(path)})
        module.write_json(data / "manifest.json", {"files": entries})
        evaluator = self.evaluator
        evaluator.root = self.folder
        evaluator.identity_paths = {source, data / "manifest.json"}
        evaluator.file_hashes = evaluator._file_hashes()
        evaluator.base_fingerprint = module._digest(evaluator.file_hashes)
        evaluator.start, evaluator.end = "2025-08-15", "2026-09-18"
        evaluator._prepared = True
        with patch.object(evaluator, "_simulate", side_effect=AssertionError("must not replay")):
            first = evaluator.provenance()
            self.assertEqual(first, evaluator.provenance())
            self.assertFalse(evaluator.output.exists())
            first["fingerprint"] = "caller cannot alter evaluator identity"
            self.assertEqual(evaluator.provenance()["fingerprint"], evaluator.base_fingerprint)
            source.write_text("changed")
            with self.assertRaisesRegex(ValueError, "changed during"):
                evaluator.provenance()
            source.write_text("first")
            (data / "panel/daily.parquet").write_bytes(b"changed snapshot")
            with self.assertRaisesRegex(ValueError, "Input changed"):
                evaluator.provenance()

    def test_restarted_provenance_reflects_changed_audited_source_identity(self):
        # Model the already-audited preparation state so the fixture stays
        # independent of the historical dataset. Exercise the public identity
        # check with real file hashes across two distinct evaluator instances.
        source = self.folder / "source.py"
        source.write_text("first")

        def prepared():
            evaluator = module.CandidateEvaluator(self.folder, self.folder / "loop")
            evaluator.identity_paths = {source}
            evaluator.file_hashes = evaluator._file_hashes()
            evaluator.base_fingerprint = module._digest(evaluator.file_hashes)
            evaluator.start, evaluator.end = "2025-08-15", "2026-09-18"
            evaluator._prepared = True
            return evaluator

        with patch.object(module, "verify_inputs"):
            original = prepared().provenance()
            self.assertEqual(original, prepared().provenance())
            source.write_text("second")
            restarted = prepared().provenance()
        self.assertNotEqual(original["fingerprint"], restarted["fingerprint"])
        self.assertEqual(restarted["research_status"], "retrospective development")
        self.assertFalse((self.folder / "loop").exists())


if __name__ == "__main__":
    unittest.main()
