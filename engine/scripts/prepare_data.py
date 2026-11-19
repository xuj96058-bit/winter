"""Freeze existing local research inputs without network access or source changes.

Run with a Python environment containing pandas and pyarrow. This script does not
import ndxbots, load .env files, recompute features, fill gaps, or download data.
An existing completed snapshot is verified rather than silently overwritten.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

import numpy as np
import pandas as pd


LOCAL_INPUTS = Path(__file__).resolve().parents[1] / ".local" / "ndxbots"
DEFAULT_PANEL = LOCAL_INPUTS / "panel" / "daily.parquet"
DEFAULT_AUDIT = LOCAL_INPUTS / "strategy"
DEFAULT_INTRADAY = LOCAL_INPUTS / "intraday"
DEFAULT_START = "2024-08-13"
DEFAULT_END = "2026-09-18"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checked_table(path: Path, required: tuple[str, ...], keys: tuple[str, ...]) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    missing = set(required).difference(frame.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    parsed = pd.to_datetime(frame["date"], errors="raise")
    if parsed.isna().any() or parsed.dt.tz is not None:
        raise ValueError(f"{path}: dates must be non-null timezone-naive session dates")
    if not parsed.eq(parsed.dt.normalize()).all():
        raise ValueError(f"{path}: date includes a time of day")
    frame["date"] = parsed
    if frame[list(keys)].isna().any().any():
        raise ValueError(f"{path}: null key values")
    if frame.duplicated(list(keys)).any():
        raise ValueError(f"{path}: duplicate keys {keys}")
    return frame


def table_info(frame: pd.DataFrame) -> dict:
    return {
        "rows": len(frame),
        "columns": list(frame.columns),
        "date_start": str(frame.date.min().date()) if len(frame) else None,
        "date_end": str(frame.date.max().date()) if len(frame) else None,
        "sessions": int(frame.date.nunique()),
        "symbols": sorted(frame.code.unique().tolist()) if "code" in frame else [],
    }


def verify_snapshot(data_root: Path) -> dict:
    manifest_path = data_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = set()
    for entry in manifest["files"]:
        relative = Path(entry["snapshot_path"])
        target = (data_root / relative).resolve()
        if not target.is_relative_to(data_root.resolve()):
            raise ValueError(f"Manifest path leaves data directory: {relative}")
        expected.add(relative.as_posix())
        if not target.is_file() or sha256(target) != entry["snapshot_sha256"]:
            raise ValueError(f"Snapshot missing or changed: {relative}")
    actual = {p.relative_to(data_root).as_posix() for p in data_root.rglob("*") if p.is_file()}
    extra = actual - expected - {"manifest.json"}
    if extra:
        raise ValueError(f"Unmanifested snapshot files: {sorted(extra)}")
    return manifest


def prepare(args: argparse.Namespace) -> dict:
    output_root = args.output_root.resolve()
    data_root = output_root / "data"
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    if start != start.normalize() or end != end.normalize() or start > end:
        raise ValueError("Use an ordered inclusive YYYY-MM-DD interval")
    if args.verify_only:
        return verify_snapshot(data_root)
    if data_root.exists():
        if not (data_root / "manifest.json").is_file():
            raise ValueError(f"Refusing to overwrite incomplete/unmanaged directory: {data_root}")
        manifest = verify_snapshot(data_root)
        if manifest["scope"]["backtest_start"] != args.start or manifest["scope"]["backtest_end"] != args.end:
            raise ValueError("Existing snapshot uses another interval; choose an empty output root")
        return manifest

    source_panel = args.panel.resolve()
    audit_root = args.audit_root.resolve()
    intraday_root = args.intraday_root.resolve()
    audit_summary_path = audit_root / "summary.json"
    audit_summary = json.loads(audit_summary_path.read_text(encoding="utf-8"))
    panel_hash = sha256(source_panel)
    if panel_hash != audit_summary["source_sha256"]:
        raise ValueError("Daily panel differs from the panel used to recompute the audited features")

    tables = []
    specs = [
        (source_panel, "panel/daily.parquet", ("date", "code", "open", "high", "low", "close", "volume"), ("date", "code")),
        (audit_root / "factors_recomputed.parquet", "factors/daily.parquet", ("date", "code", "ret_21", "vol_63", "my_ma200_gap", "my_hurst_126"), ("date", "code")),
        (audit_root / "scores_recomputed.parquet", "strategy/scored.parquet", ("date", "code", "in_hold", "side"), ("date", "code")),
        (audit_root / "regime_recomputed.parquet", "regime/daily.parquet", ("date", "regime_data_valid", "regime_data_degraded"), ("date",)),
    ]
    for source, target, required, keys in specs:
        tables.append((source, target, checked_table(source, required, keys)))
    panel, factors, scored, regime = (item[2] for item in tables)
    sessions = pd.DatetimeIndex(panel.loc[panel.code.eq("US.QQQ"), "date"].unique()).sort_values()
    selected_sessions = sessions[(sessions >= start) & (sessions <= end)]
    if not len(selected_sessions) or selected_sessions[0] != start or selected_sessions[-1] != end:
        raise ValueError("Both interval boundaries must be benchmark sessions in the daily panel")
    if args.start == DEFAULT_START and args.end == DEFAULT_END and len(selected_sessions) != 527:
        raise ValueError("Default stage-one interval must contain exactly 527 benchmark sessions")
    if any(not selected_sessions.isin(frame.date.unique()).all() for frame in (factors, scored, regime)):
        raise ValueError("A feature table is missing one or more benchmark sessions")

    calendar_path = intraday_root / "calendar.parquet"
    calendar = checked_table(calendar_path, ("date", "close_minute"), ("date",))
    calendar = calendar.loc[calendar.date.between(start, end)].copy()
    if set(calendar.date) != set(selected_sessions):
        raise ValueError("Filtered intraday calendar must exactly match benchmark sessions")
    close_by_date = calendar.set_index("date").close_minute
    minute_sources = sorted((intraday_root / "kline").glob("*.parquet"))
    if not minute_sources:
        raise ValueError("No native intraday parquet files found")

    # Work in a separate directory so an interrupted build cannot look complete.
    output_root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="data.staging-", dir=output_root))
    files, excluded, available_pairs, seen_codes = [], [], [], set()
    source_bytes, minute_rows, zero_volume_rows = 0, 0, 0

    def save(source: Path, relative: str, frame: pd.DataFrame | None = None, *, byte_copy: bool = False, filter_text: str = "none") -> None:
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        before_hash = sha256(source)
        if byte_copy:
            shutil.copyfile(source, destination)
        else:
            assert frame is not None
            frame.to_parquet(destination, index=False)
        if sha256(source) != before_hash:
            raise ValueError(f"Source changed while snapshot was being prepared: {source}")
        entry = {
            "source_path": str(source), "source_sha256": before_hash,
            "source_bytes": source.stat().st_size,
            "snapshot_path": relative, "snapshot_sha256": sha256(destination),
            "snapshot_bytes": destination.stat().st_size, "filter": filter_text,
        }
        if frame is not None:
            entry.update(table_info(frame))
        files.append(entry)

    try:
        for source, target, frame in tables:
            save(source, target, frame, byte_copy=True, filter_text="none; original full warmup history retained byte-for-byte")
        save(calendar_path, "intraday/calendar.parquet", calendar, filter_text=f"{args.start} <= date <= {args.end}")
        for source in minute_sources:
            source_bytes += source.stat().st_size
            frame = checked_table(source, ("date", "code", "bar_end", "open", "high", "low", "close", "volume"), ("code", "bar_end"))
            filtered = frame.loc[frame.date.between(start, end)].copy()
            if filtered.empty:
                excluded.append({"source_path": str(source), "source_sha256": sha256(source), "source_bytes": source.stat().st_size, "reason": "no rows in inclusive snapshot interval"})
                continue
            codes = set(filtered.code.unique())
            if len(codes) != 1 or codes.intersection(seen_codes):
                raise ValueError(f"Expected one distinct symbol per native file: {source}")
            seen_codes.update(codes)
            ends = pd.to_datetime(filtered.bar_end, errors="raise")
            if ends.isna().any() or str(ends.dt.tz) != "America/New_York":
                raise ValueError(f"Expected timezone-aware New York bar ends: {source}")
            if not ends.dt.tz_localize(None).dt.normalize().eq(filtered.date).all():
                raise ValueError(f"Session dates disagree with bar timestamps: {source}")
            prices = filtered[["open", "high", "low", "close"]]
            if not np.isfinite(prices.to_numpy()).all() or (prices <= 0).any().any():
                raise ValueError(f"Invalid minute prices: {source}")
            if not np.isfinite(filtered.volume).all() or filtered.volume.lt(0).any():
                raise ValueError(f"Invalid minute volumes: {source}")
            if (filtered.high < prices[["open", "close", "low"]].max(axis=1)).any() or (filtered.low > prices[["open", "close", "high"]].min(axis=1)).any():
                raise ValueError(f"Inconsistent minute OHLC prices: {source}")
            for day, group in filtered.groupby("date", sort=True):
                if day not in close_by_date.index:
                    raise ValueError(f"Unknown minute session {day}: {source}")
                minutes = group.bar_end.dt.hour * 60 + group.bar_end.dt.minute
                expected = list(range(575, int(close_by_date.loc[day]) + 1, 5))
                if minutes.tolist() != expected:
                    raise ValueError(f"Incomplete/out-of-order native 5-minute grid {day}: {source}")
                available_pairs.append((day, group.code.iloc[0]))
            minute_rows += len(filtered)
            zero_volume_rows += int(filtered.volume.eq(0).sum())
            save(source, "intraday/kline/" + source.name, filtered, filter_text=f"{args.start} <= date <= {args.end}; all available native symbols")

        # Conservative source-audit plan: selected day plus following two sessions.
        # This is a coverage check, not a claim that every possible future path is covered.
        selected = scored.loc[scored.in_hold, ["date", "code"]].drop_duplicates()
        required_parts = [selected]
        for offset in (1, 2):
            forward = dict(zip(sessions[:-offset], sessions[offset:]))
            shifted = selected.copy()
            shifted["date"] = shifted.date.map(forward)
            required_parts.append(shifted)
        required = pd.concat(required_parts, ignore_index=True).dropna().drop_duplicates()
        required = required.loc[required.date.between(start, end)]
        available = set(available_pairs)
        missing = [(str(day.date()), code) for day, code in required.itertuples(index=False, name=None) if (day, code) not in available]
        if missing:
            raise ValueError(f"Missing selected-day-plus-two-session minute coverage: {missing[:10]} ({len(missing)} total)")
        for filename in ("summary.json", "readiness_summary.json"):
            save(audit_root / filename, "provenance/" + filename, byte_copy=True)

        manifest = {
            "format_version": 1,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "network_used": False, "sources_modified": False, "missing_data_filled": False,
            "scope": {
                "backtest_start": args.start, "backtest_end": args.end,
                "boundary_inclusion": "both", "benchmark": "US.QQQ", "benchmark_sessions": len(selected_sessions),
                "daily_warmup_start": str(sessions[0].date()),
                "daily_last_session": str(sessions[-1].date()), "daily_symbols": int(panel.code.nunique()),
                "native_bar_minutes": 5, "native_time_zone": "America/New_York",
                "minute_source_files": len(minute_sources), "minute_snapshot_files": len(seen_codes),
                "minute_rows": minute_rows, "minute_code_days": len(available), "minute_zero_volume_rows_preserved": zero_volume_rows,
                "required_code_days_selected_plus_two_sessions": len(required),
                "missing_required_code_days": len(missing), "minute_source_bytes": source_bytes,
                "minute_symbols": sorted(seen_codes),
            },
            "validation": {
                "daily_panel_matches_feature_audit_sha256": True,
                "duplicate_table_keys": 0, "duplicate_minute_keys": 0,
                "minute_grids_complete_for_present_code_days": True,
                "calendar_exactly_matches_benchmark_interval": True,
                "invalid_dates_or_timestamps": 0,
            },
            "limitations": [
                "Engineering replay only: the features and scores are frozen outputs of a prior research audit. The year 2025 and some 2026 data were already used for earlier parameter selection, so this interval is not an independent holdout.",
                "Membership provenance and historical coverage remain incomplete. FINRA uses a month-end-plus-21-day estimated publication lag and latest-vintage values; true release timestamps and revision vintages are not verified.",
                "The minute cache is sparse: all available symbols and sessions inside the interval are retained, but coverage is not a complete market panel.",
                "Selected-day-plus-two-session coverage does not guarantee all possible extended holding or alternative strategy execution paths; the execution engine must reject unavailable required bars.",
                "No minute data beyond the final date is included; positions remaining at the horizon require explicit mark-to-market/end-of-run handling.",
                "Native bars are five-minute bars. Zero-volume bars are preserved and must not be treated as executable liquidity.",
                "Full daily, factor, scored, and regime history is retained byte-for-byte; snapshot preparation does not repair or regenerate source features.",
            ],
            "files": files, "excluded_minute_sources": excluded,
            "snapshot_bytes_excluding_manifest": sum(item["snapshot_bytes"] for item in files),
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        verify_snapshot(stage)
        stage.rename(data_root)
        return manifest
    except Exception:
        # The staging path was created by this invocation under the selected root.
        if stage.resolve().parent == output_root and stage.name.startswith("data.staging-"):
            shutil.rmtree(stage)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path(__file__).resolve().parents[1], help="Project directory; creates data/ below it")
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--audit-root", type=Path, default=DEFAULT_AUDIT)
    parser.add_argument("--intraday-root", type=Path, default=DEFAULT_INTRADAY)
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--verify-only", action="store_true", help="Verify snapshot hashes without reading original sources")
    args = parser.parse_args()
    manifest = prepare(args)
    print(json.dumps({"data_root": str(args.output_root.resolve() / "data"), "scope": manifest["scope"], "snapshot_bytes_excluding_manifest": manifest["snapshot_bytes_excluding_manifest"], "verified_files": len(manifest["files"])}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError) as exc:
        print(f"Snapshot preparation failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
