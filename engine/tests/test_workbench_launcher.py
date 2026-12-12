"""Launcher tests use synthetic interpreters and never start a server."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("workbench_launcher", ROOT / "scripts/start_workbench.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class WorkbenchLauncherTests(unittest.TestCase):
    def test_candidate_preference_and_paths_with_spaces(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            root = Path(directory) / "project with spaces"
            local = root / ".venv/Scripts/python.exe"
            override = Path(directory) / "explicit/python.exe"
            legacy = Path(directory) / "home/Downloads/ndxbots/.venv/Scripts/python.exe"
            for path in (local, override, legacy):
                path.parent.mkdir(parents=True)
                path.touch()
            result = launcher.interpreter_candidates(root, {"EARLY_WINTER_PYTHON": str(override)},
                        Path(directory) / "home", str(local), which=lambda name: None)
            self.assertEqual(result, [[str(local)], [str(override)]])
            self.assertNotIn([str(legacy)], result)

    def test_broken_windows_alias_skips_to_working_interpreter(self):
        run = Mock(side_effect=[OSError("unusable alias"), SimpleNamespace(returncode=0)])
        self.assertEqual(launcher.select_python(ROOT, candidates=[["alias"], ["real"]], run=run), ["real"])

    def test_no_usable_python_reports_actionable_error(self):
        run = Mock(return_value=SimpleNamespace(returncode=1))
        with self.assertRaisesRegex(launcher.LaunchError, "Python 3.10"):
            launcher.select_python(ROOT, candidates=[["old"]], run=run)

    def test_dependencies_require_new_streamlit_and_no_installs(self):
        for result in [SimpleNamespace(returncode=1, stdout="private traceback"),
                       SimpleNamespace(returncode=0, stdout=json.dumps({"streamlit": "1.66.0", "pandas": "2", "plotly": "6"})),
                       SimpleNamespace(returncode=0, stdout="not json")]:
            run = Mock(return_value=result)
            with self.subTest(result=result), self.assertRaises(launcher.LaunchError) as caught:
                launcher.check_dependencies(["python with spaces"], ROOT, run=run)
            self.assertIn("requirements-ui.txt", str(caught.exception))
            self.assertNotIn("private traceback", str(caught.exception))
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("install", run.call_args.args[0])

    def test_valid_versions_returned(self):
        versions = {"streamlit": "1.66.1", "pandas": "3.1.0", "plotly": "6.9.0"}
        run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(versions)))
        self.assertEqual(launcher.check_dependencies(["python"], ROOT, run=run), versions)

    def test_server_arguments_bind_local_and_use_exact_app(self):
        root = Path("C:/project with spaces")
        command = launcher.server_command(["C:/Python folder/python.exe"], root, 8512)
        self.assertEqual(command[:4], ["C:/Python folder/python.exe", "-m", "streamlit", "run"])
        self.assertIn(str(root / "winter_app.py"), command)
        self.assertIn("--server.address=127.0.0.1", command)
        self.assertIn("--server.port=8512", command)
        self.assertIn("--server.headless=true", command)

    def test_occupied_port_reports_conflict_without_reuse(self):
        listener = Mock()
        listener.__enter__ = Mock(return_value=listener)
        listener.__exit__ = Mock(return_value=False)
        listener.bind.side_effect = OSError("busy")
        with patch.object(launcher.socket, "socket", return_value=listener):
            with self.assertRaisesRegex(launcher.LaunchError, "--port 8511"):
                launcher.ensure_port_available(8510)

    def test_check_does_not_start_server(self):
        with patch.object(launcher, "select_python", return_value=["python"]), \
             patch.object(launcher, "check_dependencies", return_value={"streamlit": "1.66.1"}), \
             patch.object(Path, "is_file", return_value=True), \
             patch.object(launcher, "run_server") as run_server, patch("builtins.print"):
            self.assertEqual(launcher.main(["--check"]), 0)
        run_server.assert_not_called()

    def test_bad_port_does_not_launch(self):
        with patch.object(launcher, "run_server") as run_server, \
             patch("sys.stderr"), self.assertRaises(SystemExit):
            launcher.main(["--port", "80"])
        run_server.assert_not_called()


if __name__ == "__main__":
    unittest.main()
