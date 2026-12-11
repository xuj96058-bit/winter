"""Isolated Vibe fold selection on Winter's immutable day-trade returns.

Vibe owns window construction, selection, pre-test sealing and stitched NAV.
Only its snapshot loader and daily trial callback are adapted in this worker.
No strategy source is imported and no input can designate a file or run.
"""
import hashlib
import json
import math
import sys
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch


def study(payload):
    import pandas as pd
    from src.config.paths import get_runs_dir
    from src.research_lab import studies

    if version("vibe-trading-ai") != "0.1.20":
        raise RuntimeError("Unsupported Vibe Research Lab version")
    rows = payload["rows"]
    calendar = pd.DatetimeIndex([r["date"] for r in rows])
    root = get_runs_dir() / "winter-qqq"
    root.mkdir(parents=True, exist_ok=False)
    manifest = root / "input.json"
    manifest.write_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode())
    code = Path(__file__).read_bytes()
    (root / "signal_engine.py").write_bytes(code)

    def freeze(source, destination, *, use_evaluation_calendar):
        if not use_evaluation_calendar or source != root.resolve() or destination != root:
            raise ValueError("Invalid replay scope")
        return {"engine": "daily", "initial_cash": 100000}, manifest, calendar, hashlib.sha256(code).hexdigest()

    def replay(destination, name, settings, source, *, parameters):
        if destination != root or source != manifest:
            raise ValueError("Invalid replay snapshot")
        window = calendar.slice_indexer(settings["evaluation_start_date"], settings["end_date"])
        equity = []
        balance = 100000.0
        traded = 0
        for r in rows[window]:
            if math.fsum(r["scores"]) / 3 >= parameters["threshold"]:
                balance *= 1 + r["base"]
                traded += 1
            equity.append(balance)
        frame = pd.DataFrame({"equity": equity}, index=calendar[window])
        return dict(equity=frame, metrics={"total_return": balance / 100000 - 1, "traded": traded},
                    run_dir=name)

    request = studies.WalkForwardRequest(
        run_dir=root.name,
        candidates=[dict(name=f"mean{threshold:g}", parameters={"threshold": threshold})
                    for threshold in payload["thresholds"]],
        train_bars=payload.get("train_sessions",42), test_bars=payload["test_bars"], max_folds=payload["fold_count"],
        objective="total_return", training="expanding")
    # This short-lived child is never the Winter process or the native Vibe server.
    with patch.object(studies, "freeze_run", freeze), patch.object(studies, "trial", replay):
        report = studies.walk_forward(request, root, lambda _: None)
    report["sealed_plan"] = json.loads((root / "sealed_plan.json").read_bytes())
    report["position_policy"] = "frozen net day-trade returns; flat every close"
    report["adapter"] = "Winter daily net-return replay; no native pricing or generated-code execution"
    report["version"] = version("vibe-trading-ai")
    report["studies_sha256"] = hashlib.sha256(Path(studies.__file__).read_bytes()).hexdigest()
    return report


if __name__ == "__main__":
    print(json.dumps(study(json.load(sys.stdin)), allow_nan=False))
