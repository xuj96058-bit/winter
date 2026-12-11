"""Step 6.1: Rebuild survivorship-free point-in-time candidate universe & SHA-256 input manifest."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import pandas as pd


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head_commit(repo_root: Path) -> str:
    res = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else "unknown"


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
        df["start"] = pd.to_datetime(df["start"])
        df["end"] = pd.to_datetime(df["end"], errors="coerce")
        df["index_source"] = p.stem
        frames.append(df[["code", "start", "end", "index_source"]])
    intervals = pd.concat(frames, ignore_index=True)

    panel = price_panel.copy()
    panel["date"] = pd.to_datetime(panel["date"])
    if renames_csv and renames_csv.is_file():
        ren = pd.read_csv(renames_csv)
        ren["effective_date"] = pd.to_datetime(ren["effective_date"])
        for _, r in ren.iterrows():
            mask = (panel["code"] == r["old_code"]) & (panel["date"] >= r["effective_date"])
            panel.loc[mask, "code"] = r["new_code"]

    halted_pairs: set[tuple[pd.Timestamp, str]] = set()
    if halts_csv and halts_csv.is_file():
        h = pd.read_csv(halts_csv)
        h["date"] = pd.to_datetime(h["date"])
        halted_pairs = set(zip(h["date"], h["code"]))

    trading_dates = pd.DatetimeIndex(sorted(panel["date"].unique()))
    priced_pairs = set(zip(panel.loc[panel["close"] > 0, "date"], panel.loc[panel["close"] > 0, "code"]))

    rows = []
    missing_price_days = 0
    for dt in trading_dates:
        active = intervals[(intervals["start"] <= dt) & (intervals["end"].isna() | (intervals["end"] >= dt))]
        for code in sorted(active["code"].unique()):
            has_price = (dt, code) in priced_pairs
            is_halted = (dt, code) in halted_pairs
            if not has_price:
                missing_price_days += 1
            rows.append({
                "date": dt.strftime("%Y-%m-%d"),
                "code": code,
                "eligible": bool(has_price and not is_halted),
                "has_price": has_price,
                "halted": is_halted,
            })

    out = pd.DataFrame(rows)
    stats = {
        "date_start": trading_dates[0].strftime("%Y-%m-%d") if len(trading_dates) else None,
        "date_end": trading_dates[-1].strftime("%Y-%m-%d") if len(trading_dates) else None,
        "trading_days": len(trading_dates),
        "unique_symbols": int(out["code"].nunique()) if not out.empty else 0,
        "missing_price_member_days": missing_price_days,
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
    """Require first_available_at timestamps and disable revised-only FINRA factors from main results."""
    df = signals_df.copy()
    if "first_available_at" not in df.columns:
        raise ValueError("Signals input must contain first_available_at (point-in-time timestamp)")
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
        "inputs": {str(p.name): sha256_file(p) for p in input_files if p.is_file()},
        "outputs": {str(p.name): sha256_file(p) for p in output_files if p.is_file()},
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

    price_df = pd.read_csv(args.prices)
    universe_df, stats = build_daily_eligible_universe(
        args.membership, price_df, renames_csv=args.renames, halts_csv=args.halts
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    uni_path = args.out_dir / "daily_eligible_universe.csv"
    universe_df.to_csv(uni_path, index=False)
    outputs = [uni_path]
    dropped = []
    if args.signals:
        sig_df, dropped = filter_first_available_signals(pd.read_csv(args.signals), disable_revised_finra=True)
        sig_path = args.out_dir / "pit_signals.csv"
        sig_df.to_csv(sig_path, index=False)
        outputs.append(sig_path)

    checks = [spot_check_member(universe_df, code) for code in args.spot_check]
    mpath = write_manifest(
        args.out_dir,
        repo_root=Path(__file__).resolve().parents[2],
        input_files=[*args.membership, args.prices, *([args.signals] if args.signals else [])],
        output_files=outputs,
        stats=stats,
        settings_snapshot={"disable_revised_finra": True},
        dropped_factors=dropped,
        spot_checks=checks,
    )
    print(f"Rebuilt PIT inputs -> {mpath}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
