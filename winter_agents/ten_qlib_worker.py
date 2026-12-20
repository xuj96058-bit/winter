"""Isolated, offline Qlib cross-sectional checks. Only anonymous numeric arrays.

Called by qlib_worker_io.run_worker(..., isolated=True) in a fresh temporary
directory. Do not initialize a Qlib data provider, broker, model or recorder.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import sys


def _offline(event, args):
    """Block Python socket connections and DNS in this disposable process."""
    if event in {"socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
                 "socket.gethostbyaddr", "socket.gethostbyname", "socket.getnameinfo"}:
        raise PermissionError("offline Qlib diagnostics")


def _number(x):
    return (type(x) is float and math.isfinite(x)) or (type(x) is int and x.bit_length() < 1024)


def _finite(x):
    return float(x) if math.isfinite(x) else None


def _boundaries(n):
    """Exact tail sizes, with middle remainders assigned left to right."""
    edge = n // 5
    middle = n - 2 * edge
    return (edge, edge + (middle + 2) // 3, edge + (2 * middle + 2) // 3, n - edge)


def _quintiles(score, label, selected):
    """Qlib ranks each cross-section. We aggregate using the registered cutoffs."""
    import numpy as np
    from qlib.data.dataset.processor import CSRankNorm

    keep = score.index.get_level_values("datetime").isin(selected)
    subset = score.loc[keep].to_frame("score")
    normalized = CSRankNorm()(subset)["score"]
    moves = label.loc[keep]
    if not normalized.index.equals(moves.index) or not np.isfinite(normalized).all():
        raise ArithmeticError("Qlib returned an unaligned rank series")
    result = {}
    y = moves.to_numpy()
    for key, idx in normalized.groupby(level="datetime").indices.items():
        rank = normalized.to_numpy()[idx]
        order = np.argsort(-rank, kind="stable")
        cuts = _boundaries(len(order))
        if any(rank[order[k - 1]] <= rank[order[k]] for k in cuts):
            raise ArithmeticError("ambiguous Qlib quintile boundary")
        ordered = y[idx[order]]
        result[int(key)] = [_finite(ordered[a:b].mean()) for a, b in zip((0, *cuts), (*cuts, len(order)))]
    if set(result) != selected:
        raise ArithmeticError("incomplete Qlib quintile calendar")
    return result


def evaluate(payload):
    if (type(payload) is not dict or payload.keys() != {"schema", "groups"}
            or type(payload["schema"]) is not int or payload["schema"] != 2 or type(payload["groups"]) is not list
            or not 1 <= len(payload["groups"]) <= 4096):
        raise ValueError("invalid check envelope")
    times, securities, scores, labels, spreads = [], [], [], [], []
    quintile_days = set()
    for i, sample in enumerate(payload["groups"]):
        if type(sample) is not list or len(sample) != 4:
            raise ValueError("invalid check group")
        pred, gross, spread, five = sample
        if (type(pred) is not list or type(gross) is not list or type(spread) is not bool
                or type(five) is not bool or (five and not spread)
                or not 2 <= len(pred) == len(gross) <= 1024 or (spread and len(pred) < 5)
                or len(scores) + len(pred) > 180_000 or not all(map(_number, pred))
                or not all(_number(x) and x > -1 for x in gross)):
            raise ValueError("invalid anonymous check vectors")
        if spread:
            ordered = sorted(pred, reverse=True)
            cuts = _boundaries(len(ordered))
            if any(ordered[k-1] == ordered[k] for k in (cuts if five else (cuts[0], cuts[-1]))):
                raise ValueError("ambiguous group boundary")
            if five:
                quintile_days.add(i)
        times.extend([i] * len(pred))
        securities.extend(range(len(pred)))
        scores.extend(pred)
        labels.extend(gross)
        spreads.extend([spread] * len(pred))

    from importlib.metadata import version
    import numpy as np
    import pandas as pd
    from qlib.contrib.eva.alpha import calc_ic, calc_long_short_return

    # Each anonymous timestamp identifies one method and one signal day. A
    # security ordinal is local to that cross-section. No provider is consulted.
    index = pd.MultiIndex.from_arrays([times, securities], names=["datetime", "instrument"])
    score = pd.Series(scores, index=index, dtype=float)
    label = pd.Series(labels, index=index, dtype=float)
    ic, rank = calc_ic(score, label, date_col="datetime", dropna=False)
    if list(ic.index) != list(range(len(payload["groups"]))) or not rank.index.equals(ic.index):
        raise ArithmeticError("Qlib returned an unaligned calendar")
    spread, average = {}, {}
    if any(spreads):
        # Qlib reports half the long minus short spread, using raw returns.
        mask = np.asarray(spreads, dtype=bool)
        long_short, mean = calc_long_short_return(
            score.loc[mask], label.loc[mask], date_col="datetime", quantile=.2, dropna=False)
        spread = (2 * long_short).to_dict()
        average = mean.to_dict()
    groups = _quintiles(score, label, quintile_days) if quintile_days else {}
    result = [[_finite(ic.at[i]), _finite(rank.at[i]), _finite(spread.get(i, math.nan)),
               _finite(average.get(i, math.nan)), groups.get(i)] for i in range(len(payload["groups"]))]
    canonical = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return dict(schema=2, version=version("pyqlib"), observations=len(scores), result=result,
                request_sha256=sha256(canonical).hexdigest())


def main():
    sys.addaudithook(_offline)
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    job = Path.cwd().resolve()
    if (args.input.resolve() != job / "input.json" or args.output.resolve() != job / "result.json"
            or args.output.exists() or args.input.stat().st_size > 24_000_000):
        raise ValueError("invalid isolated check files")
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    result = evaluate(payload)
    args.output.write_text(json.dumps(result, allow_nan=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
