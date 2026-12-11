"""Execute a comparison batch inside Winter's isolated Qlib interpreter."""
import argparse
import json
from pathlib import Path

from qlib_portfolio_worker import run
from qlib_ranking import book_keys


def compare(request):
    scenarios = []
    for scenario in request["scenarios"]:
        try:
            result = run(dict(scenario, bars=request["bars"], initial_cash=request["initial_cash"]))
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"{scenario['name']}: {exc}") from exc
        strategies = {
            key: {"metrics": book["metrics"], "nav": [{"date": d["date"], "nav": d["nav"]} for d in book["nav"]]}
            for key, book in result["strategies"].items()
        }
        ranked, hold, _ = book_keys(scenario.get("strategy"))
        spread = strategies[ranked]["metrics"]["return_pct"] - strategies[hold]["metrics"]["return_pct"]
        scenarios.append(dict(scenario, start=result["start"], end=result["end"], sessions=result["sessions"],
                              decisions=len(result["rankings"]), strategies=strategies, spread_vs_hold_pp=spread))
    return {"scenarios": scenarios, "qlib_version": result["qlib_version"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    reply = compare(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(reply, ensure_ascii=False, allow_nan=False), encoding="utf-8")
