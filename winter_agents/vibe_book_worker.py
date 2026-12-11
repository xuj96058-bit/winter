"""Run a Vibe selection and two controls with Winter's existing Qlib fills."""
import argparse
import json
import math
from pathlib import Path

import qlib_portfolio_worker as q


def run(payload):
    # Rebuild the calendar and control independently of caller-supplied scores.
    baseline = q.run(payload)
    rule = q.qlib_ranking.normalize_strategy(payload["strategy"])
    direction = payload["direction"]
    if direction not in ("strongest", "weakest"):
        raise ValueError("Invalid factor rank direction")
    scores = payload["scores"]
    decisions = baseline["rankings"]
    if set(scores) != {d["signal_date"] for d in decisions}:
        raise ValueError("Signal dates do not match the baseline")
    rankings = []
    for d in decisions:
        values = scores[d["signal_date"]]
        if (set(values) != set(q.SECTORS) or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in values.values())):
            raise ValueError("Factor scores must cover all sectors")
        sign = -1 if direction == "strongest" else 1
        ordered = sorted(values, key=lambda s: (sign * values[s], s))
        rankings.append(dict(signal_date=d["signal_date"], trade_date=d["trade_date"],
                             ranking=[dict(symbol=s, score=values[s]) for s in ordered],
                             selected=ordered[:rule["top_k"]]))
    bars, calendar = q._bars(payload["bars"])
    days = [d for d in calendar if baseline["start"] <= d <= baseline["end"]]
    protocol = baseline["protocol"]
    commission = protocol["commission_bps"] / 10000
    slip = protocol["slippage_bps"] / 10000
    exchange = q._build_exchange(bars, days, slip, commission)
    factor = q._run_book("ranked", exchange, bars, days, {r["trade_date"]: r for r in rankings},
                         protocol["capital"], commission, slip)
    original, hold, _ = q.qlib_ranking.book_keys(rule)
    return dict(start=baseline["start"], end=baseline["end"], sessions=len(days),
                protocol=protocol, qlib_version=baseline["qlib_version"],
                original=dict(baseline["strategies"][original], rankings=decisions),
                factor=dict(factor, rankings=rankings),
                equal_hold=baseline["strategies"][hold])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(report, allow_nan=False), encoding="utf-8")
