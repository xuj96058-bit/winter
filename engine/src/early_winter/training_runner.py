"""Offline finite policy search with expanding, continuous-account validation."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import platform
import sys
from unittest.mock import patch

import pandas as pd

from .policies import FixedPolicy, RuleConfig, RulePolicy
from .runner import load_configuration, load_inputs, result_checks, sha256, verify_inputs, write_json
from .training import (BootstrapThenPolicy, FrozenWalkForwardPolicy, build_candidates,
                       build_folds, rank_candidates, score_curve, validate_protocol)
from .training_report import write_report

LABELS = {"walk_forward": "Agent 0.2 學習門檻", "baseline": "原策略",
          "fixed_half": "固定減半", "manual_rules": "第一階段人工規則"}
LIMITATIONS = [
    "這是按時間切分的歷史研究驗證；2025 及部分 2026 資料曾參與先前研究，不能稱為完全未見測試。",
    "FINRA 使用估計發布落後及最新版本；歷史成分來源與覆蓋仍未完整核實。時間切分不能消除這些資料偏差。",
    "本輪只搜尋預定 24 組門檻；結果受這段市場及原選股策略影響，不代表未來獲利或已找到最佳規則。",
    "使用 QFQ／碎股研究單位、10 bps 成本與資金限制；未模擬實盤借券、利息、稅費及交易所排隊。",
    "第一個驗證日承接共同基準的持倉及待成交指令；新模型在該日收盤才首次決策，下一交易日執行。每次換模型亦如此。",
    "最後 23 日是較短的尾段，其年化數字只供公式核對，不宜單獨作為有效性證據。期末未有下一交易日的指令保留未執行。",
]


def prefix_inputs(frames, observations, cutoff):
    """No training policy or simulator input frame receives the future suffix."""
    cutoff = pd.Timestamp(cutoff)
    return [frame.loc[frame.date.le(cutoff)].copy() for frame in frames], observations.loc[:cutoff].copy()


def code_hashes(root):
    paths = [root / "run.py", root / "train.py", *sorted((root / "src").rglob("*.py")),
             *sorted((root / "vendor" / "ndxbots" / "src").rglob("*.py"))]
    return {p.relative_to(root).as_posix(): sha256(p) for p in paths}


def checked_simulate(simulator, settings, policy):
    result = simulator.simulate(cost_bps=settings.cost_bps,
                                completion_policy="constrained", exposure_policy=policy)
    failures = result["completion"].loc[
        ~result["completion"].execution_status.isin(["completed", "capped", "rejected"])]
    if not failures.empty:
        raise ValueError(f"Funded execution failed: {failures.iloc[0].to_dict()}")
    result_checks(result, settings)
    return result


def csv(path, rows):
    frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    frame.to_csv(path, index=False, encoding="utf-8-sig")


def train_fold(root, output, fold, candidates, frames, observations, settings, store, annualization):
    from ndxbots.backtest.intraday import IntradaySimulator

    training_frames, training_obs = prefix_inputs(frames, observations, fold["train_end"])
    training_settings = replace(settings, bt_end=fold["train_end"])
    simulator = IntradaySimulator(training_settings, *training_frames, minute_store=store)
    if len(simulator.dates) != fold["train_sessions"]:
        raise AssertionError("Training dates do not match frozen fold")
    rows = []
    directory = output / "training" / fold["fold_id"]
    directory.mkdir(parents=True)
    for number, candidate in enumerate(candidates, 1):
        policy = RulePolicy(training_obs, RuleConfig(**candidate["parameters"]))
        result = checked_simulate(simulator, training_settings, policy)
        row = {"fold_id": fold["fold_id"], "candidate_id": candidate["candidate_id"],
               "train_start": fold["train_start"], "train_end": fold["train_end"],
               **candidate["parameters"],
               **score_curve(result["curve"], settings.initial_cash, annualization),
               "status": "passed", "fill_rows": len(result["fills"]),
               "terminal_pending_orders": result["audit"]["last_unexecuted_order_rows"]}
        candidate_dir = directory / candidate["candidate_id"]
        candidate_dir.mkdir()
        curve_cols = ["date", "equity", "cash", "n_hold", "gross_exp", "cost", "turnover",
                      "pending_order_rows", "effective_gross_budget"]
        csv(candidate_dir / "curve.csv", result["curve"][curve_cols])
        csv(candidate_dir / "decisions.csv", result["decisions"].merge(
            training_obs.reset_index(), on="date", validate="one_to_one"))
        write_json(candidate_dir / "audit.json", result["audit"])
        row["curve_path"] = (candidate_dir / "curve.csv").relative_to(output).as_posix()
        row["curve_sha256"] = sha256(candidate_dir / "curve.csv")
        rows.append(row)
        csv(directory / "candidate_scores.csv", rows)
        print(f"{fold['fold_id']} candidate {number:02d}/{len(candidates)} "
              f"{candidate['candidate_id']} score={row['score']:.6f}", flush=True)
    ranked = rank_candidates(rows)
    ranks = {row["candidate_id"]: i for i, row in enumerate(ranked, 1)}
    for row in rows:
        row["rank"] = ranks[row["candidate_id"]]
        row["selected"] = row["rank"] == 1
    csv(directory / "candidate_scores.csv", rows)
    winner = ranked[0]
    parameters = next(c["parameters"] for c in candidates if c["candidate_id"] == winner["candidate_id"])
    selection = {**fold, "candidate_id": winner["candidate_id"], "parameters": parameters,
                 "score": winner["score"], "training_metrics": winner,
                 "selected_using": "training_prefix_only", "candidate_count": len(candidates)}
    write_json(output / "models" / f"{fold['fold_id']}.json", selection)
    return rows, selection


def period_metrics(result, start, end, initial_cash, annualization):
    curve = result["curve"].reset_index(drop=True)
    dates = pd.to_datetime(curve.date)
    mask = dates.between(pd.Timestamp(start), pd.Timestamp(end))
    indexes = curve.index[mask]
    if len(indexes) == 0:
        raise ValueError("Empty validation interval")
    initial = float(curve.equity.iloc[indexes[0] - 1]) if indexes[0] else float(initial_cash)
    summary = score_curve(curve.loc[mask], initial, annualization)
    decisions = result["decisions"]
    decision_mask = pd.to_datetime(decisions.date).between(pd.Timestamp(start), pd.Timestamp(end))
    action = decisions.loc[decision_mask, "multiplier"]
    switches = decisions.multiplier.diff().loc[decision_mask].dropna().ne(0).sum()
    fills = result["fills"]
    completion = result["completion"]
    completion = completion.loc[pd.to_datetime(completion.date).between(pd.Timestamp(start), pd.Timestamp(end))]
    summary.update(start=str(start), end=str(end),
                   fill_rows=int(pd.to_datetime(fills.date).between(pd.Timestamp(start), pd.Timestamp(end)).sum()),
                   action_counts={str(k): int(v) for k, v in action.value_counts().sort_index().items()},
                   action_switches=int(switches),
                   flat_close_days=int(curve.loc[mask, "gross_exp"].abs().lt(1e-10).sum()),
                   execution_status_counts={str(k): int(v) for k, v in completion.execution_status.value_counts().items()})
    return summary


def save_validation_case(directory, result, observations, metadata, settings):
    directory.mkdir()
    for name, value in result.items():
        if not isinstance(value, pd.DataFrame):
            continue
        value = value.copy()
        if name == "decisions":
            value = value.merge(observations.reset_index(), on="date", validate="one_to_one")
        if "date" in value:
            value = value.merge(metadata, on="date", how="left", validate="many_to_one")
        if "signal_date" in value:
            signal_metadata = metadata.rename(columns={c: "signal_" + c for c in metadata.columns})
            value = value.merge(signal_metadata, on="signal_date", how="left", validate="many_to_one")
        csv(directory / f"{name}.csv", value)
    checks = result_checks(result, settings)
    write_json(directory / "audit.json", result["audit"])
    write_json(directory / "checks.json", checks)
    return checks


def assert_common_bootstrap(results, cutoff):
    """All comparisons begin validation with exactly the same physical account."""
    reference = results["baseline"]
    compared = []
    for name, result in results.items():
        for table in ("curve", "fills", "holdings", "targets", "completion"):
            a, b = reference[table], result[table]
            columns = [c for c in a if c != "agent_reason"]
            a = a.loc[pd.to_datetime(a.date).le(pd.Timestamp(cutoff)), columns].reset_index(drop=True)
            b = b.loc[pd.to_datetime(b.date).le(pd.Timestamp(cutoff)), columns].reset_index(drop=True)
            pd.testing.assert_frame_equal(a, b, check_exact=True)
        compared.append(name)
    return {"passed": True, "through": str(cutoff), "cases": compared,
            "tables": ["curve", "fills", "holdings", "targets", "completion"]}


def execute(root, output, protocol_path):
    protocol = validate_protocol(json.loads(protocol_path.read_text(encoding="utf-8-sig")))
    config, settings = load_configuration(root, root / "config" / "agent.json")
    print("Checking frozen snapshot and preparing chronological folds...", flush=True)
    frames, observations, _ = load_inputs(root, settings)
    dates = observations.loc[settings.bt_start:settings.bt_end].index
    folds = build_folds(dates, protocol["initial_train_sessions"], protocol["validation_sessions"], protocol["include_tail"])
    candidates = build_candidates(protocol)
    # If a partial tail is intentionally excluded, do not replay uncovered dates.
    settings = replace(settings, bt_end=folds[-1]["validation_end"])
    frames, observations = prefix_inputs(frames, observations, settings.bt_end)
    dates = observations.loc[settings.bt_start:settings.bt_end].index
    frozen = {"recorded_before_any_candidate_replay": True,
              "created_at": datetime.now(timezone.utc).isoformat(), "protocol": protocol,
              "candidates": candidates, "folds": folds,
              "score_formula": f"(ending_equity/initial_equity)**({protocol['annualization']}/sessions)-1-abs(max_drawdown)",
              "cost_handling": "NAV is already net of costs; do not subtract costs twice",
              "training_account": "Every candidate starts from initial_cash at the historical start; independent full path",
              "validation_account": "All cases share fixed-one bootstrap, then retain account and prior orders without resets",
              "boundary_timing": "Previous-close orders execute before the new fold's first close decision",
              "config": config, "settings": asdict(settings),
              "data_manifest_sha256": sha256(root / "data" / "manifest.json"),
              "protocol_config_sha256": sha256(protocol_path),
              "agent_config_sha256": sha256(root / "config" / "agent.json"),
              "baseline_settings_sha256": sha256(root / "config" / "baseline_settings.json"),
              "code_sha256": code_hashes(root), "python": platform.python_version(),
              "packages": {p: importlib.metadata.version(p) for p in ("pandas", "numpy", "pyarrow")},
              "network_used": False, "broker_orders_sent": False}
    write_json(output / "protocol.json", frozen)
    protocol_digest = sha256(output / "protocol.json")
    (output / "models").mkdir()
    from ndxbots.backtest.intraday import IntradaySimulator
    from ndxbots.backtest.intraday_prices import IntradayPriceStore
    store = IntradayPriceStore(settings.intraday_root)
    scores, selections = [], []
    for fold in folds:
        print(f"Training {fold['fold_id']}: {fold['train_start']}..{fold['train_end']} "
              f"({fold['train_sessions']} sessions)", flush=True)
        rows, selected = train_fold(root, output, fold, candidates, frames, observations,
                                   settings, store, protocol["annualization"])
        scores.extend(rows)
        selections.append(selected)
        csv(output / "candidate_scores.csv", scores)
        write_json(output / "selected_parameters.json", selections)
        print(f"Selected {selected['candidate_id']} for {fold['validation_start']}..{fold['validation_end']}", flush=True)
    learned = FrozenWalkForwardPolicy(observations, folds, selections, candidates=candidates)
    cutoff = folds[0]["train_end"]
    policies = {"walk_forward": learned, "baseline": None,
                "fixed_half": BootstrapThenPolicy(cutoff, FixedPolicy(.5)),
                "manual_rules": BootstrapThenPolicy(cutoff, RulePolicy(observations, RuleConfig(**config["rules"])))}
    schedule = learned.provenance(dates)
    csv(output / "policy_schedule.csv", schedule)
    results, checks, comparison, fold_comparison = {}, {}, [], []
    simulator = IntradaySimulator(settings, *frames, minute_store=store)
    for name, policy in policies.items():
        print(f"Continuous validation replay: {name}", flush=True)
        result = checked_simulate(simulator, settings, policy)
        metadata = schedule.copy()
        if name != "walk_forward":
            metadata["candidate_id"] = name
            metadata["training_cutoff"] = None
        checks[name] = save_validation_case(output / name, result, observations, metadata, settings)
        overall = {"case": name, "label": LABELS[name], **period_metrics(result,
                   folds[0]["validation_start"], folds[-1]["validation_end"], settings.initial_cash, protocol["annualization"])}
        comparison.append(overall)
        write_json(output / name / "validation_summary.json", overall)
        write_json(output / name / "full_history_summary.json", score_curve(result["curve"], settings.initial_cash, protocol["annualization"]))
        for fold in folds:
            fold_comparison.append({"case": name, "label": LABELS[name], "fold_id": fold["fold_id"],
                                    "is_partial": fold["is_partial"], **period_metrics(result, fold["validation_start"],
                                    fold["validation_end"], settings.initial_cash, protocol["annualization"])})
        results[name] = result
    common = assert_common_bootstrap(results, cutoff)
    if code_hashes(root) != frozen["code_sha256"] or sha256(output / "protocol.json") != protocol_digest:
        raise AssertionError("Code or frozen protocol changed during the run")
    if sha256(root / "data" / "manifest.json") != frozen["data_manifest_sha256"]:
        raise AssertionError("Data manifest changed during the run")
    verify_inputs(root / "data")
    for path, key in ((protocol_path, "protocol_config_sha256"),
                      (root / "config" / "agent.json", "agent_config_sha256"),
                      (root / "config" / "baseline_settings.json", "baseline_settings_sha256")):
        if sha256(path) != frozen[key]:
            raise AssertionError(f"Configuration changed during the run: {path}")
    checks = {"passed": True, "case_checks": checks, "common_bootstrap": common,
              "all_candidates_passed": len(scores) == len(folds) * len(candidates),
              "frozen_code_and_protocol_unchanged": True, "frozen_inputs_and_configuration_unchanged": True,
              "single_continuous_validation_replay_per_case": True}
    limitations = list(LIMITATIONS)
    limitations[2] = f"本輪只搜尋預定 {len(candidates)} 組門檻；結果受這段市場及原選股策略影響，不代表未來獲利或已找到最佳規則。"
    limitations[3] = f"使用 QFQ／碎股研究單位、{settings.cost_bps:g} bps 成本與資金限制；未模擬實盤借券、利息、稅費及交易所排隊。"
    limitations[5] = (f"最後 {folds[-1]['validation_sessions']} 日是較短的尾段，其年化數字只供公式核對，不宜單獨作為有效性證據。"
                      if folds[-1]["is_partial"] else "") + "期末未有下一交易日的指令保留未執行。"
    summary = {"version": "0.2", "generated_at": datetime.now(timezone.utc).isoformat(),
               "protocol": protocol, "folds": folds, "selections": selections,
               "comparison": comparison, "fold_comparison": fold_comparison,
               "checks": checks, "limitations": limitations,
               "validation_start": folds[0]["validation_start"], "validation_end": folds[-1]["validation_end"],
               "protocol_sha256": protocol_digest}
    csv(output / "validation_summary.csv", comparison)
    csv(output / "validation_folds.csv", fold_comparison)
    write_json(output / "summary.json", summary)
    write_json(output / "acceptance.json", checks)
    write_report(output / "report.html", summary)
    return summary


def main(root):
    parser = argparse.ArgumentParser(description="Early Winter Agent 0.2: offline finite threshold training")
    parser.add_argument("--protocol", type=Path, default=root / "config" / "training.json")
    parser.add_argument("--output", type=Path, help="A new directory; existing results are never overwritten")
    args = parser.parse_args()
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output = (args.output or root / "runs" / f"stage2-{timestamp}").resolve()
    if output.exists():
        parser.error(f"Output already exists: {output}")
    output.mkdir(parents=True)
    try:
        with patch("socket.socket.connect", side_effect=RuntimeError("Training is offline")), \
             patch("socket.create_connection", side_effect=RuntimeError("Training is offline")):
            execute(root, output, args.protocol)
        print(f"PASS: {output / 'report.html'}", flush=True)
        return 0
    except Exception as exc:
        write_json(output / "failure.json", {"passed": False, "error_type": type(exc).__name__, "error": str(exc)})
        print(f"FAILED: {type(exc).__name__}: {exc}\nDiagnostic: {output / 'failure.json'}", file=sys.stderr)
        return 1
