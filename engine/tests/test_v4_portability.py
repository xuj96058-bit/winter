"""Focused checks for v0.4 artifact relocation; no historical datasets needed."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_v4_portability", ROOT / "scripts/verify_v4.py")
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


class V4PortabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.old = "C:/old/work/Early-winter"

    def write(self, relative, data):
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def source_fixture(self):
        original = b'diagnosis_path = ' + audit.OLD_DIAGNOSIS + b'\nstrategy = "unchanged"\n'
        self.write(audit.ARCHIVED_TRAINER, original)
        self.write(audit.TRAINER, original.replace(audit.OLD_DIAGNOSIS, audit.NEW_DIAGNOSIS))
        self.write("src/early_winter/scoring_v3.py", b"fixed scoring\n")
        return {audit.TRAINER: hashlib.sha256(original).hexdigest(),
                "src/early_winter/scoring_v3.py": hashlib.sha256(b"fixed scoring\n").hexdigest()}

    def test_windows_paths_relocate_inside_repository(self):
        inputs = {r"C:\old\work\Early-winter\data\manifest.json": "hash"}
        self.assertEqual(audit.historical_project_root(inputs), self.old)
        result = audit.map_input_path(r"C:\old\work\Early-winter\config\agent.json", self.project, self.old)
        self.assertEqual(result, self.project / "config/agent.json")
        diagnosis = audit.map_input_path(r"C:\old\work\stage4-diagnostics\gap_analysis.json", self.project, self.old)
        self.assertEqual(diagnosis, self.project / "research_inputs/v4-diagnosis/gap_analysis.json")

    def test_unexpected_and_traversal_inputs_are_rejected(self):
        bad = ["C:/elsewhere/data.csv", self.old + "/../secret", self.old + "/sub/../../secret",
               "C:/old/work/stage4-diagnostics/other.json", self.old + "-other/data.csv"]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                audit.map_input_path(value, self.project, self.old)
        for value in ["../secret", "/absolute", "C:/absolute", r"\\host\share\file"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                audit.safe_project_path(self.project, value)

    def test_manifest_root_must_be_unambiguous(self):
        for inputs in [{}, {self.old + "/data/manifest.json": "a", "C:/another/data/manifest.json": "b"},
                       {self.old + "/../other/data/manifest.json": "a"}]:
            with self.assertRaises(ValueError):
                audit.historical_project_root(inputs)

    def test_only_declared_source_replacement_is_accepted(self):
        hashes = self.source_fixture()
        result = audit.verify_source_hashes(self.project, hashes)
        self.assertEqual(result["current_sources_matching_historical_hash"], 1)
        relocation = result["declared_path_relocations"][0]
        self.assertNotEqual(relocation["historical_sha256"], relocation["current_sha256"])
        current = self.project / audit.TRAINER
        current.write_bytes(current.read_bytes() + b"unexpected_change = True\n")
        with self.assertRaisesRegex(ValueError, "beyond"):
            audit.verify_source_hashes(self.project, hashes)

    def test_archived_and_unmodified_source_hashes_are_enforced(self):
        hashes = self.source_fixture()
        archived = self.project / audit.ARCHIVED_TRAINER
        original = archived.read_bytes()
        archived.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "Archived"):
            audit.verify_source_hashes(self.project, hashes)
        archived.write_bytes(original)
        self.write("src/early_winter/scoring_v3.py", b"changed scoring")
        with self.assertRaisesRegex(ValueError, "Historical source"):
            audit.verify_source_hashes(self.project, hashes)

    def test_import_and_help_do_not_read_or_write_artifacts(self):
        module = importlib.util.module_from_spec(SPEC)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("artifact read")), \
             patch.object(Path, "read_text", side_effect=AssertionError("artifact read")), \
             patch.object(Path, "write_text", side_effect=AssertionError("artifact write")):
            SPEC.loader.exec_module(module)
            with patch("builtins.print"), self.assertRaises(SystemExit) as caught:
                module.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

    def test_cli_preserves_historical_and_existing_reports(self):
        run = self.project / "run"
        run.mkdir()
        historical = run / "independent_audit.json"
        historical.write_text("original", encoding="utf-8")
        other = self.project / "previous.json"
        other.write_text("previous", encoding="utf-8")
        for target in (historical, other):
            with patch.object(audit, "verify") as verify, self.assertRaises(SystemExit):
                audit.main(["--run", str(run), "--output", str(target)])
            verify.assert_not_called()
        self.assertEqual(historical.read_text(encoding="utf-8"), "original")
        self.assertEqual(other.read_text(encoding="utf-8"), "previous")

    def test_default_cli_only_prints(self):
        with patch.object(audit, "verify", return_value={"passed": True}), \
             patch.object(Path, "open", side_effect=AssertionError("unexpected output file")), \
             patch("builtins.print") as printed:
            self.assertEqual(audit.main([]), 0)
        printed.assert_called_once()


if __name__ == "__main__":
    unittest.main()
