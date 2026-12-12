"""Stage three pinned, historical ETF factor studies and their twelve price inputs.

This helper accepts the original engine/memory_training/private directory and a
disposable copy of Winter. It never copies a user database or enumerates that
source directory. There are no accounts, authorizations or desk records in the
new database.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile


_REPORTS = {
    "VF-ab9af83fced00e6a4185a73d2b9ad2cef59507979d9c3b230abce86db2485af0": ("academic_high52w", 20),
    "VF-5541963d855ab5dddd7d1b5af747c7ec0772e7bf2a306739de49242fd05376bc": ("qlib158_roc20", 213),
    "VF-13e72b427bd1c0807d9a112701d84295b91d3809fe549637da63e89b0c101d69": ("alpha101_101", 213),
}
_SYMBOLS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY", "SPY")
_DATABASE = "vibe_research.sqlite3"


def _checked_file(path: Path) -> Path:
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Missing or redirected Vibe research input")
    return path


def _canonical(data) -> str:
    # Match winter_agents.a1._digest without loading application configuration.
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _research_rows(database: Path) -> tuple[list[tuple[str, str, str]], dict[str, str]]:
    rows = []
    prices = {}
    # immutable avoids creating WAL/SHM or journal files beside the original.
    # A study only present in a live WAL must fail the exact identity check.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2_000_000)
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='reports'").fetchone():
            raise ValueError("Vibe research table is missing")
        for identifier, (factor, sessions) in _REPORTS.items():
            selected = db.execute("SELECT summary, evidence FROM reports WHERE id=? LIMIT 2", (identifier,)).fetchall()
            if len(selected) != 1:
                raise ValueError("Missing or duplicate pinned Vibe study: " + factor)
            summary, report = (json.loads(raw) for raw in selected[0])
            payload = _canonical(report)
            if ("VF-" + sha256(payload.encode()).hexdigest() != identifier
                    or report.get("research_only") is not True or report.get("factor_id") != factor
                    or report.get("sessions") != sessions):
                raise ValueError("Vibe study checksum or scope mismatch: " + factor)
            reference = report["source_sha256"]
            if set(reference) != set(_SYMBOLS) or (prices and reference != prices):
                raise ValueError("The Vibe studies do not share an identical ETF/benchmark archive")
            prices = reference
            # Use metadata from the pinned payload. Preserve only the original
            # creation timestamp from the independently stored search index.
            index = {key: report[key] for key in ("start", "end", "factor_id", "scenario")}
            index["id"] = identifier
            if any(summary.get(key) != value for key, value in index.items()):
                raise ValueError("Vibe study index mismatch: " + factor)
            try:
                stamp = datetime.fromisoformat(summary["created_at"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("Invalid Vibe study index timestamp") from None
            if stamp.tzinfo is None:
                raise ValueError("Vibe study timestamp requires a timezone")
            index["created_at"] = stamp.isoformat()
            if "direction" in summary:
                if summary["direction"] != report["direction"]:
                    raise ValueError("Vibe study direction mismatch: " + factor)
                index["direction"] = report["direction"]
            rows.append((identifier, _canonical(index), payload))
    return rows, prices


def stage_vibe_research(private_dir: Path, copy_root: Path) -> int:
    """Write a fresh research-only database and verified ETF/SPY JSON to an empty test store."""
    source = private_dir.resolve(strict=True)
    root = copy_root.resolve(strict=True)
    target = root / "engine/memory_training/private"
    if (root == source or root.is_relative_to(source) or source.is_relative_to(root)
            or not root.is_relative_to(Path(tempfile.gettempdir()).resolve())
            or target.resolve(strict=True) != target or not target.is_dir() or any(target.iterdir())):
        raise ValueError("Use an empty, isolated test store in a temporary Winter copy")
    rows, expected = _research_rows(_checked_file(source / _DATABASE))
    files = {}
    for symbol in _SYMBOLS:
        path = _checked_file(source / "sector_price_cache" / (symbol + ".json"))
        if path.stat().st_size > 2_000_000:
            raise ValueError("Unexpected size of archived price file: " + symbol)
        data = path.read_bytes()
        if sha256(data).hexdigest() != expected[symbol]:
            raise ValueError("Vibe historical price checksum mismatch: " + symbol)
        files[path.name] = data

    # No outputs are written until every source and binding has been verified.
    cache = target / "sector_price_cache"
    cache.mkdir()
    for filename, data in files.items():
        with (cache / filename).open("xb") as stream:
            stream.write(data)
    fresh = target / _DATABASE
    fresh.touch(exist_ok=False)
    with closing(sqlite3.connect(fresh)) as db, db:
        db.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, summary TEXT, evidence TEXT)")
        db.executemany("INSERT INTO reports VALUES (?, ?, ?)", rows)
    return 1 + len(files)
