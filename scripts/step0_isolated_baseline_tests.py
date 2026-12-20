"""Run Winter test suites against disposable source copies without local user data."""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from .stage_research_inputs import stage_development_inputs, stage_research_inputs
else:
    from stage_research_inputs import stage_development_inputs, stage_research_inputs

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
WINDOWS_PATH_CASES = (
    "test_research_experiment_boundaries.ResearchBoundaries.test_json_writer_and_budget_reject_windows_junction_paths",
    "test_research_experiment_store.ExperimentStoreTests.test_symlink_destination_is_rejected_if_supported",
)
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


def stage_market_inputs(data_dir: Path, copy_root: Path) -> int:
    """Stage pinned non-account inputs, without importing the installation or its databases."""
    source = data_dir.resolve(strict=True)
    approved = json.loads(Path(__file__).with_name("test_market_inputs.json").read_text(encoding="utf-8"))
    for rel, digest in list(approved.items()):
        if not rel.startswith("custom_pool/manifests/"):
            continue
        source_manifest = source / rel
        if not source_manifest.resolve().is_relative_to(source):
            raise ValueError("Manifest outside snapshot")
        raw = source_manifest.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Market input checksum mismatch: {rel}")
        for entry in json.loads(raw)["files"].values():
            for sha in entry["raw"].values():
                if sha:
                    approved[f"custom_pool/objects/{sha}.json"] = sha
    for rel, digest in approved.items():
        path = source / rel
        target = copy_root / "data" / rel
        if (not path.resolve().is_relative_to(source) or
                not target.resolve().is_relative_to((copy_root / "data").resolve())):
            raise ValueError(f"Invalid snapshot path: {rel}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Market input checksum mismatch: {rel}")
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("xb") as f:
            f.write(raw)
    return len(approved)


def stage_price_panel(panel: Path, copy_root: Path) -> None:
    raw = panel.read_bytes()
    if hashlib.sha256(raw).hexdigest() != "d3b7b646e229ab7060883accd834da065b6c2163cd8a6da16f174619159da6ae":
        raise ValueError("Unrecognized daily market panel")
    target = copy_root / "engine/data/panel/daily.parquet"
    target.parent.mkdir(exist_ok=True, parents=True)
    with target.open("xb") as f:
        f.write(raw)


