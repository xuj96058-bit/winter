"""Use Winter's installed Qlib exchange/position for fixed historical books only."""
import argparse
import json
from importlib.metadata import version
from pathlib import Path

import qlib_portfolio_worker as q


def run(job):
    data, calendar = q._bars(job["bars"])
    days = [d for d in calendar if job["start"] <= d <= job["end"]]
    if not days or [days[0], days[-1]] != [job["start"], job["end"]]:
        raise ValueError("The replay calendar changed")
    ranks = job["decisions"]
    indices = {name: {r["trade_date"]: r for r in rows} for name, rows in ranks.items()}
    if set(indices) != {"high52w", "momentum20"}:
        raise ValueError("Unexpected strategy")
    expected = [t for _, _, t in q.qlib_ranking.decision_windows(calendar, q.qlib_ranking.DEFAULT)
                if days[0] <= t <= days[-1]]
    if not expected or expected[0] != days[0]:
        raise ValueError("First session has no eligible weekly decision")
    for name, rows in ranks.items():
        if ([r["trade_date"] for r in rows] != expected or
                any(r["signal_date"] != calendar[calendar.index(r["trade_date"]) - 1] for r in rows)):
            raise ValueError("Replay requires a signal at the previous close for every weekly open")
    cases = {}
    for key, bps in (("base", 5), ("double", 10)):
        rate = bps / 10000
        exchange = q._build_exchange(data, days, rate, rate)
        books = {}
        for name in ("high52w", "momentum20", "equal_hold"):
            schedule = indices["momentum20" if name == "equal_hold" else name]
            books[name] = q._run_book("equal_hold" if name == "equal_hold" else "ranked",
                                      exchange, data, days, schedule, 100000.0, rate, rate)
        cases[key] = dict(commission_bps=bps, slippage_bps=bps, books=books)
    return dict(qlib_version=version("pyqlib"), scenarios=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    answer = run(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(answer, allow_nan=False, separators=(",", ":")), encoding="utf-8")
