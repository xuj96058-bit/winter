"""Capture an optional current Yahoo analyst-estimate snapshot with actual time."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.investment_data import fetch_estimate_snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--archive", required=True, help="Local immutable snapshot archive directory")
    args = parser.parse_args()
    result = fetch_estimate_snapshot(args.symbol.upper(), cache_dir=args.archive)
    # Print availability and provenance, not the potentially lengthy vendor tables.
    print(json.dumps({key: value for key, value in result.items() if key != "tables"},
        ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"available", "empty", "provider_unavailable"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
