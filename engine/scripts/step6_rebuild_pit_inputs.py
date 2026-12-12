"""Build an auditable candidate panel from supplied historical membership and prices."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head_commit(repo_root: Path) -> str:
    try:
        res = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return "unknown"
    return res.stdout.strip() if res.returncode == 0 else "unknown"


def _dates(series):
    parsed = pd.to_datetime(series, errors="raise", format="%Y-%m-%d")
    if parsed.isna().any() or parsed.dt.tz is not None or not parsed.eq(parsed.dt.normalize()).all():
        raise ValueError("Expected exchange session dates as YYYY-MM-DD")
    return parsed


def _codes(series):
    result = series.astype("string").str.strip()
    if result.isna().any() or not result.str.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*").all():
        raise ValueError("Missing or invalid symbol")
    return result


def dated_codes(frame: pd.DataFrame, renames_csv: Path | None) -> pd.DataFrame:
    frame = frame.copy()
    frame["date"] = _dates(frame["date"])
    frame["code"] = _codes(frame["code"])
    if renames_csv is not None:
        ren = pd.read_csv(renames_csv)
        ren["effective_date"] = _dates(ren["effective_date"])
        for col in ("old_code", "new_code"):
            ren[col] = _codes(ren[col])
        if ren.duplicated(["old_code", "effective_date"]).any():
            raise ValueError("Ambiguous symbol change")
        for row in ren.sort_values("effective_date").itertuples():
            mask = frame["code"].eq(row.old_code) & frame["date"].ge(row.effective_date)
            frame.loc[mask, "code"] = row.new_code
    return frame


def _hashes(paths):
    entries = {}
    for path in paths:
        if path.name in entries:
            raise ValueError(f"Duplicate filename in manifest: {path.name}")
        entries[path.name] = sha256_file(path)
    return entries


def build_daily_eligible_universe(
    membership_csvs: list[Path],
    price_panel: pd.DataFrame,
    *,
    renames_csv: Path | None = None,
    halts_csv: Path | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Build daily eligible universe from historical constituent intervals, renames, halts, and prices."""
    frames = []
    for p in membership_csvs:
        df = pd.read_csv(p)
        df["code"] = _codes(df["code"])
        df["start"] = _dates(df["start"])
        df["end"] = pd.to_datetime(df["end"], errors="raise", format="%Y-%m-%d")
        if df["end"].lt(df["start"]).any():
            raise ValueError("Historical membership ends before its start")
        frames.append(df[["code", "start", "end"]])
    intervals = pd.concat(frames, ignore_index=True)

    panel = dated_codes(price_panel, renames_csv)
    if panel.empty or panel.duplicated(["date", "code"]).any():
        raise ValueError("Require a non-empty price panel with unique session/symbol pairs")
    trading_dates = pd.DatetimeIndex(sorted(panel["date"].unique()))
    dates = [trading_dates[(trading_dates >= row.start) & (trading_dates <= row.end)]
             for row in intervals.fillna({"end": trading_dates[-1]}).itertuples()]
    if not dates or not any(len(d) for d in dates):
        raise ValueError("No historical membership overlaps the price panel")
    candidates = pd.DataFrame({"date": np.concatenate(dates),
                               "code": np.repeat(intervals.code.to_numpy(), [len(d) for d in dates])})
    keys = ["date", "code"]
    out = dated_codes(candidates, renames_csv).drop_duplicates(keys).sort_values(keys)
    panel["close"] = pd.to_numeric(panel.close, errors="raise")
    priced = panel.loc[np.isfinite(panel.close) & panel.close.gt(0), keys]
    pairs = pd.MultiIndex.from_frame(out[keys])
    out["has_price"] = pairs.isin(pd.MultiIndex.from_frame(priced))
    out["halted"] = False
    if halts_csv is not None:
        halts = dated_codes(pd.read_csv(halts_csv), renames_csv)
        out["halted"] = pairs.isin(pd.MultiIndex.from_frame(halts[keys]))
    out["eligible"] = out.has_price & ~out.halted
    out["date"] = out.date.dt.strftime("%Y-%m-%d")
    out = out[["date", "code", "eligible", "has_price", "halted"]].reset_index(drop=True)
    stats = {
        "date_start": trading_dates[0].strftime("%Y-%m-%d") if len(trading_dates) else None,
        "date_end": trading_dates[-1].strftime("%Y-%m-%d") if len(trading_dates) else None,
        "trading_days": len(trading_dates),
        "unique_symbols": int(out["code"].nunique()) if not out.empty else 0,
        "missing_price_member_days": int((~out.has_price).sum()),
        "halted_member_days": int(out.halted.sum()),
        "sessions_without_members": len(trading_dates) - out.date.nunique(),
    }
    return out, stats


def spot_check_member(universe_df: pd.DataFrame, code: str) -> dict:
    """Spot-check when a mid-period addition or removal enters/leaves the eligible candidate list."""
    sub = universe_df[universe_df["code"] == code].sort_values("date")
    if sub.empty:
        return {"code": code, "present": False}
    return {
        "code": code,
        "present": True,
        "first_date": sub["date"].iloc[0],
        "last_date": sub["date"].iloc[-1],
        "eligible_days": int(sub["eligible"].sum()),
    }


