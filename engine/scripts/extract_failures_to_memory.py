"""Extract auditable research observations; optionally import original notes.

No API calls, card approvals, strategy changes, or backtests are performed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_training.failure_events import build_events
from memory_training.memory_agent import connect, import_events


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run directory containing summary.json and strategy subdirectories")
    parser.add_argument("--case", default="primary", help="Strategy subdirectory (default: primary)")
    parser.add_argument("--worst-days", type=int, default=3, help="Maximum negative-return days to include, 0..100")
    parser.add_argument("--out", type=Path, help="New output directory; existing directories are rejected")
    parser.add_argument("--db", type=Path, help="Also import observations into this SQLite memory database")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    output = (args.out or root / "memory_training" / "private" /
              ("extracted-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))).resolve()
    if output.exists():
        parser.error(f"Output already exists: {output}; choose a new directory")
    # Fully validate every input before creating output or opening a database.
    events = build_events(args.run.resolve(), case=args.case, worst_days=args.worst_days)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "events.json", events)
    for event in events:
        (output / (event["event_id"] + ".txt")).write_text(event["note"] + "\n", encoding="utf-8")
    result = {"event_count": len(events), "output": str(output),
              "event_ids": [event["event_id"] for event in events],
              "scope": "historical research observations; no causal conclusions",
              "api_calls": 0, "cards_approved": 0, "import": None}
    if args.db is not None:
        db = connect(str(args.db.resolve()))
        try:
            result["import"] = import_events(db, events)
        finally:
            db.close()
    write_json(output / "manifest.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as error:
        raise SystemExit(f"Error: {error}") from None
