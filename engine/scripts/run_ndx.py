"""Run a retained NDx CLI from the unified checkout without installing it.

Examples: python scripts/run_ndx.py order --help
          python scripts/run_ndx.py paper --help
"""
from pathlib import Path
import os
import runpy
import sys

COMMANDS = {"order", "paper", "data.check", "data.ingest", "data.intraday",
            "factors.compute", "regime", "strategy.build", "backtest",
            "analysis.sentiment_qqq"}


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] not in COMMANDS:
        print("Choose an NDx command: " + ", ".join(sorted(COMMANDS)))
        return 0 if not arguments or arguments[0] in {"-h", "--help"} else 2
    root = Path(__file__).resolve().parents[1]
    module = "ndxbots." + arguments.pop(0)
    sys.path.insert(0, str(root / "vendor/ndxbots/src"))
    os.environ.setdefault("DATA_DIR", os.environ.get("EARLY_WINTER_NDX_DATA_DIR", str(root / ".local/ndxbots")))
    # This is a standalone CLI process, never the shared Streamlit server.
    sys.argv = [module, *arguments]
    runpy.run_module(module, run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
