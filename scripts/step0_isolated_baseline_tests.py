"""Step 0: Run all 4 existing test suites in a temporary code copy so live DBs are never touched."""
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
}

SUITES = [
    ("root_tests", ".", ["tests"]),
    ("engine_tests", "engine", ["tests"]),
    ("news_tests", "engine/modules/news", ["tests"]),
    ("engine_ui_tests", "engine", ["ui_tests"]),
]


def _make_ignore(source_root: Path):
    def _ignore(directory: str, names: list[str]) -> set[str]:
        rel = Path(directory).resolve().relative_to(source_root.resolve())
        ignored = {n for n in names if n in IGNORE_NAMES or n.startswith(".venv")}
        if rel in (Path("data"), Path("engine/modules/news/data"), Path("engine/memory_training/private")):
            ignored.update(
                n for n in names if n.endswith((".sqlite3", ".sqlite", ".db", ".log", ".lock", "-wal", "-shm"))
            )
        return ignored
    return _ignore


def run_suite(python_exe: Path, copy_root: Path, source_root: Path, name: str, rel_cwd: str, targets: list[str]) -> dict:
    cwd = copy_root / rel_cwd
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["WINTER_ISOLATED_TEST"] = "1"
    env["NEWS_DATA_DIR"] = str(copy_root / "engine/modules/news/data")
    env["EARLY_WINTER_WORKBENCH_DB"] = str(copy_root / "engine/.local/workbench.sqlite3")
    env["EARLY_WINTER_KNOWLEDGE_DB"] = str(copy_root / "engine/memory_training/private/knowledge.db")
    env["EARLY_WINTER_WEEKLY_DB"] = str(copy_root / "engine/memory_training/private/weekly_market.sqlite3")
    env["EARLY_WINTER_NDX_DATA_DIR"] = str(copy_root / "engine/.local/ndxbots")
    for k, v in list(env.items()):
        if str(source_root).lower() in v.lower() and k not in {"PATH", "VIRTUAL_ENV"}:
            env.pop(k, None)

    cmd = [str(python_exe), "-B", "-m", "unittest", "discover", "-s", targets[0], "-p", "test_*.py"]
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-30:]
    return {"suite": name, "cwd": rel_cwd, "exit_code": proc.returncode, "tail": tail}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--report", type=Path, default=ROOT.parent / f"step0-baseline-tests-{datetime.now():%Y%m%d-%H%M%S}.json")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="winter-step0-tests-") as tmp:
        copy_root = Path(tmp) / "winter"
        shutil.copytree(ROOT, copy_root, ignore=_make_ignore(ROOT))
        (copy_root / "data").mkdir(parents=True, exist_ok=True)
        (copy_root / "engine/.local").mkdir(parents=True, exist_ok=True)
        (copy_root / "engine/modules/news/data").mkdir(parents=True, exist_ok=True)

        results = []
        for name, rel_cwd, targets in SUITES:
            if not (copy_root / rel_cwd / targets[0]).is_dir():
                continue
            print(f"=== Running {name} ===")
            res = run_suite(args.python, copy_root, ROOT, name, rel_cwd, targets)
            print(f"  exit_code={res['exit_code']} | {res['tail'][-1] if res['tail'] else '(empty)'}")
            results.append(res)

    payload = {"recorded_at": datetime.now().isoformat(), "source_root": str(ROOT), "suites": results}
    args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report saved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
