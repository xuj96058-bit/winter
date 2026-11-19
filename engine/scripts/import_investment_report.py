"""Archive an explicitly supplied report without executing its contents."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.investment_data import import_research_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="Explicit UTF-8 TXT/MD or text PDF")
    parser.add_argument("--archive", required=True, help="Destination local archive directory")
    parser.add_argument("--published-at", required=True, help="Report publication ISO timestamp with timezone")
    parser.add_argument("--source-url", default="")
    parser.add_argument("--title")
    parser.add_argument("--sector", action="append", default=[])
    parser.add_argument("--entity", action="append", default=[])
    args = parser.parse_args()
    receipt = import_research_report(args.file, args.archive, published_at=args.published_at,
        source_url=args.source_url, title=args.title, sectors=args.sector, entities=args.entity)
    print(json.dumps({key: receipt[key] for key in
        ("status", "archive_path", "document_sha256", "pages", "empty_pages", "imported_at", "notice")},
        ensure_ascii=False, indent=2))
    print("Archived source excerpts:", len(receipt["sources"]))


if __name__ == "__main__":
    main()
