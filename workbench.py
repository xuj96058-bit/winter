"""Launch this installation's full Earlywinter workbench in a separate local process."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from urllib.request import ProxyHandler, build_opener


class Workbench:
    def __init__(self, root):
        self.engine = root / "engine"
        self.lock = threading.Lock()
        self.process = None
        self.url = None

    def open(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                return self.url
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            self.url = f"http://127.0.0.1:{port}/winter-workbench"
            env = os.environ.copy()
            python = sys.executable
            log = self.engine / ".local/winter-workbench.log"
            with log.open("ab") as output:
                self.process = subprocess.Popen(
                    [str(python), "-m", "streamlit", "run", str(self.engine / "winter_app.py"),
                     "--server.address=127.0.0.1", f"--server.port={port}", "--server.baseUrlPath=winter-workbench",
                     "--server.headless=true", "--browser.gatherUsageStats=false"],
                    stdout=output, stderr=output, stdin=subprocess.DEVNULL, cwd=self.engine, env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            opener = build_opener(ProxyHandler({}))
            deadline = time.monotonic() + 30
            while self.process.poll() is None and time.monotonic() < deadline:
                try:
                    with opener.open(self.url + "/_stcore/health", timeout=1) as response:
                        if response.read() == b"ok":
                            return self.url
                except OSError:
                    pass
                time.sleep(.2)
            self.stop()
            raise RuntimeError("完整工作台啟動失敗，詳見 engine/.local/winter-workbench.log。")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)
