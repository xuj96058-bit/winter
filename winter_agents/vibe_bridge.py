"""Launch the read-only Vibe Alpha Zoo with an isolated Python environment."""
from __future__ import annotations

import atexit
import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "engine" / ".venv-vibe"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
if os.environ.get("WINTER_ISOLATED_TEST") == "1" and os.environ.get("WINTER_VIBE_PYTHON"):
    PY = Path(os.environ["WINTER_VIBE_PYTHON"])
    VENV = PY.parent.parent
STATE = ROOT / "engine" / ".local" / "winter-vibe"
WORKER = Path(__file__).with_name("vibe_worker.py")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.RLock()
_child = None
_url = ""
_version = "0.1.20"
_frontend_commit = "7ee39fc034287a390dc6e5da4b6095f779660f2b"


def environment():
    # Do not inherit Python paths, cloud tokens, provider profiles or shell settings.
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "TZ"}}
    for name, path in {"HOME": STATE, "USERPROFILE": STATE,
                       "TEMP": STATE / "tmp", "TMP": STATE / "tmp",
                       "APPDATA": STATE / "config", "LOCALAPPDATA": STATE / "local",
                       "VIBE_TRADING_HOME": STATE / ".vibe-trading"}.items():
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    paths = [str(PY.parent)]
    if os.name == "nt":
        win = Path(os.environ["SYSTEMROOT"])
        paths.extend(map(str, [win / "System32", win]))
    else:
        paths.append(os.defpath)
    env.update(PATH=os.pathsep.join(paths), PYTHONUTF8="1", PYTHONNOUSERSITE="1",
               PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
               DO_NOT_TRACK="1", LANGSMITH_TRACING="false")
    return env


def package_path():
    return (VENV / "Lib/site-packages" if os.name == "nt" else
            next(VENV.glob("lib/python*/site-packages"), VENV / "lib/site-packages"))


def status():
    with _lock:
        pkg = package_path()
        version = _version if (pkg / f"vibe_trading_ai-{_version}.dist-info").is_dir() else ""
        installed = bool(PY.is_file() and version and (pkg / "src/factors/registry.py").is_file()
                         and (pkg / "src/factors/zoo").is_dir())
        frontend = pkg.parent / "frontend"
        try:
            web_installed = bool(installed and WORKER.is_file()
                                 and (frontend / "source-commit.txt").read_text(encoding="ascii").strip() == _frontend_commit
                                 and (frontend / "dist/index.html").is_file()
                                 and any((frontend / "dist/assets").glob("AlphaZoo-*.js")))
        except (OSError, UnicodeError):
            web_installed = False
        running = _child is not None and _child.poll() is None
        return dict(installed=installed, web_installed=web_installed, version=version, running=running,
                    url=_url if running else "", reason="" if installed else
                    "缺少 Vibe-Trading 因子庫。 / Vibe factor package missing.")


def start():
    global _child, _url
    with _lock:
        info = status()
        if info["running"]:
            return info["url"]
        if not info["installed"]:
            raise RuntimeError(info["reason"])
        if not info["web_installed"]:
            raise RuntimeError("原生網頁或連接程式不完整。 / Native frontend or launcher missing.")
        stop()  # Close handles if an earlier worker exited unexpectedly.
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", 18769))
            except OSError:
                sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = environment()
        _url = f"http://127.0.0.1:{port}"
        marker = secrets.token_hex(20)
        with (STATE / "service.log").open("ab") as log:
            _child = subprocess.Popen([str(PY), "-I", "-B", "-X", "utf8", str(WORKER),
                                      "web", str(port), marker], cwd=STATE, env=env,
                                      stdin=subprocess.PIPE, stdout=log, stderr=log,
                                      creationflags=FLAGS)
        opener = build_opener(ProxyHandler({}))
        end = time.monotonic() + 90
        while _child.poll() is None and time.monotonic() < end:
            try:
                with opener.open(_url + "/winter-ready", timeout=1) as r:
                    if r.read(100).decode("ascii") == marker:
                        return _url
            except (OSError, UnicodeError):
                pass
            time.sleep(.25)
        stop()
        raise RuntimeError("Vibe 啟動失敗，詳見本機 service.log。 / Vibe startup failed.")


def stop():
    global _child, _url
    with _lock:
        if _child is not None:
            _child.stdin.close()
            try:
                _child.wait(timeout=12)
            except subprocess.TimeoutExpired:
                _child.terminate()
                _child.wait(timeout=5)
        _child, _url = None, ""


atexit.register(stop)
