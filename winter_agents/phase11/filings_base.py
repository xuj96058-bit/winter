"""Shared clocks and validation for point-in-time SEC filing evidence."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from ..alpha_lab.hub_io import iso, symbol_ok


ACCESSION = r"[0-9]{10}-[0-9]{2}-[0-9]{6}"
CIK = r"[0-9]{10}"
SHA = r"[0-9a-f]{64}"
FORM_WINDOW = 365
YEAR_WINDOW = 550
LOOKBACK = YEAR_WINDOW + 380 + 15


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def file_sha(path, tick=lambda: None):
    h = sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(8 * 1024 * 1024):
            h.update(block)
            tick()
    return h.hexdigest()


def scope(names, start, end):
    if (not names or len(set(names)) != len(names) or not all(map(symbol_ok, names))
            or iso(start) > iso(end)):
        raise ValueError("申報範圍須有不重複的歷史代號及有效期間。")
    return digest([start, end, sorted(names)])


def ticker(value):
    """Allow the exchange's dot/dash notation for explicit share classes only."""
    if not isinstance(value, str) or not value.isascii():
        return ""
    item = value.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}(?:[.-][A-Z0-9]{1,3})?", item):
        return ""
    return item.replace("-", ".")


def as_day(values):
    parsed = pd.to_datetime(values, format="mixed", errors="coerce")
    return parsed.where(parsed == parsed.dt.normalize())


def keys(series, pattern):
    s = series.astype("string")
    valid = s.str.fullmatch(pattern, na=False)
    return valid & s.ne("0000000000") if pattern == CIK else valid


def calendar(names, days):
    if len(days) == 0:
        raise ValueError("申報日曆不得為空。")
    key = scope(names, days[0], days[-1])
    idx = pd.DatetimeIndex([iso(d) for d in days])
    if not idx.is_monotonic_increasing or not idx.is_unique:
        raise ValueError("申報日曆必須逐日遞增並且不重複。")
    return key, idx


def count_features(frame):
    return {k: int(np.isfinite(frame[k]).sum()) for k in frame if k.startswith("f_")}


def sic_division(sic):
    """US SIC divisions, excluding unclassifiable and non-industry codes."""
    item = str(sic).strip()
    if not re.fullmatch(r"[0-9]{3,4}", item):
        return None
    major = int(item) // 100
    for letter, start, end in (("A", 1, 9), ("B", 10, 14), ("C", 15, 17), ("D", 20, 39),
                               ("E", 40, 49), ("F", 50, 51), ("G", 52, 59), ("H", 60, 67),
                               ("I", 70, 89), ("J", 91, 97)):
        if start <= major <= end:
            return letter
    return None
