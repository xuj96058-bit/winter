"""CLI for the historical native NDXBots strategy and simulated execution desks."""
import argparse
import json
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New directory for the account and execution ledgers.")
    parser.add_argument("--start", default="2025-01-01")
    parser.add_argument("--end", default="2025-06-30")
    parser.add_argument("--capital", type=float, default=100000.0)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "engine/src"), str(root / "engine/vendor/ndxbots/src")]
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    from winter_agents.ndxbots_desk import run
    from winter_agents.local_replay_result import publish
    report = run(args.out, start=args.start, end=args.end, capital=args.capital)
    publish("ndxbots", report)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

