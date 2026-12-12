"""Rebuild selections and replay frozen v0.4 policies on a separate, offline PIT snapshot."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ENGINE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ENGINE / "src"), str(ENGINE / "vendor/ndxbots/src"), str(ENGINE / "scripts")]

from early_winter.half_centered_policy import build_shadow_observations
from early_winter.policies import FixedPolicy, market_observations
from early_winter.runner import clean_json, load_configuration, sha256, write_json
from early_winter.training import BootstrapThenPolicy
from early_winter.training_runner import assert_common_bootstrap, checked_simulate, csv
from early_winter.training_v3 import load_risk_free
from early_winter.training_v4 import RouterV4, candidates_v4
from step6_compare_v04_bootstrap import compare_cost_scenarios
from step6_rebuild_pit_inputs import filter_first_available_signals, git_head_commit


def _snapshot(directory):
    manifest = json.loads((directory / "pit_input_manifest.json").read_text(encoding="utf-8"))
    files = manifest["outputs"]
    if not {"pit_prices.csv", "daily_eligible_universe.csv"}.issubset(files):
        raise ValueError("Rebuild PIT inputs with both a price panel and eligible universe")
    for file, digest in files.items():
        if file not in ("pit_prices.csv", "daily_eligible_universe.csv", "pit_signals.csv", "pit_halts.csv"):
            raise ValueError("Unexpected PIT file")
        if sha256(directory / file) != digest:
            raise ValueError(f"PIT snapshot changed: {file}")
    return manifest


def _validate_frozen(summary, protocol, selections, settings, sessions):
    if (protocol.get("version") != "0.4" or summary.get("version") != "0.4"
            or protocol.get("frozen_before_any_new_candidate_replay") is not True):
        raise ValueError("Require a frozen v0.4 protocol and summary")
    expected = json.loads(json.dumps(clean_json(asdict(settings))))
    original = protocol["settings"].copy()
    for name in ("data_root", "intraday_root"):
        expected.pop(name, None)
        original.pop(name, None)
    if original != expected:
        raise ValueError("Replay settings differ from the frozen protocol")
    folds = protocol["folds"]
    primary = selections["primary"]
    if not folds or len(primary) != len(folds) or primary != summary["selections"]["primary"]:
        raise ValueError("Frozen primary selections differ from summary")
    for fold, choice in zip(folds, primary):
        bounds = pd.to_datetime([fold[k] for k in ("train_start", "train_end", "validation_start", "validation_end")])
        first, cutoff, start, end = sessions.get_indexer(bounds)
        if (first != 0 or cutoff < 0 or start != cutoff + 1 or end < start
                or start != fold["train_sessions"] or end - start + 1 != fold["validation_sessions"]
                or any(choice.get(k) != v for k, v in fold.items())
                or choice.get("procedure") != "primary"):
            raise ValueError("Frozen fold dates, session counts or selected model differ")
    if (any(a["validation_end"] != b["train_end"] for a, b in zip(folds, folds[1:]))
            or folds[-1]["validation_end"] != summary["validation_end"]):
        raise ValueError("Validation folds must be contiguous and complete")


def _signal_keys(path, calendar):
    # Only an explicitly requested signal gate can narrow the original price strategy.
    signals = filter_first_available_signals(pd.read_csv(path))[0]
    if "code" not in signals:
        raise ValueError("An optional signal gate needs a date and symbol per release")
    signals["date"] = pd.to_datetime(signals.date)
    minutes = signals.date.map(calendar)
    if minutes.isna().any():
        raise ValueError("The intraday calendar must cover all supplied signal dates")
    close = (signals.date + pd.to_timedelta(minutes, unit="m")).dt.tz_localize("America/New_York")
    return signals.loc[signals.first_available_at.le(close), ["date", "code"]].drop_duplicates()


def _write_membership(universe, sessions, directory):
    # Compress each run of consecutive membership sessions to an inclusive interval.
    frame = universe.sort_values(["code", "date"]).copy()
    frame["index"] = sessions.get_indexer(frame.date)
    if frame.empty or frame["index"].lt(0).any():
        raise ValueError("Historical membership has missing or non-benchmark sessions")
    frame["segment"] = frame.groupby("code").index.diff().ne(1).cumsum()
    intervals = frame.groupby(["code", "segment"]).date.agg(start="min", end="max").reset_index()
    directory.mkdir()
    intervals[["code", "start", "end"]].to_csv(directory / "ndx_membership.csv", index=False)
    # Shadow both default vendor fallbacks, including any installed latest-vintage FINRA cache.
    (directory / "finra_margin_debt.csv").write_text("month,margin_debt\n", encoding="utf-8")


def _frames(directory, settings, sessions, calendar, require_signal):
    from ndxbots.factors.compute import compute_factor_table
    from ndxbots.factors.custom import hurst_batched
    from ndxbots.regime.compute import compute_regime
    from ndxbots.strategy.scores import build_score_table

    panel = pd.read_csv(directory / "pit_prices.csv", parse_dates=["date"])
    columns = ["date", "code", "open", "high", "low", "close"]
    if not set(columns).issubset(panel):
        raise ValueError("PIT replay requires daily OHLC for benchmark and constituents")
    panel = panel[columns + [c for c in ("volume", "turnover") if c in panel]].copy()
    for name in ("open", "high", "low", "close"):
        panel[name] = pd.to_numeric(panel[name], errors="raise").astype(float)
        panel.loc[~np.isfinite(panel[name]) | panel[name].le(0), name] = np.nan
    panel = panel.loc[panel.date.le(sessions[-1])].sort_values(["date", "code"])
    benchmark = settings.benchmark
    market = market_observations(panel, benchmark)
    if (not market.index[market.index >= sessions[0]].equals(sessions)
            or not panel.date.isin(market.index).all() or market.loc[sessions].isna().any().any()):
        raise ValueError("Incomplete benchmark calendar or insufficient market observation warmup")
    universe = pd.read_csv(directory / "daily_eligible_universe.csv", parse_dates=["date"])
    universe = universe.loc[universe.date.le(sessions[-1]) & universe.code.ne(benchmark)]
    if not sessions.isin(universe.date).all() or universe.duplicated(["date", "code"]).any():
        raise ValueError("Need unique constituent history covering every replay session")
    keys = ["date", "code"]
    eligible = universe.loc[universe.eligible, keys]
    if require_signal:
        eligible = eligible.merge(_signal_keys(directory / "pit_signals.csv", calendar),
                                  on=keys, validate="one_to_one")
    if not eligible.date.isin(sessions).any():
        raise ValueError("No eligible candidates in replay window")
    # Keep full trailing price history for indicators and valuations. Restrict the
    # cross section *before* ranking, pool selection and holding hysteresis.
    panel = panel.loc[panel.code.isin(universe.code) | panel.code.eq(benchmark)].copy()
    factors = compute_factor_table(panel, benchmark, hurst_calculator=hurst_batched)
    pool = pd.concat([eligible, panel.loc[panel.code.eq(benchmark), keys]], ignore_index=True)
    restricted = factors.merge(pool, on=keys, validate="one_to_one")
    scored = build_score_table(restricted, settings)
    data = settings.data_root
    if settings.use_gross_ladder:
        if "turnover" not in panel and "volume" not in panel:
            raise ValueError("Regime reconstruction requires volume or turnover")
        _write_membership(universe, market.index, data / "meta")
        regime_panel = panel.merge(universe[keys + ["halted"]], on=keys, how="left", validate="one_to_one")
        regime = compute_regime(regime_panel.loc[~regime_panel.halted.eq(True)], settings)
        if regime.membership_static_snapshot.any() or regime.leverage_yoy.notna().any():
            raise ValueError("Unexpected static membership or revised leverage data")
        (data / "regime").mkdir()
        regime.to_parquet(data / "regime/daily.parquet", index=False)
    for name, frame in (("panel/daily", panel), ("factors/daily", factors), ("strategy/scored", scored)):
        dest = data / f"{name}.parquet"
        dest.parent.mkdir()
        frame.to_parquet(dest, index=False)
    return [panel, factors, scored], market


def _fingerprint(paths):
    return {key: sha256(path) for key, path in sorted(paths.items())}


def replay(pit_dir, frozen_dir, intraday_dir, out_dir, *, config_root=ENGINE, risk_free=None,
           require_signal=False, n_boot=2000):
    """Use the original simulator and selectors without changing the archived replay."""
    config_path = config_root / "config/agent.json"
    config, settings = load_configuration(config_root, config_path)
    from ndxbots.backtest.intraday import IntradaySimulator
    from ndxbots.backtest.intraday_prices import IntradayPriceStore

    manifest = _snapshot(pit_dir)
    if require_signal and "pit_signals.csv" not in manifest["outputs"]:
        raise ValueError("Signal gate requested without a signal file listed in the manifest")
    paths = {"pit_manifest": pit_dir / "pit_input_manifest.json",
             "agent": config_path, "settings": config_root / "config/baseline_settings.json",
             "summary": frozen_dir / "summary.json", "protocol": frozen_dir / "protocol.json",
             "selections": frozen_dir / "selected_parameters.json",
             "calendar": intraday_dir / "calendar.parquet"}
    if risk_free is not None:
        paths["rates"] = risk_free
    paths.update({p.name: p for p in (ENGINE / "scripts").glob("step6*.py")})
    for root in (ENGINE / "src/early_winter", ENGINE / "vendor/ndxbots/src/ndxbots"):
        paths.update({p.relative_to(ENGINE).as_posix(): p for p in root.rglob("*.py")})
    paths.update({f"kline/{p.name}": p for p in (intraday_dir / "kline").glob("*.parquet")})
    sources = _fingerprint(paths)
    summary = json.loads(paths["summary"].read_text(encoding="utf-8-sig"))
    protocol = json.loads(paths["protocol"].read_text(encoding="utf-8-sig"))
    selections = json.loads(paths["selections"].read_text(encoding="utf-8-sig"))
    if (sources["protocol"] != summary["protocol_sha256"] or protocol["candidates"] != candidates_v4()
            or protocol["folds"] != summary["folds"]):
        raise ValueError("Frozen protocol, candidate definitions or folds differ")
    if config["cost_bps"] != 10:
        raise ValueError("This comparison assumes a native 10 bps execution path")
    store = IntradayPriceStore(intraday_dir / "kline")
    dates = pd.DatetimeIndex(sorted(store.calendar))
    sessions = dates[(dates >= pd.Timestamp(settings.bt_start)) & (dates <= pd.Timestamp(settings.bt_end))]
    if (not len(sessions) or sessions[0] != pd.Timestamp(settings.bt_start)
            or sessions[-1] != pd.Timestamp(settings.bt_end)):
        raise ValueError("Calendar does not include replay boundaries")
    _validate_frozen(summary, protocol, selections, settings, sessions)
    folds = summary["folds"]
    cutoff = pd.Timestamp(folds[0]["train_end"])
    validation = sessions[sessions > cutoff]
    if (cutoff not in sessions or not len(validation) or validation[0] != pd.Timestamp(summary["validation_start"])
            or validation[-1] != pd.Timestamp(summary["validation_end"])):
        raise ValueError("Invalid common bootstrap or validation boundaries")
    out_dir.mkdir(parents=True, exist_ok=False)
    data = out_dir / "data"
    data.mkdir()
    settings = replace(settings, data_root=data, intraday_root=intraday_dir / "kline")
    frames, market = _frames(pit_dir, settings, sessions, store.calendar, require_signal)
    halted = set()
    if "pit_halts.csv" in manifest["outputs"]:
        flags = pd.read_csv(pit_dir / "pit_halts.csv", parse_dates=["date"])
        halted = set(zip(flags.date, flags.code))
    elif manifest["settings"].get("halts"):
        raise ValueError("Rebuild the snapshot to include execution-day halts")

    def simulate(policy):
        simulator = IntradaySimulator(settings, *frames, minute_store=store)
        result = checked_simulate(simulator, settings, policy)
        # Never look ahead to remove a signal issued before a suspension. The
        # native simulator has no deferral model, so reject an impossible path.
        for fill in result["fills"].itertuples():
            if (fill.date, fill.code) in halted:
                raise ValueError(f"Execution on a halted session: {fill.code} {fill.date}")
        return result

    baseline = simulate(None)
    observations = build_shadow_observations(market, baseline["curve"])
    router = RouterV4(observations, folds, summary["selections"]["primary"], protocol["candidates"])
    results = {"baseline": baseline, "primary": simulate(router),
               "fixed_half": simulate(BootstrapThenPolicy(cutoff, FixedPolicy(.5)))}
    common = assert_common_bootstrap(results, cutoff)
    for name, result in results.items():
        target = out_dir / name
        target.mkdir()
        for table in ("curve", "decisions", "fills", "targets", "holdings", "completion"):
            csv(target / f"{table}.csv", result[table])
        csv(target / "validation_curve.csv", result["curve"].loc[result["curve"].date.isin(validation)])
        write_json(target / "audit.json", result["audit"])
    rates = None
    if risk_free is not None:
        rates, alignment = load_risk_free(risk_free, validation)
        csv(out_dir / "risk_free_aligned.csv", alignment)
    curves = [results[name]["curve"].loc[lambda x: x.date.isin(validation)] for name in ("primary", "fixed_half")]
    comparison = compare_cost_scenarios(*curves, rf_daily=rates, n_boot=n_boot)
    kline_names = {f"kline/{p.name}" for p in (intraday_dir / "kline").glob("*.parquet")}
    if (kline_names != {k for k in paths if k.startswith("kline/")}
            or _snapshot(pit_dir) != manifest or _fingerprint(paths) != sources):
        raise ValueError("Inputs changed during replay")
    report = {"historical_research_only": True, "new_unseen_evaluation": False,
              "selection": "frozen v0.4 primary, no retraining", "signal_gate": require_signal,
              "revised_finra_enabled": False, "common_bootstrap": common,
              "validation_start": summary["validation_start"], "validation_end": summary["validation_end"],
              "git_commit": git_head_commit(ENGINE.parent), "inputs_sha256": sources,
              "versions": {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__},
              "pit_files_sha256": manifest["outputs"], "comparison": comparison,
              "outputs_sha256": _fingerprint({p.relative_to(out_dir).as_posix(): p
                                              for p in out_dir.rglob("*") if p.is_file()})}
    write_json(out_dir / "pit_replay_report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("pit-dir", "frozen-dir", "intraday-dir", "out-dir"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--risk-free", type=Path, help="Optional local DGS3MO.csv")
    parser.add_argument("--require-signal", action="store_true", help="Restrict eligibility to same-session releases")
    parser.add_argument("--n-boot", type=int, default=2000)
    args = parser.parse_args(argv)
    replay(**vars(args))
    print(args.out_dir / "pit_replay_report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
