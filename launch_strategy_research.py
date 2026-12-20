"""Manual launcher for the local research UI only. Does not start Winter's supervisor."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection
import socket
import subprocess
import sys
import time
import webbrowser

from runtime import ENGINE, storage_root, try_file_lock

HOST = "127.0.0.1"
PORT = 8876
URL = f"http://{HOST}:{PORT}/?research=rsi&mode=C"


def state():
    """No redirects, proxy variables, external connections or API authentication."""
    # Windows may not reject a connection to an unused port until the retry
    # interval expires. A local bind can distinguish that from a hung server.
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
        try:
            if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            probe.bind((HOST,PORT))
        except OSError:
            pass
        else:
            return "absent"
    conn = HTTPConnection(HOST, PORT, timeout=3)
    try:
        conn.request("GET", "/_stcore/health")
        reply = conn.getresponse()
        return "ready" if reply.status == 200 and reply.read(32).strip() == b"ok" else "occupied"
    except ConnectionRefusedError:
        return "absent"
    except Exception:
        return "occupied"
    finally:
        conn.close()


def launch(folder):
    pid_path = folder / "studio.pid"
    status = state()
    if status == "ready" and pid_path.is_file() and pid_path.read_text(encoding="ascii").strip().isdigit():
        return
    if status != "absent":
        raise RuntimeError("Port 8876 is already in use. No other service was stopped.")
    cmd = [
        sys.executable, "-B", "-m", "streamlit", "run", "strategy_research_app.py",
        "--server.address="+HOST, "--server.port="+str(PORT),
        "--server.headless=true", "--server.fileWatcherType=none",
        "--browser.gatherUsageStats=false", "--server.enableXsrfProtection=true",
    ]
    with (folder / "studio.log").open("ab") as log:
        child = subprocess.Popen(cmd, cwd=ENGINE, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(60):
        if child.poll() is not None:
            break
        if state() == "ready" and child.poll() is None:
            pid_path.write_text(str(child.pid),encoding="ascii")
            return
        time.sleep(.25)
    raise RuntimeError("The local Winter studio did not start. See data/strategy_rsi/studio.log.")


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-open",action="store_true",help="Start the local studio without opening a browser.")
    parser.add_argument("--check",action="store_true",help="Check health without starting or opening anything.")
    opts=parser.parse_args(argv)
    if opts.check:
        result=state()
        print(result,URL)
        return int(result!="ready")
    folder=storage_root()/"data"/"strategy_rsi"
    folder.mkdir(parents=True,exist_ok=True)
    with try_file_lock(folder/"studio-start.lock") as locked:
        if not locked:
            raise RuntimeError("Winter studio is already starting.")
        launch(folder)
    print(URL)
    if not opts.no_open:
        webbrowser.open_new_tab(URL)
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError,OSError) as exc:
        print("Winter:",exc,file=sys.stderr)
        raise SystemExit(1)