def run_suite(python_exe: Path, copy_root: Path, name: str, *, workers=None, case_results=False) -> dict:
    rel_cwd, folder = SUITES.get(name, (".", "tests"))
    if name == "windows_paths":
        rel_cwd, folder = SUITES["engine_tests"]
        case_results = True
    cwd = copy_root / rel_cwd
    env = suite_environment(copy_root)
    env.update(workers or {})
    if case_results:
        env["WINTER_TEST_CASE_RESULTS"] = "1"
    if name == "windows_paths":
        targets = ["discover", "-s", folder, "-p", "test_research_experiment_*.py", "-v"]
        for case in WINDOWS_PATH_CASES:
            targets.extend(["-k", case])
    elif name == "us_research":
        names = ("test_p11_*", "test_alpha_*", "test_fusion_*", "test_continuous_*",
                 "test_science_*", "test_strategy_rsi_*", "test_phase7", "test_regime_review*",
                 "test_position_review*", "test_rights_review*", "test_settlement_review*",
                 "test_step0_backup_and_isolation", "test_macro_coverage*", "test_macro_paper",
                 "test_macro_unattended", "test_ops_supervisor", "test_macro_execution_integration")
        selected = sorted({p.stem for prefix in names for p in (cwd / folder).glob(prefix + ".py")})
        if not all(any(s.startswith(prefix) for s in selected) for prefix in
                   ("test_fusion_", "test_p11_", "test_continuous_", "test_strategy_rsi_", "test_alpha_")):
            return {"suite": name, "cwd": rel_cwd, "exit_code": 1, "tail": ["Incomplete research tests"]}
        targets = ["tests." + test for test in selected]
    elif name == "focused":
        targets = [f"tests.{p.stem}" for p in sorted((cwd / folder).glob("test_step*.py"))]
        targets += [
            "tests.test_production_wiring_integration",
            "tests.test_commander_chat_ui",
            "tests.test_default_investment_route",
            "tests.test_semantic_dispatch",
            "tests.test_macro_connection_ui",
            "tests.test_macro_research",
            "tests.test_vibe_source_review",
            "tests.test_auto_sector_intents",
            "tests.test_research_handoff",
            "tests.test_portable_data",
            "tests.test_announcement_continuation",
            "tests.test_strategy_model",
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
    lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
    tail = lines[-(160 if proc.returncode else 30):]
    result = {"suite": name, "cwd": rel_cwd, "exit_code": proc.returncode, "tail": tail}
    if case_results:
        path = copy_root / "test-results.json"
        if path.is_file():
            result["cases"] = json.loads(path.read_text(encoding="utf-8"))
            if name == "windows_paths" and set(result["cases"]["passed"]) != set(WINDOWS_PATH_CASES):
                result["exit_code"] = 1
                result["tail"].append("Both native Windows link tests must run without skips")
        else:
            result["exit_code"] = proc.returncode or 1
            result["tail"].append("Missing test case results")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case-results", action="store_true", help="Include test and subtest identifiers in the local JSON report")
    parser.add_argument("--market-data", type=Path, help="Root of pinned public Winter market snapshots for root tests")
    parser.add_argument("--price-panel", type=Path, help="Pinned daily.parquet input for NDXBots parity tests")
    parser.add_argument("--research-runs", type=Path, help="Original engine/runs with the pinned stage 1–4 backtests")
    parser.add_argument("--development-data", type=Path, help="Original engine/research_history with the issuer cases and factor archive")
    parser.add_argument("--qlib-python", type=Path, help="Python from the isolated Qlib environment")
    parser.add_argument("--vibe-python", type=Path, help="Python from the isolated Vibe environment")
    parser.add_argument("--vibe-research-dir", type=Path,
                        help="Read only the three pinned Vibe research reports and their historical prices")
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--suite", action="append", choices=[*SUITES, "focused", "us_research", "windows_paths"],
                        help="Select suites (repeatable). Default: all five suites.")
    parser.add_argument("--report", type=Path, default=ROOT.parent / f"step0-baseline-tests-{datetime.now():%Y%m%d-%H%M%S}.json")
    args = parser.parse_args(argv)
    workers = {}
    for tool in ("qlib", "vibe"):
        interpreter = getattr(args, tool + "_python")
        if interpreter is None:
            interpreter = ROOT / "engine" / (".venv-" + tool) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not interpreter.is_file():
                continue
        if not interpreter.is_file():
            parser.error(f"Missing {tool} interpreter: {interpreter}")
        workers[f"WINTER_{tool.upper()}_PYTHON"] = str(interpreter.absolute())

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
            staged = stage_market_inputs(args.market_data, copy_root) if args.market_data and name == "root_tests" else 0
            if staged:
                workers["WINTER_TEST_MARKET_DATA"] = "1"
            if args.price_panel and name == "root_tests":
                stage_price_panel(args.price_panel, copy_root)
                staged += 1
            research_files = 0
            if args.vibe_research_dir and name == "root_tests":
                if __package__:
                    from .step0_vibe_research import stage_vibe_research
                else:
                    from step0_vibe_research import stage_vibe_research
                research_files += stage_vibe_research(args.vibe_research_dir, copy_root)
            if args.research_runs and name in ("engine_tests", "engine_ui_tests"):
                research_files += stage_research_inputs(args.research_runs, copy_root / "engine/runs")
            if args.development_data and name == "engine_tests":
                research_files += stage_development_inputs(args.development_data, copy_root / "engine/research_history")
            science = {}
            if name in ("us_research", "root_tests") and os.name=="nt" and (ROOT/"engine/.venv-gsquant/Scripts/python.exe").is_file():
                if __package__:
                    from .step0_science_inputs import stage_science
                else:
                    from step0_science_inputs import stage_science
                science = stage_science(ROOT, copy_root)
            res = run_suite(python_exe=args.python.absolute(), copy_root=copy_root, name=name,
                            workers=workers if name in ("root_tests","us_research") else None, case_results=args.case_results)
            if science:
                res["science_runtime"] = science
            res["staged_market_files"] = staged
            res["staged_research_files"] = research_files
            res["optional_workers"] = sorted(k for k in workers if k.endswith("_PYTHON")) if name == "root_tests" else []
            print(f"  exit_code={res['exit_code']}", *res["tail"], sep="\n", flush=True)
            results.append(res)

    payload = {"recorded_at": datetime.now().isoformat(), "source_root": str(ROOT), "suites": results}
    args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report saved: {args.report}")
    return int(any(result["exit_code"] != 0 for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
