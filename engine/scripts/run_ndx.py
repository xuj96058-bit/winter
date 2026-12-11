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
    if module in {"ndxbots.order", "ndxbots.paper"}:
        if module == "ndxbots.order":
            from ndxbots.order import _parser
            parsed = _parser().parse_args(arguments)
            opens_order = parsed.command == "place" and parsed.submit
        else:
            from ndxbots.paper.cli import parser
            parsed = parser().parse_args(arguments)
            opens_order = getattr(parsed, "submit", False) or parsed.command == "resume"
        if opens_order:
            print("請在 Winter 助手輸入「查看待確認委託」，核對帳戶、數量及價格後逐筆確認。")
            return 2
    os.environ.setdefault("DATA_DIR", os.environ.get("EARLY_WINTER_NDX_DATA_DIR", str(root / ".local/ndxbots")))
    # This is a standalone CLI process, never the shared Streamlit server.
    sys.argv = [module, *arguments]
    runpy.run_module(module, run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
