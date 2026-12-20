"""Isolated Vibe 0.1.20 reader. No pickle, model code, file names or custom expressions on stdin."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import warnings

DIGEST = "2906c7ff84281a738e7eeaec115f6c5b6914c9ed5e38d3df28586b2429fe7817"
WINDOW = 260
FIELDS = frozenset(("open high low close volume vwap sector legal_close "
                    "fund:accruals fund:asset_growth fund:cash fund:cfo fund:capex fund:earnings_growth "
                    "fund:gross_profitability fund:leverage fund:net_income fund:operating_income "
                    "fund:revenue fund:revenue_growth fund:roa fund:roe fund:shares_diluted "
                    "fund:total_assets fund:total_equity").split())


def _block(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind",
                 "subprocess.Popen", "os.system", "os.startfile"}:
        raise RuntimeError("offline factor calculation")


def _source():
    path = Path(__file__).resolve().parents[1] / "vibe_factor_worker.py"
    spec = importlib.util.spec_from_file_location("winter_pinned_vibe", path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    hashes = worker._verify()
    registry = worker._registry(extended=True)
    meta = {k: worker._metadata(registry, k, hashes) for k in registry.list()}
    data = json.dumps(meta, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(data.encode()).hexdigest() != DIGEST:
        raise ValueError("factor registry changed")
    allowed = {k: r for k, r in meta.items() if "equity_us" in r["universe"]
               and "1d" in [f.lower() for f in r["frequency"]]}
    if len(allowed) != 281:
        raise ValueError("unexpected US registry")
    return worker, registry, allowed


def evaluate(bundle, *, progress=None):
    import numpy as np
    import pandas as pd
    if set(bundle) != FIELDS | {"days", "points"}:
        raise ValueError("undeclared columns")
    days, points = bundle["days"], bundle["points"]
    if (days.dtype.kind != "i" or points.dtype.kind != "i" or days.ndim != 1 or points.ndim != 1
            or not 0 < len(days) <= 1800 or not 0 < len(points) <= 180 or not (np.diff(days) > 0).all()
            or not (np.diff(points) > 0).all() or points[0] < 0 or points[-1] >= len(days)):
        raise ValueError("invalid trading days")
    x = bundle["close"]
    if x.ndim != 2 or x.shape[0] != len(days) or not 1 <= x.shape[1] <= 154:
        raise ValueError("invalid panel dimensions")
    idx = pd.DatetimeIndex(days.astype("datetime64[D]"))
    names = pd.Index(["N%03d" % i for i in range(x.shape[1])])
    frames = {}
    for k in sorted(FIELDS):
        values = bundle[k]
        if values.shape != x.shape or values.dtype.kind != "f" or np.isinf(values).any():
            raise ValueError("invalid numeric panel")
        if k == "sector":
            seen = values[np.isfinite(values)]
            if not np.isin(seen, np.arange(10)).all():
                raise ValueError("invalid sector codes")
            labels = np.array(list("ABCDEFGHIJ") + [None], dtype=object)
            values = labels[np.where(np.isfinite(values), values, 10).astype(int)]
        frames[k] = pd.DataFrame(values, index=idx, columns=names)
    worker, registry, allowed = _source()
    keys = sorted(allowed)
    needed = {k: sorted(worker.required_fields(allowed[k])) for k in keys}
    result = np.full((len(keys), len(points), len(names)), np.nan, dtype="<f8")
    attempts = np.zeros(len(keys), dtype="int32")
    failures = np.zeros_like(attempts)
    errors = [""] * len(keys)
    for j, i in enumerate(points):
        # No function can read a future bar. Even if an implementation used a backward fill
        # internally, we emit only the last row of a prefix that ends at this close.
        history = {k: f.iloc[max(0, i+1-WINDOW):i+1] for k, f in frames.items()}
        valid = {k: bool(f.iloc[-1].notna().any()) for k, f in history.items()}
        for n, key in enumerate(keys):
            record = allowed[key]
            req = needed[key]
            if record["min_warmup_bars"] > len(history["close"]):
                continue
            bindings = {k: "legal_close" if record["zoo"] == "fundamental" and k == "close" else k for k in req}
            if not all(valid[k] for k in bindings.values()):
                continue
            attempts[n] += 1
            try:
                data = {k: history[v].copy() for k, v in bindings.items()}
                frame = registry.compute(key, data)
                v = frame.iloc[-1].to_numpy(dtype=float)
                result[n, j] = np.where(np.isfinite(v), v, np.nan)
            except Exception as exc:
                failures[n] += 1
                cause = exc.__cause__ or exc
                errors[n] = type(cause).__name__
        if progress:
            progress(j+1)
    return dict(keys=np.asarray(keys), result=result, attempts=attempts, failures=failures,
                errors=np.asarray(errors), points=points, days=days[points])


def main():
    sys.addaudithook(_block)
    import numpy as np
    # Isolation also excludes inherited paths and secrets. Input is generated locally by the parent.
    if len(sys.argv) != 1 or not sys.flags.isolated or os.fstat(sys.stdin.fileno()).st_size > 90_000_000:
        raise ValueError("invalid offline worker invocation")
    with np.load(sys.stdin.buffer, allow_pickle=False) as f:
        if len(f.files) != len(FIELDS)+2 or sum(x.file_size for x in f.zip.infolist()) > 90_000_000:
            raise ValueError("oversized request")
        bundle = {k: f[k] for k in f.files}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        warnings.simplefilter("ignore", FutureWarning)
        rows = evaluate(bundle, progress=lambda x: print(x, file=sys.stderr, flush=True))
    np.savez(sys.stdout.buffer, **rows)


if __name__ == "__main__":
    main()
