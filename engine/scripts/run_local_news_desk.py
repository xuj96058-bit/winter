"""Replay the installed 2025 H1 public news/price archive through the local trading desks."""
import argparse
import json
from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=root / "data/news_h1_2025")
    parser.add_argument("--fresh", action="store_true", help="Start a new replay with the installed model")
    args = parser.parse_args()
    sys.path.insert(0, str(root))
    import runtime
    runtime.configure()
    from winter_agents.news_halfyear_replay import run
    from winter_agents.local_replay_result import publish
    result = run(args.data_dir, resume=not args.fresh)
    print(json.dumps(publish("news", result), ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
