"""Optional Winter installer. Run with Python 3.12, Git, Node >=22.22 and npm.

Installs the official PyPI package and the matching production frontend.
Does not configure providers, launch a service or use Winter's main environment.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv

ENGINE = Path(__file__).resolve().parents[1]
ENV = ENGINE / ".venv-vibe"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
VERSION = "0.1.20"
COMMIT = "7ee39fc034287a390dc6e5da4b6095f779660f2b"
REPO = "https://github.com/HKUDS/Vibe-Trading.git"


def frontend_ready(frontend: Path) -> bool:
    stamp = frontend / "source-commit.txt"
    return (
        stamp.is_file() and stamp.read_text(encoding="ascii").strip() == COMMIT
        and (frontend / "dist/index.html").is_file()
        and any((frontend / "dist/assets").glob("*.js"))
    )


def build_frontend(frontend: Path) -> None:
    if frontend.exists() or frontend.is_symlink():
        raise SystemExit(f"Move the incomplete or mismatched frontend aside first: {frontend}")
    git, npm = shutil.which("git"), shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not git or not npm or not shutil.which("node"):
        raise SystemExit("Install Git, Node.js 22.22+ and npm, then run this installer again.")
    with tempfile.TemporaryDirectory(prefix="winter-vibe-") as folder:
        src = Path(folder) / "source"
        subprocess.run([git, "clone", "--depth", "1", "--filter=blob:none",
                        "--sparse", "--config", "core.longpaths=true", "--branch",
                        "v" + VERSION, REPO, str(src)], check=True)
        commit = subprocess.check_output([git, "rev-parse", "HEAD"], cwd=src, text=True).strip()
        if commit != COMMIT:
            raise SystemExit("Unexpected Vibe release commit. Frontend build stopped.")
        subprocess.run([git, "sparse-checkout", "set", "frontend"], cwd=src, check=True)
        # Vite embeds VITE_* values in browser assets. Use upstream defaults.
        build_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("VITE_")}
        build_env["npm_config_cache"] = str(Path(folder) / "npm-cache")
        for args in (["ci", "--ignore-scripts", "--include=dev", "--no-fund", "--no-audit"],
                     ["run", "build"]):
            subprocess.run([npm, *args], cwd=src / "frontend", check=True, env=build_env)
        with tempfile.TemporaryDirectory(dir=frontend.parent) as stage:
            target = Path(stage) / "frontend"
            shutil.copytree(src / "frontend/dist", target / "dist")
            for name in ("LICENSE", "NOTICE"):
                shutil.copy2(src / name, target)
            (target / "source-commit.txt").write_text(commit + "\n", encoding="ascii")
            if not frontend_ready(target):
                raise SystemExit("Missing production frontend files.")
            target.rename(frontend)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify an installation offline.")
    check = parser.parse_args().check
    if ENV.resolve() != ENV:
        raise SystemExit("Vibe environment must not redirect to another directory.")
    if not check and not ENV.exists():
        if sys.version_info[:2] != (3, 12):
            raise SystemExit("Use Python 3.12 to create the dedicated environment.")
        venv.EnvBuilder(with_pip=True).create(ENV)
    if not PYTHON.is_file():
        raise SystemExit("Missing Vibe environment. Run the installer with Python 3.12.")
    code = ("import sys,sysconfig; from pathlib import Path; "
            "assert sys.version_info[:2] == (3,12) and sys.prefix != sys.base_prefix; "
            "assert Path(sys.prefix).resolve() == Path(sys.argv[1]); "
            "print(sysconfig.get_path('purelib'))")
    python = [str(PYTHON), "-I", "-X", "utf8"]
    lib = Path(subprocess.check_output([*python, "-c", code, str(ENV)], encoding="utf-8").strip())
    if not lib.resolve().is_relative_to(ENV):
        raise SystemExit("Unexpected Python environment.")
    pip = [*python, "-m", "pip", "--isolated", "--disable-pip-version-check"]
    if not check:
        subprocess.run([*pip, "install", "--no-cache-dir", "--no-compile",
                        "-r", str(ENGINE / "requirements-vibe.txt")], check=True)
    subprocess.run([*pip, "check"], check=True)
    subprocess.run([*python, "-c", "import importlib.metadata as m; "
                    f"assert m.version('vibe-trading-ai') == {VERSION!r}"], check=True)
    if not all((lib / f).is_file() for f in ("api_server.py", "src/factors/factor_analysis_core.py")):
        raise SystemExit("Incomplete Vibe package.")
    frontend = lib.parent / "frontend"
    if not frontend_ready(frontend):
        if check:
            raise SystemExit("Missing or mismatched Vibe frontend.")
        build_frontend(frontend)
    print(f"Vibe-Trading {VERSION} is installed with frontend {COMMIT[:12]}.")


if __name__ == "__main__":
    main()
