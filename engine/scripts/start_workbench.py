"""Launch the local Early Winter workbench without installing or changing packages."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PORT = 8510
MIN_STREAMLIT = (1, 66, 1)


class LaunchError(RuntimeError):
    """A local, user-actionable launcher problem."""


def interpreter_candidates(root, environ=None, home=None, current=None, which=None):
    """Prefer this checkout's virtual environment and then explicit/local options."""
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    current = sys.executable if current is None else current
    which = shutil.which if which is None else which
    paths = [root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"]
    configured = environ.get("EARLY_WINTER_PYTHON", "").strip()
    if configured:
        paths.append(Path(configured))
    paths.append(home / "Downloads" / "ndxbots" / ".venv" / "Scripts" / "python.exe")
    if current:
        paths.append(Path(current))
    paths.extend(Path(value) for name in ("python", "python3") if (value := which(name)))
    result, seen = [], set()
    for path in paths:
        key = str(path).casefold()
        if key not in seen and path.is_file():
            seen.add(key)
            result.append([str(path)])
    py = which("py")
    if py:
        result.append([py, "-3"])
    return result


def select_python(root, *, candidates=None, run=None):
    run = subprocess.run if run is None else run
    candidates = interpreter_candidates(root) if candidates is None else candidates
    probe = "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
    for command in candidates:
        try:
            result = run([*command, "-c", probe], capture_output=True, text=True,
                         timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return command
    raise LaunchError("找不到可用的 Python 3.10+。請依 WORKBENCH.md 建立 .venv，或設定 EARLY_WINTER_PYTHON。")


def install_command(python, root):
    arguments = [*python, "-m", "pip", "install", "-r", str(root / "requirements-ui.txt")]
    if os.name == "nt":
        # PowerShell's call operator supports executable paths containing spaces.
        return "& " + " ".join("'" + item.replace("'", "''") + "'" for item in arguments)
    return shlex.join(arguments)


def check_dependencies(python, root, *, run=None):
    run = subprocess.run if run is None else run
    probe = (
        "import json,streamlit,pandas,plotly,openai,feedparser,reportlab,opencc,requests,pypdf; "
        "print(json.dumps({name:module.__version__ for name,module in "
        "[('streamlit',streamlit),('pandas',pandas),('plotly',plotly)]}))"
    )
    try:
        result = run([*python, "-c", probe], capture_output=True, text=True,
                     timeout=30, check=False)
        versions = json.loads(result.stdout) if result.returncode == 0 else {}
        streamlit_version = tuple(int(part) for part in versions["streamlit"].split(".")[:3])
        if streamlit_version < MIN_STREAMLIT:
            raise ValueError("Streamlit is too old")
        if not all(versions.get(name) for name in ("pandas", "plotly")):
            raise ValueError("Missing dependencies")
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        raise LaunchError(
            "目前 Python 環境缺少工作台套件，或 Streamlit 版本低於 1.66.1。\n"
            "請在 PowerShell 執行以下指令，再重新啟動（啟動器不會自行安裝）：\n"
            + install_command(python, root)
        ) from None
    return versions


def ensure_port_available(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", port))
    except OSError:
        raise LaunchError(
            f"127.0.0.1:{port} 已被使用。請關閉先前的工作台視窗，或使用 --port {port + 1 if port < 65535 else 8510}。\n"
            "為避免開啟其他程式，啟動器不會重用不明的服務。"
        ) from None


def server_command(python, root, port):
    return [*python, "-m", "streamlit", "run", str(root / "workbench_app.py"),
            "--server.address=127.0.0.1", f"--server.port={port}",
            "--server.headless=true", "--browser.serverAddress=127.0.0.1",
            f"--browser.serverPort={port}", "--browser.gatherUsageStats=false"]


def run_server(python, root, port, *, open_browser=True):
    ensure_port_available(port)
    url = f"http://127.0.0.1:{port}"
    service_env = dict(os.environ, EARLY_WINTER_MANAGED_WEEKLY="1")
    process = subprocess.Popen(server_command(python, root, port), cwd=root, env=service_env)
    weekly = None
    print(f"Early Winter 工作台：{url}\n保留此視窗；按 Ctrl+C 停止。", flush=True)
    try:
        ready = False
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and process.poll() is None:
            try:
                with urlopen(url + "/_stcore/health", timeout=1) as response:
                    ready = response.status == 200
            except (OSError, URLError):
                pass
            if ready:
                break
            time.sleep(0.3)
        if process.poll() is not None:
            return process.returncode
        if not ready:
            raise LaunchError("工作台未能在 30 秒內啟動。請檢查上方錯誤，確認套件已完整安裝。")
        weekly = subprocess.Popen([*python, str(root / "scripts/run_weekly_research.py"), "--watch"],
                                  cwd=root, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if open_browser:
            webbrowser.open(url)
        return process.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        for child in (weekly, process):
            if child is None or child.poll() is not None:
                continue
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def main(argv=None):
    parser = argparse.ArgumentParser(description="在本機啟動 Early Winter 研究工作台")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="啟動後不自動開啟瀏覽器")
    parser.add_argument("--check", action="store_true", help="只檢查環境，不啟動伺服器")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("--port 必須介於 1024 與 65535。")
    try:
        python = select_python(ROOT)
        versions = check_dependencies(python, ROOT)
        if not (ROOT / "workbench_app.py").is_file():
            raise LaunchError("缺少 workbench_app.py，請確認下載了完整工作台版本。")
        if args.check:
            print(json.dumps({"python": python, "versions": versions,
                              "url": f"http://127.0.0.1:{args.port}",
                              "app": str(ROOT / "workbench_app.py")}, ensure_ascii=False, indent=2))
            return 0
        return run_server(python, ROOT, args.port, open_browser=not args.no_browser)
    except LaunchError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
