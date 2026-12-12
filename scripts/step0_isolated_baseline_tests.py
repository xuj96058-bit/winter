"""Run Winter test suites against disposable source copies without local user data."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

IGNORE_NAMES = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    ".venv-documents",
    ".venv-gsquant",
    ".venv-qlib",
    ".venv-vibe",
    ".venv-yahoo-mcp",
    ".local",
    ".files",
    "runs",
    "research_history",
    "research_inputs",
    "archive",
    ".streamlit",
    ".chainlit",
    "outputs",
    "secrets.toml",
}

SUITES = {
    "root_tests": (".", "tests"),
    "engine_tests": ("engine", "tests"),
    "news_tests": ("engine/modules/news", "tests"),
    "engine_ui_tests": ("engine", "ui_tests"),
    "ndxbots_tests": ("engine/vendor/ndxbots", "tests"),
}
LOCAL_DIRS = {
    Path(p) for p in ("data", "engine/data", "engine/modules/news/data",
                      "engine/memory_training/private", "engine/vendor/ndxbots/data",
                      "engine/vendor/ndxbots/logs")
}


def _make_ignore(source_root: Path):
    def _ignore(directory: str, names: list[str]) -> set[str]:
        rel = Path(directory).resolve().relative_to(source_root.resolve())
        return {
            n for n in names if n in IGNORE_NAMES or rel / n in LOCAL_DIRS
            or n.startswith((".venv", ".env")) and n != ".env.example"
            or n.lower().endswith((".sqlite3", ".sqlite", ".db", ".log", ".auto.lock", "-wal", "-shm", ".key", ".pem"))
            or (Path(directory) / n).is_symlink() or (Path(directory) / n).is_junction()
        }
    return _ignore


def suite_environment(copy_root: Path) -> dict[str, str]:
    # In particular, never pass the user's model/broker keys, endpoints or DB overrides.
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
            "SYSTEMDRIVE", "LANG", "LC_ALL", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env["HOME"] = env["USERPROFILE"] = str(copy_root)
    env["USERNAME"] = env["USER"] = env["LOGNAME"] = "winter-test"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["WINTER_ISOLATED_TEST"] = "1"
    env["WINTER_TEST_ROOT"] = str(copy_root)
    env["WINTER_BUDGET_DB"] = str(copy_root / "data/commander/winter_a5.sqlite3")
    env["PYTHONPATH"] = os.pathsep.join(str(copy_root / p) for p in (
        ".", "engine/src", "engine/vendor/ndxbots/src", "engine", "engine/modules/news"))
    env["NEWS_DATA_DIR"] = str(copy_root / "engine/modules/news/data")
    env["EARLY_WINTER_WORKBENCH_DB"] = str(copy_root / "engine/.local/workbench.sqlite3")
    env["EARLY_WINTER_KNOWLEDGE_DB"] = str(copy_root / "engine/memory_training/private/knowledge.db")
    env["EARLY_WINTER_WEEKLY_DB"] = str(copy_root / "engine/memory_training/private/weekly_market.sqlite3")
    env["EARLY_WINTER_NDX_DATA_DIR"] = str(copy_root / "engine/.local/ndxbots")
    return env


def run_suite(python_exe: Path, copy_root: Path, name: str) -> dict:
    rel_cwd, folder = SUITES.get(name, (".", "tests"))
    cwd = copy_root / rel_cwd
    env = suite_environment(copy_root)
    if name == "focused":
        targets = [f"tests.{p.stem}" for p in sorted((cwd / folder).glob("test_step*.py"))]
        targets += [
            "tests.test_production_wiring_integration",
            "tests.test_commander_chat_ui",
            "tests.test_default_investment_route",
            "tests.test_semantic_dispatch",
            "tests.test_macro_connection_ui",
            "tests.test_macro_research",
            "tests.test_vibe_source_review",
            "tests.test_portable_data",
            "tests.test_strategy_model.ModelDraftTests.test_desktop_forwards_only_reader_entered_openai_key_for_strategy_drafting",
        ]
    else:
        targets = ["discover", "-s", folder, "-p", "test_*.py"]
    if not any((cwd / folder).glob("test_*.py")):
        return {"suite": name, "cwd": rel_cwd, "exit_code": 1, "tail": ["Missing tests"]}
    # Unqualified "tests.*" imports must belong to this suite and not to
    # another tests package on PYTHONPATH. Only modify the disposable copy.
    (cwd / folder / "__init__.py").touch(exist_ok=True)
    worker = Path(__file__).with_name("step0_test_worker.py").resolve()
    cmd = [str(python_exe), "-B", str(worker), *targets]
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-30:]
    return {"suite": name, "cwd": rel_cwd, "exit_code": proc.returncode, "tail": tail}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--suite", action="append", choices=[*SUITES, "focused"],
                        help="Select suites (repeatable). Default: all five suites.")
    parser.add_argument("--report", type=Path, default=ROOT.parent / f"step0-baseline-tests-{datetime.now():%Y%m%d-%H%M%S}.json")
    args = parser.parse_args(argv)

    results = []
    for name in args.suite or SUITES:
        with tempfile.TemporaryDirectory(prefix="winter-step0-tests-") as tmp:
            copy_root = Path(tmp).resolve() / "winter"
            if copy_root.is_relative_to(ROOT):
                parser.error("The temporary directory must be outside the Winter checkout")
            shutil.copytree(ROOT, copy_root, ignore=_make_ignore(ROOT))
            for folder in ("data/commander", "engine/.local", "engine/modules/news/data", "engine/memory_training/private"):
                (copy_root / folder).mkdir(parents=True, exist_ok=True)
            print(f"=== Running {name} ===", flush=True)
            res = run_suite(args.python.resolve(), copy_root, name)
            print(f"  exit_code={res['exit_code']}", *res["tail"], sep="\n", flush=True)
            results.append(res)

    payload = {"recorded_at": datetime.now().isoformat(), "source_root": str(ROOT), "suites": results}
    args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report saved: {args.report}")
    return int(any(result["exit_code"] != 0 for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
