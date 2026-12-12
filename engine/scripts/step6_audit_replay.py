"""Audit the saved replay and independently rebuild pre-validation rankings without later sessions."""
from dataclasses import replace
import argparse
import json
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd

import step6_replay_pit as replay
from ndxbots.backtest.intraday_prices import IntradayPriceStore


def compare_prefix(full, early, cutoff):
    """Align by decision date and instrument. Include ranks, scores, pool flags and holding rules."""
    def index(frame):
        return frame[frame.date <= cutoff].set_index(["date", "code"], verify_integrity=True).sort_index()
    expected, actual = index(full), index(early)
    if expected.empty or not expected.index.equals(actual.index):
        raise ValueError("Changed ranked universe before cutoff")
    pd.testing.assert_frame_equal(expected, actual, check_dtype=False, rtol=1e-9, atol=1e-10)
    return len(expected)


def check_fills(fills, curve):
    dates = pd.DatetimeIndex(curve.date)
    previous = dates.get_indexer(fills.signal_date)
    actual = dates.get_indexer(fills.date)
    if (previous < 0).any() or not np.array_equal(actual, previous + 1):
        raise ValueError("A fill is not from the next replay session")
    if not np.allclose(fills.cost, fills.signed_notional.abs() * 0.001, rtol=1e-8, atol=1e-7):
        raise ValueError("Trade cost differs from the frozen 10 bps")
    totals = fills.groupby("date").cost.sum().reindex(dates, fill_value=0)
    if not np.allclose(totals, curve.cost, rtol=1e-8, atol=1e-7):
        raise ValueError("Daily and fill costs disagree")
    return len(fills)


def audit(pit_dir, replay_dir, intraday_dir):
    report = json.loads((replay_dir / "pit_replay_report.json").read_text(encoding="utf-8"))
    snapshot = replay._snapshot(pit_dir)
    if snapshot["outputs"] != report["pit_files_sha256"]:
        raise ValueError("PIT inputs do not match the replay")
    for name, digest in report["outputs_sha256"].items():
        file = (replay_dir / name).resolve(strict=True)
        if not file.is_relative_to(replay_dir.resolve()) or replay.sha256(file) != digest:
            raise ValueError("Changed replay output")
    config = replay.ENGINE / "config/agent.json"
    for name, path in (("calendar", intraday_dir / "calendar.parquet"), ("agent", config),
                       ("settings", config.with_name("baseline_settings.json"))):
        if replay.sha256(path) != report["inputs_sha256"][name]:
            raise ValueError("Changed calendar or replay settings")
    _, settings = replay.load_configuration(replay.ENGINE, config)
    store = IntradayPriceStore(intraday_dir / "kline")
    sessions = pd.DatetimeIndex(sorted(store.calendar))
    sessions = sessions[(sessions >= pd.Timestamp(settings.bt_start)) & (sessions <= pd.Timestamp(settings.bt_end))]
    validation = sessions[sessions >= pd.Timestamp(report["validation_start"])]
    train = sessions[sessions < validation[0]]
    if not len(train) or report["comparison"]["aligned_sessions"] != len(validation):
        raise ValueError("Unexpected validation period")
    universe = pd.read_csv(pit_dir / "daily_eligible_universe.csv", parse_dates=["date"])
    scores = pd.read_parquet(replay_dir / "data/strategy/scored.parquet")
    eligible = pd.MultiIndex.from_frame(universe.loc[universe.eligible, ["date", "code"]])
    if not pd.MultiIndex.from_frame(scores[["date", "code"]]).isin(eligible).all():
        raise ValueError("Historical ranking contains an ineligible symbol")
    if "risk_free_aligned.csv" in report["outputs_sha256"]:
        rates = pd.read_csv(replay_dir / "risk_free_aligned.csv", parse_dates=["date", "available_date"])
        if not validation.equals(pd.DatetimeIndex(rates.date).as_unit(validation.unit)) or not (rates.available_date < rates.date).all():
            raise ValueError("Risk-free source is missing or not lagged")
    counts = {}
    for strategy in ("primary", "fixed_half", "baseline"):
        curve = pd.read_csv(replay_dir / strategy / "curve.csv", parse_dates=["date"])
        fills = pd.read_csv(replay_dir / strategy / "fills.csv", parse_dates=["date", "signal_date"])
        if not sessions.equals(pd.DatetimeIndex(curve.date).as_unit(sessions.unit)):
            raise ValueError("Replay and calendar disagree")
        counts[strategy] = check_fills(fills, curve)
    with tempfile.TemporaryDirectory() as tmp:
        cfg = replace(settings, data_root=Path(tmp))
        replay._frames(pit_dir, cfg, train, store.calendar, report["signal_gate"])
        # Read both from Parquet so missing string values have the same representation.
        early = pd.read_parquet(cfg.data_root / "strategy/scored.parquet")
        checked = compare_prefix(scores, early, train[-1])
    def coverage(index):
        sub = universe[universe.date.isin(index)]
        return dict(member_sessions=len(sub), missing_price=int((~sub.has_price).sum()),
                    halted=int(sub.halted.sum()), eligible=int(sub.eligible.sum()))
    return dict(cutoff=str(train[-1].date()), training_sessions=len(train), validation_sessions=len(validation),
                prefix_rows_checked=checked, ranked_rows=len(scores), next_session_fills=counts,
                validation_coverage=coverage(validation), replay_coverage=coverage(sessions),
                halt_file_provided="pit_halts.csv" in snapshot["outputs"], new_unseen_evaluation=False,
                replay_sha256=replay.sha256(replay_dir / "pit_replay_report.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pit-dir", "replay-dir", "intraday-dir", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = vars(parser.parse_args())
    destination = options.pop("out")
    result = audit(**options)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result))
