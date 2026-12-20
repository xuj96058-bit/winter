"""A3 worker entry point. No flag here can grant consent or initiate a stopped campaign."""
from __future__ import annotations

import os
import sys
from pathlib import Path
import runtime


def main():
    if sys.argv[1:] not in (["--worker"],["--resume"]):
        return 2
    if sys.argv[1]=="--resume" and Path(sys.prefix).resolve()!=(runtime.ENGINE/".venv").resolve():
        import subprocess
        return subprocess.call([str(runtime.ENGINE/".venv"/"Scripts"/"python.exe"),"-B",
                                str(runtime.ROOT/"run_continuous_research.py"),"--resume"],
                               cwd=runtime.ROOT,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST")=="1")
    from winter_agents.continuous import controller, store
    if not store.active():
        return 0
    if sys.argv[1]=="--resume":
        controller.watcher()
    else:
        controller.worker()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