def filter_first_available_signals(
    signals_df: pd.DataFrame, *, disable_revised_finra: bool = True
) -> tuple[pd.DataFrame, list[str]]:
    """Reject malformed times. Drop releases unavailable at the session's decision cutoff."""
    df = signals_df.copy()
    if not {"date", "first_available_at"}.issubset(df):
        raise ValueError("Signals require date and first_available_at")

    def utc(col):
        if not df[col].astype("string").str.contains(r"(?:Z|[+-]\d\d:?\d\d)$", na=False).all():
            raise ValueError(f"{col} requires an explicit UTC offset")
        return pd.to_datetime(df[col], format="ISO8601", utc=True, errors="raise")

    session = _dates(df["date"])
    available = utc("first_available_at")
    close = (session + pd.Timedelta(hours=16)).dt.tz_localize("America/New_York").dt.tz_convert("UTC")
    cutoff = utc("decision_at") if "decision_at" in df else close
    decision_day = cutoff.dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    if (cutoff > close).any() or not decision_day.eq(session).all():
        raise ValueError("decision_at must fall on the exchange date at or before 16:00 New York")
    df["first_available_at"] = available
    df["decision_at"] = cutoff
    df = df.loc[available <= cutoff].copy()
    dropped = []
    if disable_revised_finra:
        for col in list(df.columns):
            if "finra" in col.lower() and not col.lower().endswith("_pit"):
                dropped.append(col)
                df = df.drop(columns=[col])
    return df, dropped


def write_manifest(
    out_dir: Path,
    *,
    repo_root: Path,
    input_files: list[Path],
    output_files: list[Path],
    stats: dict,
    settings_snapshot: dict,
    dropped_factors: list[str],
    spot_checks: list[dict],
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_head_commit(repo_root),
        "stats": stats,
        "settings": settings_snapshot,
        "disabled_revised_factors": dropped_factors,
        "spot_checks": spot_checks,
        "inputs": _hashes(input_files),
        "outputs": _hashes(output_files),
        "builder_sha256": sha256_file(Path(__file__)),
    }
    path = out_dir / "pit_input_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--membership", type=Path, nargs="+", required=True)
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--signals", type=Path)
    parser.add_argument("--renames", type=Path)
    parser.add_argument("--halts", type=Path)
    parser.add_argument("--spot-check", nargs="*", default=[])
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    sources = [*args.membership, args.prices, *[p for p in (args.signals, args.renames, args.halts) if p is not None]]
    original = _hashes(sources)
    price_df = pd.read_parquet(args.prices) if args.prices.suffix == ".parquet" else pd.read_csv(args.prices)
    universe_df, stats = build_daily_eligible_universe(
        args.membership, price_df, renames_csv=args.renames, halts_csv=args.halts
    )
    if args.out_dir.exists() and any(args.out_dir.iterdir()):
        raise ValueError("Use an empty output directory for each PIT snapshot")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    uni_path = args.out_dir / "daily_eligible_universe.csv"
    universe_df.to_csv(uni_path, index=False)
    panel_path = args.out_dir / "pit_prices.csv"
    dated_codes(price_df, args.renames).sort_values(["date", "code"]).to_csv(panel_path, index=False)
    outputs = [uni_path, panel_path]
    if args.halts is not None:
        # An order queued before removal can still be due on a halted non-member day.
        halts = dated_codes(pd.read_csv(args.halts), args.renames)[["date", "code"]].drop_duplicates()
        halt_path = args.out_dir / "pit_halts.csv"
        halts.sort_values(["date", "code"]).to_csv(halt_path, index=False)
        outputs.append(halt_path)
    dropped = []
    if args.signals:
        raw = pd.read_csv(args.signals)
        sig_df, dropped = filter_first_available_signals(raw, disable_revised_finra=True)
        stats["signals_after_cutoff"] = len(raw) - len(sig_df)
        if "code" in sig_df:
            sig_df = dated_codes(sig_df, args.renames)
        sig_path = args.out_dir / "pit_signals.csv"
        sig_df.to_csv(sig_path, index=False)
        outputs.append(sig_path)

    checks = [spot_check_member(universe_df, code) for code in args.spot_check]
    if original != _hashes(sources):
        raise ValueError("Source inputs changed during the build")
    mpath = write_manifest(
        args.out_dir,
        repo_root=Path(__file__).resolve().parents[2],
        input_files=sources,
        output_files=outputs,
        stats=stats,
        settings_snapshot={"disable_revised_finra": True, "membership_end_inclusive": True,
                           "membership": [p.name for p in args.membership], "prices": args.prices.name,
                           "renames": args.renames.name if args.renames else None,
                           "halts": args.halts.name if args.halts else None,
                           "signals": args.signals.name if args.signals else None,
                           "default_cutoff": "16:00 America/New_York"},
        dropped_factors=dropped,
        spot_checks=checks,
    )
    print(f"Rebuilt PIT inputs -> {mpath}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
