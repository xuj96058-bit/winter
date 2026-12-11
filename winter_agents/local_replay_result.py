"""Publish compact results from the two native historical account ledgers to A5."""
from pathlib import Path
from math import isclose, isfinite

from .coordinator import Coordinator


def publish(strategy, result, *, coordinator=None):
    if strategy == "news":
        row = result["summary"]
        start, end = result["scope"]["start"], result["scope"]["end"]
        initial, final = row["initial_cash"], row["final_nav"]
        gain, drawdown = row["return_pct"], abs(row["max_drawdown_pct"])
    elif strategy == "ndxbots":
        row = result
        start, end = row["start"], row["end"]
        initial, final = row["initial_cash"], row["ending_equity_usd"]
        gain, drawdown = row["net_return"] * 100, abs(row["max_drawdown"]) * 100
    else:
        raise ValueError("Unsupported historical strategy")
    if (not all(isfinite(x) for x in (initial, final, gain, drawdown)) or initial <= 0 or
            not isclose((final / initial - 1) * 100, gain, abs_tol=1e-6) or row["fills"] < 0):
        raise ValueError("Account totals do not reconcile")
    summary = dict(start=start, end=end, currency="USD", initial_cash=initial, ending_equity=final,
                   return_pct=gain, drawdown_pct=drawdown, fills=row["fills"], sessions=row["sessions"])
    coordinator = coordinator or Coordinator(Path(__file__).resolve().parents[1] / "data/commander",
                                             start_worker=False)
    coordinator.save_local_replay_result(result["trace_id"], strategy, summary)
    return summary
