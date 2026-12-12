"""Verify the three optional offline model tests against a trusted Windows installation.

Run with the Winter app's Python environment (including FastEmbed and Qdrant).
The checkout supplies the tested code. Only the named runtimes are staged from
--installation. The embedding index, user documents and model locks stay out.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.step0_isolated_baseline_tests import _make_ignore, suite_environment


CASES = {
    "sector": "tests.test_news_sector_strategy.SectorStrategyTest.test_pinned_model_distinguishes_regulated_utilities_and_opposing_news",
    "ocr": "tests.test_document_parser.DocumentParserTests.test_native_table_scanned_chart_and_mixed_page",
    "embeddings": "tests.test_knowledge_hybrid.RealLocalEmbeddingTests.test_pretrained_chinese_paraphrase_and_cross_language",
}


def _copy(source: Path, target: Path, relative: str):
    path = source / relative
    if not path.is_file() or path.resolve(strict=True) != path or not path.is_relative_to(source):
        raise ValueError(f"Missing or redirected runtime file: {relative}")
    destination = target / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, destination)


def _stage_sector(source, target):
    from winter_agents import vibe_local_model as model

    home = ".local/winter-model/"
    binaries = json.loads(model.MANIFEST.read_text(encoding="utf-8"))
    for name in binaries:
        if Path(name).name != name:
            raise ValueError("Unexpected executable path in llama.cpp manifest")
        _copy(source, target, home + model.BIN.name + "/" + name)
    if (source / home / model.MODEL_FILE).stat().st_size != model.MODEL_BYTES:
        raise ValueError("Incorrect Qwen model size")
    _copy(source, target, home + model.MODEL_FILE)
    # Production status() verifies model bytes, all executable hashes and Vulkan
    # availability before _constrained can run the actual test.
    return {"model": model.MODEL_NAME, "pinned_sha256": model.MODEL_SHA, "backend": model.ENGINE_NAME}


def _stage_ocr(source, target):
    env = ".venv-documents/"
    for name in ("pyvenv.cfg", ".winter-ocr-ready", "Scripts/python.exe"):
        _copy(source, target, env + name)
    packages = Path(env) / "Lib/site-packages"
    if (source / packages).resolve(strict=True) != source / packages:
        raise ValueError("Redirected document parser packages")
    shutil.copytree(source / packages, target / packages, ignore=_make_ignore(source / packages))
    return {"runtime": (target / env / ".winter-ocr-ready").read_text(encoding="utf-8").strip()}


def _stage_embeddings(source, target):
    cache = ".local/rag/"
    _copy(source, target, cache + "settings.json")
    settings = json.loads((target / cache / "settings.json").read_text(encoding="utf-8"))
    model = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    if settings["model_name"] != model:
        raise ValueError("Expected Winter's multilingual MiniLM cache")
    folder = cache + "models/models--Qdrant--paraphrase-multilingual-MiniLM-L12-v2-onnx-Q/"
    for name in ("refs/main", "files_metadata.json"):
        _copy(source, target, folder + name)
    revision = (target / folder / "refs/main").read_text(encoding="ascii").strip()
    if len(revision) != 40 or not all(c in "0123456789abcdef" for c in revision):
        raise ValueError("Invalid local embedding revision")
    _copy(source, target, folder + f"trees/{revision}.json")
    for name in ("config.json", "model_optimized.onnx", "special_tokens_map.json",
                 "tokenizer_config.json", "tokenizer.json"):
        _copy(source, target, folder + f"snapshots/{revision}/{name}")
    # The production FastEmbed provider checks the artifact fingerprint.
    return {"model": model, "revision": revision, "fingerprint": settings["model_fingerprint"]}


def verify(name, installation, logs):
    started = time.monotonic()
    case = CASES[name]
    result = {"test": case, "passed": False}
    # Leave room for bundled geos DLL names under a long Windows sandbox TEMP.
    with tempfile.TemporaryDirectory(prefix="wm") as temp:
        root = Path(temp).resolve() / "w"
        if root.is_relative_to(ROOT) or root.is_relative_to(installation):
            raise ValueError("The temporary directory must be outside both Winter trees")
        shutil.copytree(ROOT, root, ignore=_make_ignore(ROOT))
        cwd = root if name == "sector" else root / "engine"
        (cwd / "tests/__init__.py").touch(exist_ok=True)
        env = suite_environment(root)
        env.update(WINTER_TEST_CASE_RESULTS="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   HF_HUB_DISABLE_TELEMETRY="1", ANONYMIZED_TELEMETRY="false", PYTHONNOUSERSITE="1",
                   LOCALAPPDATA=temp, APPDATA=temp, TEMP=temp, TMP=temp, TMPDIR=temp)
        if name == "sector":
            env["WINTER_TEST_LOCAL_SECTOR_MODEL"] = "1"
        if name == "embeddings":
            env["EARLY_WINTER_TEST_LOCAL_EMBEDDINGS"] = "1"
        stage = {"sector": _stage_sector, "ocr": _stage_ocr, "embeddings": _stage_embeddings}[name]
        result["inputs"] = stage(installation / "engine", root / "engine")
        file = cwd / "tests" / (case.split(".")[1] + ".py")
        result["test_file_sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
        with (logs / f"local-{name}.log").open("wb") as output:
            process = subprocess.run([sys.executable, "-B", str(root / "scripts/step0_test_worker.py"), case],
                                     cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT, timeout=1000)
        report = root / "test-results.json"
        data = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
        result.update(exit_code=process.returncode, worker=data,
                      passed=process.returncode == 0 and data.get("passed") == [case] and data.get("run") == 1)
    result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", required=True, type=Path, help="Trusted local Winter installation")
    parser.add_argument("--logs", type=Path, required=True, help="External directory for local-*.log and JSON")
    parser.add_argument("--only", choices=CASES, action="append")
    args = parser.parse_args()
    installation = args.installation.resolve(strict=True)
    logs = args.logs.resolve()
    if logs.is_relative_to(installation):
        parser.error("Choose a report directory outside the installed Winter")
    logs.mkdir(parents=True, exist_ok=True)
    failed = False
    for name in args.only or CASES:
        print(f"Running {name}", flush=True)
        try:
            result = verify(name, installation, logs)
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
            result = {"test": CASES[name], "passed": False, "error": str(exc)}
        (logs / f"local-{name}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result), flush=True)
        failed |= not result["passed"]
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
