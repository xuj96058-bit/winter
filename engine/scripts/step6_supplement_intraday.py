"""Add missing K5 sessions from an independent archive without modifying either source."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil

import pandas as pd

COLUMNS = ["code", "bar_end", "open", "high", "low", "close", "volume", "turnover"]


def read_bars(path, symbol, stamp):
    frame = pd.read_parquet(path)
    if stamp not in frame or frame.empty or not frame.code.eq(symbol).all():
        raise ValueError(f"Unexpected schema or ticker for {path.name}")
    times = frame[stamp]
    if not isinstance(times.dtype, pd.DatetimeTZDtype) or times.isna().any() or times.duplicated().any():
        raise ValueError(f"Require unique timezone-aware bar END stamps for {path.name}")
    if stamp != "bar_end" and "bar_end" in frame and not times.eq(frame.bar_end).all():
        raise ValueError("Conflicting bar end timestamps")
    frame["bar_end"] = times.dt.tz_convert("America/New_York")
    if "time_key" in frame:
        key = pd.to_datetime(frame.time_key, errors="raise")
        if key.dt.tz is None:
            key = key.dt.tz_localize("America/New_York")
        if not key.eq(frame.bar_end).all():
            raise ValueError("Conflicting time_key")
    dates = frame.bar_end.dt.tz_localize(None).dt.normalize()
    if "date" in frame and not pd.to_datetime(frame.date).eq(dates).all():
        raise ValueError("Inconsistent session date")
    return frame[COLUMNS].assign(session=dates)


def supplement(source, extra, target, *, additional=None):
    """Use whole extra sessions only. The native simulator checks each required trading grid."""
    source, extra, target = (Path(p).resolve() for p in (source, extra, target))
    additional = Path(additional).resolve() if additional else None
    if any(target.is_relative_to(p) for p in (source, extra, additional) if p):
        raise ValueError("Destination must be outside the archives")
    target.mkdir(parents=True, exist_ok=False)
    (target / "kline").mkdir()
    calendar = source / "calendar.parquet"
    shutil.copyfile(calendar, target / "calendar.parquet")
    days = pd.DatetimeIndex(pd.read_parquet(calendar)["date"]).normalize()
    original = {p.stem: p for p in (source / "kline").glob("US_*.parquet")}
    other = {p.stem.removesuffix("_5m"): p for p in extra.glob("US_*_5m.parquet")}
    raw = {p.stem: p for p in additional.glob("US_*.parquet")} if additional else {}
    if not original or not other or (additional and not raw):
        raise ValueError("Need both archives")
    records = {}
    for name in sorted(original.keys() | other.keys() | raw.keys()):
        code = name.replace("_", ".", 1)
        pieces, hashes = [], {}
        added = 0
        for label, lookup, stamp in (("source", original, "bar_end"), ("extra", other, "ts"),
                                     ("additional", raw, "ts")):
            if name not in lookup:
                continue
            path = lookup[name]
            digest = sha256(path.read_bytes()).hexdigest()
            bars = read_bars(path, code, stamp)
            if sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError("Archive changed during read")
            hashes[label + "/" + path.name] = digest
            if lookup is not original:
                mask = bars.session.isin(days)
                for piece in pieces:
                    mask &= ~bars.session.isin(piece.session)
                bars = bars.loc[mask]
                added += int(bars.session.nunique())
            pieces.append(bars)
        data = pd.concat(pieces, ignore_index=True).sort_values("bar_end")
        if data.empty:
            continue
        output = target / "kline" / (name + ".parquet")
        data[COLUMNS].to_parquet(output, index=False)
        records[code] = dict(sources=hashes, sessions=int(data.session.nunique()),
                             added=added,
                             sha256=sha256(output.read_bytes()).hexdigest())
    manifest = dict(calendar_sha256=sha256((target / "calendar.parquet").read_bytes()).hexdigest(),
                    symbols=records)
    (target / "sources.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--additional", type=Path, help="Optional US_SYMBOL.parquet archive with ts end times")
    for arg in ("source", "extra", "target"):
        parser.add_argument("--" + arg, type=Path, required=True)
    result = supplement(**vars(parser.parse_args()))
    print("Supplemented archive:", len(result["symbols"]), "symbols")
