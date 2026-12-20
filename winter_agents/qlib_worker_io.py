"""Call Winter's local Qlib interpreter without inheriting the app's import path."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from . import qlib_portfolio_data
from .output_language import wording


def run_worker(script, payload, *, output_language="zh-Hant", isolated=False):
    try:
        python = qlib_portfolio_data.worker_python()
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    with TemporaryDirectory(prefix="winter-qlib-") as directory:
        job_dir = Path(directory)
        request, response = job_dir / "input.json", job_dir / "result.json"
        request.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
        if isolated:
            env = {k: v for k, v in env.items()
                   if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
            env.update(HOME=directory, USERPROFILE=directory, OPENBLAS_NUM_THREADS="1",
                       PYTHONDONTWRITEBYTECODE="1")
        env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1")
        try:
            proc = subprocess.run([str(python), str(script), "--input", str(request), "--output", str(response)],
                                  cwd=job_dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding="utf-8", errors="replace", timeout=300,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            t = wording(output_language)
            raise ValueError(t("Qlib 在五分鐘內未完成本機回測。", "The local Qlib backtest exceeded five minutes.")) from exc
        if proc.returncode or not response.is_file():
            lines = (proc.stdout or "").strip().splitlines()
            reason = lines[-1][:800] if lines else f"worker exit {proc.returncode}"
            raise ValueError(f"Qlib 回測失敗 / Qlib backtest failed: {reason}")
        return json.loads(response.read_text(encoding="utf-8"))
