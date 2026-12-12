"""Install the pinned read-only Yahoo MCP into an isolated project environment."""
from __future__ import annotations

import json
from pathlib import Path
import platform
import struct
import subprocess
import sys
import venv
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / ".venv-yahoo-mcp"
VERSION = "0.13.1"
COMMIT = "8119ddad359efe1c7e8312f8e682c885bcb129cc"


def main():
    if FOLDER.is_symlink() or getattr(FOLDER, "is_junction", lambda: False)():
        raise ValueError("Yahoo MCP environment must not be a symlink or junction")
    if not FOLDER.exists():
        venv.EnvBuilder(with_pip=True).create(FOLDER)
    python = FOLDER / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    locked = (sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"}
              and struct.calcsize("P") == 8 and sys.implementation.name == "cpython"
              and sys.version_info[:2] == (3, 14))
    constraints = ["-c", str(ROOT / "requirements-yahoo-mcp-win-py314.lock")] if locked else []
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
        "-r", str(ROOT/"requirements-yahoo-mcp.txt"), *constraints], check=True, cwd=ROOT)
    result = subprocess.run([str(python), "-c",
        "import importlib.metadata,json; print(json.dumps({n:importlib.metadata.version(n) for n in ['benethos-yahoo-finance-mcp','mcp','yfinance','pandas']}))"],
        capture_output=True, text=True, check=True, cwd=ROOT)
    versions=json.loads(result.stdout)
    if versions["benethos-yahoo-finance-mcp"] != VERSION:
        raise ValueError("Yahoo MCP version mismatch")
    receipt={"server_version":VERSION,"audited_source_commit":COMMIT,
        "upstream_repository":"https://github.com/benethos-hub/yahoo-finance-mcp",
        "transport":"stdio","package_versions":versions,
        "installed_at":datetime.now(timezone.utc).isoformat(),"isolated_environment":True}
    (FOLDER/"earlywinter_mcp_install.json").write_text(json.dumps(receipt,indent=2),encoding="utf-8")
    print(json.dumps(receipt),flush=True)


if __name__ == "__main__":
    main()
