"""Exercise the installed gateway, Streamlit and Yahoo MCP without user data or market requests."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

from step0_isolated_baseline_tests import ROOT, _make_ignore, suite_environment


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def check_gateway():
    require(os.environ.get("WINTER_ISOLATED_TEST") == "1" and ROOT == Path(os.environ["WINTER_TEST_ROOT"]),
            "A disposable installation is required")
    from step0_test_worker import _offline
    sys.addaudithook(_offline)
    sys.path.insert(0, str(ROOT))
    import server
    httpd = server.DesktopServer(0)
    port = httpd.server_port
    args = argparse.Namespace(state_dir=ROOT / "data/commander", workers=1)
    outcome = []

    def serve():
        outcome.append(server._serve(httpd, args, f"http://127.0.0.1:{port}", False))

    def get(number, path):
        client = HTTPConnection("127.0.0.1", number, timeout=50)
        try:
            client.request("GET", path)
            response = client.getresponse()
            return response.status, response.getheader("Location"), response.read()
        finally:
            client.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        status, _, body = get(port, "/api/health")
        health = json.loads(body)
        require(status == 200 and health.get("service") == "winter-commander"
                and health.get("status") == "ready" and Path(health["installation"]) == ROOT,
                "Wrong gateway installation")
        require(get(port, "/news")[0] == 200, "News page unavailable")
        status, location, _ = get(port, "/")
        app = urlsplit(location or "")
        require(status == 303 and app.hostname == "127.0.0.1" and app.port
                and app.path == "/winter-workbench/", "Unexpected desktop redirect")
        require(get(app.port, app.path + "_stcore/health")[2] == b"ok", "Streamlit did not become ready")
    finally:
        if thread.is_alive():
            httpd.shutdown()
        thread.join(timeout=20)
    require(outcome == [0], "Gateway did not shut down cleanly")
    print("Local gateway, news, Streamlit and shutdown passed.")


def main():
    python = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
    core, yahoo = [ROOT / "engine" / directory / python for directory in (".venv", ".venv-yahoo-mcp")]
    with tempfile.TemporaryDirectory(prefix="winter-check-") as tmp:
        copy = Path(tmp).resolve() / "winter"
        require(not copy.is_relative_to(ROOT), "Choose a temporary directory outside the project")
        shutil.copytree(ROOT, copy, ignore=_make_ignore(ROOT))
        env = suite_environment(copy)
        for exe in (core, yahoo):
            subprocess.run([str(exe), "-I", "-B", "-m", "pip", "check"], env=env, cwd=copy, check=True, timeout=90)
        response = subprocess.run([str(yahoo), "-I", "-B", str(copy / "engine/scripts/yahoo_mcp_bridge.py")],
                                  env=env, cwd=copy, input=b'{"tool":"server_status","arguments":{}}',
                                  stdout=subprocess.PIPE, timeout=90, check=True)
        status = json.loads(response.stdout)
        require(status.get("mcp_handshake_verified") is True and status.get("data", {}).get("tools"),
                "Yahoo MCP read-only tool discovery failed")
        print("Yahoo MCP stdio handshake passed:", status["server_version"], flush=True)
        subprocess.run([str(core), "-B", str(copy / "scripts/step8_check_install.py"), "--check-gateway"],
                       env=env, cwd=copy, check=True, timeout=120)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-gateway"]:
        check_gateway()
    else:
        main()
