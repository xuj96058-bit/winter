"""Run a retained News command from the unified Early winter checkout."""
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ("news_service", "scheduler", "rss_pipeline", "telegram_source", "pipeline", "query")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: python scripts/run_news.py <command> [arguments]")
        print("Commands: " + ", ".join(COMMANDS))
        return 0 if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help") else 2
    command = sys.argv.pop(1)
    sys.path.insert(0, str(ROOT.parent))
    import runtime
    runtime.configure()
    sys.path.insert(0, str(ROOT / "modules" / "news"))
    runpy.run_module("early_winter_news." + command, run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
