"""Read Winter's installed Alpha Zoo catalog and compute fixed formulas offline."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from . import strategy_library
from .vibe_bridge import PY as PYTHON
from .vibe_factor_worker import FIELDS, MAX_CELLS, MAX_ROWS, MAX_SIGNALS, MAX_SYMBOLS, missing_inputs, required_fields

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve().with_name("vibe_factor_worker.py")


def _request(body, timeout=180):
    if not PYTHON.is_file():
        raise RuntimeError("找不到 Winter 的 Vibe-Trading 獨立環境。 / Vibe environment is not installed.")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TMP", "TEMP"}}
    with TemporaryDirectory(prefix="winter-alpha-") as tmp:
        env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, OPENBLAS_NUM_THREADS="1")
        try:
            result = subprocess.run(
                [str(PYTHON), "-I", "-B", "-X", "utf8", str(SCRIPT)],
                cwd=tmp, env=env, input=json.dumps(body, allow_nan=False), encoding="utf-8",
                capture_output=True, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("因子計算逾時，請縮短期間。 / Factor calculation timed out.") from exc
        except OSError as exc:
            raise RuntimeError("無法啟動 Vibe 因子工具。 / Could not start Alpha Zoo.") from exc
    if result.returncode:
        # Only controlled errors should cross the isolated process boundary.
        raise RuntimeError("因子工具未完成。請核對資料、依賴及 0.1.20 安裝。 / "
                           "Alpha Zoo failed to validate or compute. Check data and pinned installation.")
    return json.loads(result.stdout)


@lru_cache(maxsize=1)
def _catalog():
    return _request({"op": "catalog"})


def catalog():
    """Resolve all formula definitions, including archived dependencies."""
    return deepcopy(_catalog()) + strategy_library.custom_catalog()


def active_catalog():
    """Factors available for new research across processes and sessions."""
    removed = strategy_library.removed("factor")
    return [item for item in catalog() if item["id"] not in removed]


def compute(factor_id, panel, signal_dates=None):
    """Return T × asset scores, preserving NaN during warmup or undefined operations.

    A nonempty sorted list of signal dates selects point-in-time mode: each
    formula sees only history through the requested date. Use it for backtests.
    Without signal_dates the published formula is evaluated once on all dates.
    """
    import numpy as np
    import pandas as pd
    from pandas.api.types import is_bool_dtype, is_numeric_dtype, is_complex_dtype

    custom = isinstance(factor_id, str) and factor_id.startswith("user_")
    definitions = strategy_library.custom_catalog() if custom else _catalog()
    meta = next((m for m in definitions if m["id"] == factor_id), None)
    if meta is None:
        raise ValueError(f"Unknown Alpha Zoo factor ID: {str(factor_id)[:72]}")
    if missing_inputs(meta):
        raise ValueError("Missing or unsupported factor inputs: " + ", ".join(missing_inputs(meta)))
    deps = required_fields(meta)
    if not isinstance(panel, dict) or not deps.issubset(panel) or not set(panel).issubset(FIELDS):
        raise ValueError(f"Expected price panel with fields: {', '.join(sorted(deps))}")
    first = panel[sorted(deps)[0]]
    if not isinstance(first, pd.DataFrame):
        raise ValueError("Expected date × asset DataFrame")
    if not (0 < len(first) <= MAX_ROWS and 0 < len(first.columns) <= MAX_SYMBOLS and first.size <= MAX_CELLS):
        raise ValueError("Unexpected panel size")
    cols = first.columns
    if not cols.is_unique or not all(isinstance(c, str) and 0 < len(c) <= 40 for c in cols):
        raise ValueError("Invalid asset symbols")
    if first.index.inferred_type not in ("datetime64", "string", "date", "datetime", "datetime64tz"):
        raise ValueError("Expected a daily date index")
    index = pd.DatetimeIndex(first.index)
    if (index.hasnans or not index.is_unique or not index.is_monotonic_increasing or index.tz is not None
            or not index.equals(index.normalize())):
        raise ValueError("Expected sorted unique timezone-naive daily session dates")
    arrays = {}
    for key in sorted(deps):
        f = panel[key]
        if (not isinstance(f, pd.DataFrame) or not f.index.equals(first.index) or not f.columns.equals(cols)
                or any(not is_numeric_dtype(d) or is_bool_dtype(d) or is_complex_dtype(d) for d in f.dtypes)):
            raise ValueError(f"Invalid aligned numeric data for {key}")
        values = f.to_numpy(dtype=float, na_value=np.nan)
        if not np.isfinite(values).all():
            raise ValueError(f"Missing or nonfinite values for {key}")
        if key in ("open", "high", "low", "close") and (values <= 0).any():
            raise ValueError(f"Non-positive price in {key}")
        if key == "volume" and (values < 0).any():
            raise ValueError("Negative volume")
        arrays[key] = values.tolist()
    points = None
    if signal_dates is not None:
        targets = pd.DatetimeIndex(signal_dates)
        if (not 0 < len(targets) <= MAX_SIGNALS or targets.hasnans or not targets.is_unique
                or not targets.is_monotonic_increasing or targets.tz is not None):
            raise ValueError("Expected ordered distinct signal dates")
        points = index.get_indexer(targets).tolist()
        if -1 in points:
            raise ValueError("Signal date is outside the panel")
    if custom:
        frame = pd.DataFrame(arrays["close"], index=index, columns=cols, dtype=float)
        scores = strategy_library.custom_scores(meta, frame)
        if points is not None:
            scores = scores.iloc[points]
    else:
        rows = _request({"op": "compute", "id": factor_id, "dates": index.strftime("%Y-%m-%d").tolist(),
                         "symbols": list(cols), "panel": arrays, "points": points})
        scores = pd.DataFrame(rows, dtype=float, columns=cols, index=index if points is None else index[points])
    if np.isinf(scores.to_numpy()).any():
        raise ValueError("Invalid worker result")
    return scores
