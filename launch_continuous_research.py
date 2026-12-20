"""Independent loopback control panel. Opening it alone never enables spending or starts research."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection
import os
import socket
import subprocess
import sys
import time
import webbrowser
import runtime

HOST,PORT,BASE="127.0.0.1",8877,"winter-research"
URL=f"http://{HOST}:{PORT}/{BASE}/"


def state():
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
        try:
            if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            sock.bind((HOST,PORT))
        except OSError:
            pass
        else:
            return "absent"
    conn=HTTPConnection(HOST,PORT,timeout=3)
    try:
        conn.request("GET","/"+BASE+"/_stcore/health")
        reply=conn.getresponse()
        return "ready" if reply.status==200 and reply.read(32).strip()==b"ok" else "occupied"
    except Exception:
        return "occupied"
    finally:
        conn.close()


def launch(folder):
    pid=folder/"panel.pid"
    status=state()
    if status=="ready" and pid.is_file() and pid.read_text(encoding="ascii").strip().isdigit():
        return
    if status!="absent":
        raise RuntimeError("Port 8877 is not available. Nothing was stopped.")
    cmd=[sys.executable,"-B","-m","streamlit","run","continuous_research_app.py",
         "--server.address="+HOST,"--server.port="+str(PORT),"--server.baseUrlPath="+BASE,
         "--server.headless=true","--server.fileWatcherType=none","--browser.gatherUsageStats=false",
         "--server.enableXsrfProtection=true","--server.enableCORS=true"]
    with (folder/"panel.log").open("ab") as log:
        process=subprocess.Popen(cmd,cwd=runtime.ENGINE,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                 creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    for _ in range(90):
        if process.poll() is not None:
            break
        if state()=="ready" and process.poll() is None:
            pid.write_text(str(process.pid),encoding="ascii")
            return
        time.sleep(.25)
    raise RuntimeError("Control panel unavailable. See data/strategy_rsi/continuous/panel.log.")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-open",action="store_true")
    op=parser.add_mutually_exclusive_group()
    op.add_argument("--check",action="store_true")
    op.add_argument("--start",action="store_true",help="Start or resume the separately configured department.")
    args=parser.parse_args()
    if args.check:
        answer=state()
        print(answer,URL)
        return int(answer!="ready")
    runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST")=="1")
    from winter_agents.continuous import store,controller
    folder=store.folder()
    folder.mkdir(parents=True,exist_ok=True)
    with runtime.try_file_lock(folder/"panel.lock") as acquired:
        if not acquired:
            raise RuntimeError("Control panel is already starting.")
        launch(folder)
    if args.start:
        controller.control("start")
    print(URL)
    if not args.no_open:
        webbrowser.open_new_tab(URL)
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError,OSError,ValueError) as exc:
        print("Winter:",exc,file=sys.stderr)
        raise SystemExit(1)
