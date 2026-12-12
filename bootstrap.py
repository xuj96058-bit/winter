"""Prepare the local Winter environments and start the desktop workbench."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
APP_ENV = ENGINE / ".venv"
YAHOO_ENV = ENGINE / ".venv-yahoo-mcp"
PYTHON = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")


@contextmanager
def setup_lock():
    """Serialize setup if someone opens the launcher twice during installation."""
    state = ENGINE / ".local"
    state.mkdir(exist_ok=True)
    with (state / "winter-setup.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("Another Winter setup is running. Let its window finish first.") from error
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def requirements_stamp(files):
    digest = sha256()
    for path in files:
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def install(folder, stamp, command, *, receipt=None):
    marker = folder / ".winter-setup-version"
    if ((folder / PYTHON).is_file() and marker.is_file()
            and marker.read_text(encoding="ascii") == stamp and (receipt is None or receipt.is_file())):
        return
    print(f"Preparing {folder.name}. The initial download can take several minutes.", flush=True)
    if not (folder / PYTHON).is_file():
        venv.EnvBuilder(with_pip=True).create(folder)
    subprocess.run([str(folder / PYTHON), "-m", "ensurepip"], check=True, cwd=ROOT)
    subprocess.run(command, cwd=ROOT, check=True)
    marker.write_text(stamp, encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766, help="local Winter gateway port")
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1,
                        help="number of concurrent Commander workers (default: 1)")
    parser.add_argument("--no-browser", action="store_true", help="start the service without opening a browser")
    parser.add_argument("--background", action="store_true", help="start in non-interactive background mode")
    parser.add_argument("--setup-only", action="store_true", help="prepare dependencies and exit")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if sys.version_info < (3, 12) or struct.calcsize("P") != 8:
        raise RuntimeError("Install 64-bit Python 3.12 or later, then run Winter again.")
    manifest = ROOT / "requirements-winter.txt"
    locked = (os.name == "nt" and platform.machine().lower() in {"amd64", "x86_64"}
              and sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14))
    lock = ROOT / "requirements-winter-win-py314.lock"
    with setup_lock():
        app_stamp = requirements_stamp([manifest, ENGINE / "requirements-ui-tested.txt",
                                       ENGINE / "requirements-ui.txt", ENGINE / "requirements.txt",
                                       *([lock] if locked else [])])
        install(APP_ENV, app_stamp, [str(APP_ENV / PYTHON), "-m", "pip", "install",
                                    "--disable-pip-version-check", "-r", str(manifest),
                                    *(["-c", str(lock)] if locked else [])])
        yahoo_setup = ENGINE / "scripts/setup_yahoo_mcp.py"
        yahoo_lock = ENGINE / "requirements-yahoo-mcp-win-py314.lock"
        yahoo_stamp = requirements_stamp([ENGINE / "requirements-yahoo-mcp.txt", yahoo_setup,
                                          *([yahoo_lock] if locked else [])])
        install(YAHOO_ENV, yahoo_stamp, [str(APP_ENV / PYTHON), str(yahoo_setup)],
                receipt=YAHOO_ENV / "earlywinter_mcp_install.json")
    if args.setup_only:
        print("Winter dependencies are ready.")
        return 0
    print(f"Opening Winter at http://127.0.0.1:{args.port}/  (Ctrl+C to stop)", flush=True)
    command = [str(APP_ENV / PYTHON), "-B", str(ROOT / "server.py"), "--port", str(args.port),
               "--workers", str(args.workers)]
    if args.background:
        command.append("--background")
    elif args.no_browser:
        command.append("--no-browser")
    else:
        command.append("--open")
    return subprocess.run(command, cwd=ROOT).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Winter startup failed: {error}", file=sys.stderr)
        raise SystemExit(1)
