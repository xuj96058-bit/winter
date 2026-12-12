"""Finite, causal policy search; all research choices frozen before replay."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd

from .policies import FixedPolicy, RuleConfig, RulePolicy
from .recovery_policy import RecoveryConfig, RecoveryPolicy
from .runner import load_configuration, load_inputs, verify_inputs, write_json, sha256
from .scoring_v3 import DEFAULT_SCORING_PROTOCOL, score_curve_v3, score_group_v3
from .training import BootstrapThenPolicy, FrozenWalkForwardPolicy, build_candidates, build_folds
from .training_runner import (assert_common_bootstrap, checked_simulate, code_hashes, csv,
                              prefix_inputs, save_validation_case)


def candidates_v3():
    rows = [{**c, "family": "rules"} for c in build_candidates()]
    anchors = [(.20, .35, -.04, -.10), (.25, .35, -.06, -.12), (.30, .40, -.06, -.12)]
    for anchor in anchors:
        for mode in ("direct", "staged"):
            for confirmation in (1, 3):
                parameters = dict(zip(("reduce_volatility", "stop_volatility", "reduce_drawdown", "stop_drawdown"), anchor))
                parameters.update(recovery_margin=.15, recovery_mode=mode, confirmation_sessions=confirmation)
                rows.append({"candidate_id": f"r{len(rows)-23:03d}", "family": "recovery", "parameters": parameters})
    return rows


def make_policy(candidate, observations):
    if candidate["family"] == "rules":
        return RulePolicy(observations, RuleConfig(**candidate["parameters"]))
    if candidate["family"] == "recovery":
        return RecoveryPolicy(observations, RecoveryConfig(**candidate["parameters"]))
    raise ValueError("Unknown candidate family")


class FrozenRouter:
    """New confirmation counters at each model boundary; physical account persists."""
    def __init__(self, observations, folds, selections, candidates):
        folds, selections, candidates = deepcopy(folds), deepcopy(selections), deepcopy(candidates)
        self.cutoff = pd.Timestamp(folds[0]["train_end"])
        known = {c["candidate_id"]: c for c in candidates}
        selected = {s["fold_id"]: s for s in selections}
        if len(selected) != len(folds) or set(selected) != {f["fold_id"] for f in folds}:
            raise ValueError("Selections must match all folds")
        self.routes = []
        for fold in folds:
            choice = selected[fold["fold_id"]]
            candidate = known.get(choice["candidate_id"])
            if candidate is None or candidate["parameters"] != choice["parameters"]:
                raise ValueError("Selection is not a declared candidate")
            if pd.Timestamp(fold["train_end"]) >= pd.Timestamp(fold["validation_start"]):
                raise ValueError("Training must precede validation")
            self.routes.append((fold, candidate, make_policy(candidate, observations)))

    def route(self, day):
        day = pd.Timestamp(day)
        if day <= self.cutoff:
            return None
        for route in self.routes:
            if pd.Timestamp(route[0]["validation_start"]) <= day <= pd.Timestamp(route[0]["validation_end"]):
                return route
        raise ValueError(f"Uncovered validation date: {day}")

    def __call__(self, state):
        route = self.route(state["date"])
        if route is None:
            return {"multiplier": 1., "reason": "bootstrap_fixed_one"}
        fold, candidate, policy = route
        decision = dict(policy(state))
        decision["reason"] = f"{fold['fold_id']};{candidate['candidate_id']};trained_through={fold['train_end']};{decision['reason']}"
        return decision

    def provenance(self, dates):
        rows = []
        for day in dates:
            route = self.route(day)
            rows.append({"date": day, "phase": "bootstrap" if route is None else "validation",
                         "fold_id": None if route is None else route[0]["fold_id"],
                         "candidate_id": None if route is None else route[1]["candidate_id"],
                         "training_cutoff": None if route is None else route[0]["train_end"]})
        return pd.DataFrame(rows)


def load_risk_free(path, dates):
    """Use a conservatively lagged latest-vintage Treasury yield proxy, never future rates."""
    raw = pd.read_csv(path)
    if "DGS3MO" not in raw or raw.empty:
        raise ValueError("Expected FRED DGS3MO observations")
    raw = raw.rename(columns={raw.columns[0]: "observation_date"})
    # CSV dates and Parquet calendars can use different datetime units.
    # merge_asof requires identical units even for midnight timestamps.
    raw["observation_date"] = pd.to_datetime(raw.observation_date).dt.as_unit("ns")
    raw["annual_percent"] = pd.to_numeric(raw.DGS3MO, errors="coerce")
    raw = raw.dropna(subset=["annual_percent"]).sort_values("observation_date")
    if raw.observation_date.duplicated().any() or (raw.annual_percent <= -100).any():
        raise ValueError("Invalid risk-free source")
    # H.15 can publish the following business day. Require a further strictly earlier date.
    raw["available_date"] = raw.observation_date + pd.offsets.BDay(1)
    aligned = pd.merge_asof(pd.DataFrame({"date": pd.DatetimeIndex(dates).as_unit("ns")}),
                            raw[["observation_date", "available_date", "annual_percent"]],
                            left_on="date", right_on="available_date", direction="backward", allow_exact_matches=False)
    if aligned.annual_percent.isna().any():
        raise ValueError("Risk-free source does not cover the full replay")
    if ((aligned.date - aligned.observation_date).dt.days > 10).any():
        raise ValueError("Risk-free observations have an excessive gap")
    aligned["daily_return"] = np.expm1(np.log1p(aligned.annual_percent / 100) / 252)
    return aligned.set_index("date").daily_return, aligned


def flat_metrics(metrics):
    out = {k: v for k, v in metrics.items() if not isinstance(v, (list, dict))}
    for key, value in metrics.get("component_scores", {}).items():
        out[f"component_{key}"] = value
    return out


def evaluate(curve, initial, risk_free, scoring):
    dates = pd.DatetimeIndex(pd.to_datetime(curve.date))
    return score_curve_v3(curve, initial, protocol=scoring, risk_free_daily=risk_free.reindex(dates))


def rank(rows):
    return sorted(rows, key=lambda r: (-round(r["score"], 10), r["drawdown_magnitude"],
                                       r.get("total_turnover", 0), r["candidate_id"]))


def score_period(result, start, end, initial_cash, risk_free, scoring):
    curve = result["curve"].reset_index(drop=True)
    mask = pd.to_datetime(curve.date).between(pd.Timestamp(start), pd.Timestamp(end))
    positions = np.flatnonzero(mask)
    if len(positions) == 0:
        raise ValueError("Empty scoring period")
    initial = float(curve.equity.iloc[positions[0]-1]) if positions[0] else initial_cash
    scored = evaluate(curve.loc[mask], initial, risk_free, scoring)
    decisions = result["decisions"]
    selected = pd.to_datetime(decisions.date).between(pd.Timestamp(start), pd.Timestamp(end))
    scored.update(start=str(start), end=str(end),
                  action_counts={str(k): int(v) for k, v in decisions.loc[selected, "multiplier"].value_counts().items()},
                  action_switches=int(decisions.multiplier.diff().loc[selected].dropna().ne(0).sum()))
    return scored


def train_one(output, fold, candidates, frames, observations, settings, store, risk_free, scoring):
    from ndxbots.backtest.intraday import IntradaySimulator
    training_frames, training_obs = prefix_inputs(frames, observations, fold["train_end"])
    local_settings = replace(settings, bt_end=fold["train_end"])
    simulator = IntradaySimulator(local_settings, *training_frames, minute_store=store)
    if len(simulator.dates) != fold["train_sessions"]:
        raise AssertionError("Training prefix date mismatch")
    directory = output / "training" / fold["fold_id"]
    directory.mkdir(parents=True)
    rows = []
    for number, candidate in enumerate(candidates, 1):
        try:
            result = checked_simulate(simulator, local_settings, make_policy(candidate, training_obs))
        except Exception as exc:
            write_json(directory / "candidate_failure.json", {"candidate": candidate, "error": str(exc)})
            raise
        metrics = evaluate(result["curve"], settings.initial_cash, risk_free, scoring)
        row = {"fold_id": fold["fold_id"], **candidate, **flat_metrics(metrics)}
        candidate_dir = directory / candidate["candidate_id"]
        candidate_dir.mkdir()
        csv(candidate_dir / "curve.csv", result["curve"])
        write_json(candidate_dir / "metrics.json", metrics)
        write_json(candidate_dir / "audit.json", result["audit"])
        row["curve_sha256"] = sha256(candidate_dir / "curve.csv")
        rows.append(row)
        csv(directory / "candidate_scores.csv", rows)
        print(f"{fold['fold_id']} {number:02d}/{len(candidates)} {candidate['candidate_id']} net_return={metrics['total_return']:.4f}", flush=True)
    rows = score_group_v3(rows, protocol=scoring)
    if not all(r["score_valid_for_selection"] for r in rows):
        raise ValueError("Insufficient complete periods for training selection")
    csv(directory / "candidate_scores.csv", rows)
    for row in rows:
        write_json(directory / row["candidate_id"] / "group_score.json", row)
    ranked = rank(rows)
    winner = ranked[0]
    rules_winner = rank([r for r in rows if r["family"] == "rules"])[0]
    for name, choice in (("combined", winner), ("rules_only", rules_winner)):
        model = {**fold, **{k: choice[k] for k in ("candidate_id", "family", "parameters", "score")},
                 "selection_source": "training_prefix_only", "scoring": scoring,
                 "training_metrics": choice, "account_path_reset_at_training_start_only": True}
        write_json(output / "models" / f"{fold['fold_id']}-{name}.json", model)
    return rows, {**fold, **winner}, {**fold, **rules_winner}


LABELS = {"weighted_search": "新評分：規則＋恢復政策", "weighted_rules": "新評分：僅原規則",
          "previous_v2": "上一輪 Agent 0.2", "baseline": "原策略", "fixed_half": "固定減半", "manual_rules": "人工規則"}


def render_report(path, summary, results):
    comparisons = summary["comparison"]
    def pct(v): return f"{v:.2%}"
    rows, component_rows, stability_rows = [], [], []
    for row in comparisons:
        sharpe = "未定義" if row.get("sharpe") is None else f"{row['sharpe']:.3f}"
        rows.append(f"<tr><td>{html.escape(row['label'])}</td><td>{row['score']:.2f}</td><td>{sharpe}</td>"
                    f"<td>{pct(row['max_drawdown'])}</td><td>{pct(row['total_return'])}</td></tr>")
        component_rows.append(f"<tr><td>{html.escape(row['label'])}</td>" + "".join(f"<td>{row['component_scores'][k]:.2f}</td>" for k in ("return", "sharpe", "drawdown", "stability")) + "</tr>")
        positive = "無完整期" if row['positive_period_ratio'] is None else pct(row['positive_period_ratio'])
        stability_rows.append(f"<tr><td>{html.escape(row['label'])}</td><td>{row['max_underwater_sessions']}</td><td>{positive}</td><td>{pct(row['net_return_volatility'])}</td><td>{row['longest_nonpositive_periods']}</td></tr>")
    start = pd.Timestamp(summary["validation_start"])
    curves = {}
    for name in ("weighted_search", "weighted_rules", "baseline", "fixed_half"):
        curve = results[name]["curve"].reset_index(drop=True)
        mask = pd.to_datetime(curve.date).ge(start)
        first = int(np.flatnonzero(mask)[0])
        curves[name] = np.r_[1., curve.loc[mask, "equity"].to_numpy() / float(curve.equity.iloc[first-1])]
    lo = min(x.min() for x in curves.values()) * .98
    hi = max(x.max() for x in curves.values()) * 1.02
    colors = ["#2563eb", "#0d9488", "#64748b", "#d97706"]
    paths, legends = [], []
    for (name, values), color in zip(curves.items(), colors):
        points = " ".join(f"{25+i/(len(values)-1)*850:.1f},{270-(v-lo)/(hi-lo)*245:.1f}" for i, v in enumerate(values))
        paths.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{points}"/>')
        legends.append(f'<span style="color:{color}">● {LABELS[name]}</span>')
    assumptions = html.escape(json.dumps(summary["scoring"], ensure_ascii=False, indent=2))
    limitations = "".join(f"<li>{html.escape(s)}</li>" for s in summary["limitations"])
    selections = "".join(f"<tr><td>{s['fold_id']}</td><td>{s['train_end']}</td><td>{s['validation_start']}—{s['validation_end']}</td><td>{s['candidate_id']}</td><td>{s['family']}</td></tr>" for s in summary["selections"])
    path.write_text(f'''<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Early Winter · 第三輪風控訓練</title><style>body{{font:16px/1.75 system-ui,"Microsoft JhengHei",sans-serif;max-width:1080px;margin:40px auto;padding:0 24px;color:#16243a;background:#f8fafc}}h1{{line-height:1.3}}section{{background:white;border:1px solid #e2e8f0;border-radius:12px;padding:24px;margin:20px 0}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{text-align:left;padding:10px;border-bottom:1px solid #e2e8f0}}pre{{white-space:pre-wrap;font-size:13px;background:#f1f5f9;padding:16px}}.legend{{display:flex;gap:20px;flex-wrap:wrap}}svg{{width:100%;height:auto}}.note{{color:#475569}}</style>
<h1>Early Winter · 第三輪風控訓練</h1><p>夏普 35% · 最大回撤 25% · 收益 25% · 跨期穩定性 15%</p>
<p class="note">歷史研究驗證：{summary['validation_start']} 至 {summary['validation_end']}。既有資料曾參與研究，並非全新盲測。</p>
<section><h2>完整驗證期間比較</h2><table><tr><th>策略</th><th>綜合分數 /100</th><th>夏普</th><th>最大回撤</th><th>累計淨收益</th></tr>{''.join(rows)}</table><p>各策略承接相同初始帳戶，成本、交易日程、持倉及待成交指令連續。這6個固定比較策略構成驗證評分組。分數是組內相對分數，不能與別組或別期分數直接比較。</p></section>
<section><h2>組內標準化後的四項分數</h2><table><tr><th>策略</th><th>收益 25%</th><th>夏普 35%</th><th>回撤控制 25%</th><th>穩定性 15%</th></tr>{''.join(component_rows)}</table><p>每個原始子指標在同組內以最小—最大值線性轉成0–100分；越低越好的項目反向計分。全部相同時給50分，未定義夏普給0分。</p></section>
<section><h2>修復與穩定性原始數據</h2><table><tr><th>策略</th><th>最長水下交易日</th><th>正收益期比例</th><th>年化日收益波動</th><th>最長連續非正收益期</th></tr>{''.join(stability_rows)}</table><p>回撤控制＝回撤幅度分與最長水下期分各半，期末未修復區間仍計入。穩定性＝正收益期比例、日收益波動與最長連續非正收益期三項分數等權；每21交易日為一期，不足一期的尾段不計正收益比例與連續期統計。</p></section>
<section><h2>驗證淨值走勢（起點＝1）</h2><div class="legend">{' '.join(legends)}</div><svg viewBox="0 0 900 300" role="img" aria-label="驗證淨值走勢">{''.join(paths)}<text x="5" y="295" font-size="12">{summary['validation_start']}</text><text x="780" y="295" font-size="12">{summary['validation_end']}</text></svg></section>
<section><h2>每段選出的模型</h2><table><tr><th>區段</th><th>只訓練至</th><th>凍結後驗證</th><th>候選</th><th>類型</th></tr>{selections}</table><p>最終研究模型使用截至 {summary['latest_model']['train_end']} 的全部歷史重新選參：{summary['latest_model']['candidate_id']}。這個最終擬合模型尚未在之後的新行情驗證。</p></section>
<section><h2>事前固定的計分設定</h2><pre>{assumptions}</pre><p>夏普採 FRED 三個月美國國債收益率代理，保守延後使用，按 252 交易日換算。現金帳戶沿用原引擎，不計利息；零交易不是無風險收益帳戶。利率使用最新版本歷史，並非歷史發布版本。</p></section>
<section><h2>資料與限制</h2><ul>{limitations}</ul><p>完整協定、全部候選評分、成交檢查與模型 JSON 保存於本次訓練目錄。所有候選及驗證檢查：通過。</p><p><a href="https://fred.stlouisfed.org/series/DGS3MO">FRED 利率來源</a></p></section></html>''', encoding="utf-8")


def execute(root, output, risk_free_path):
    config, settings = load_configuration(root, root / "config" / "agent.json")
    frames, observations, manifest = load_inputs(root, settings)
    dates = observations.loc[settings.bt_start:settings.bt_end].index
    folds = build_folds(dates, 252, 63, True)
    candidates = candidates_v3()
    scoring = deepcopy(DEFAULT_SCORING_PROTOCOL)
    risk_free, aligned = load_risk_free(risk_free_path, dates)
    csv(output / "risk_free_aligned.csv", aligned)
    prior_models_path = root / "runs" / "stage2-first" / "selected_parameters.json"
    prior_models = json.loads(prior_models_path.read_text(encoding="utf-8-sig"))
    input_paths = [root / "data" / "manifest.json", root / "config" / "agent.json",
                   root / "config" / "baseline_settings.json", risk_free_path, prior_models_path]
    input_hashes = {str(p): sha256(p) for p in input_paths}
    source_hashes = {**code_hashes(root), "train_v3.py": sha256(root / "train_v3.py")}
    protocol = {"version": "0.3", "recorded_before_any_candidate_replay": True,
                "created_at": datetime.now(timezone.utc).isoformat(), "scoring": scoring,
                "candidates": candidates, "folds": folds, "settings": asdict(settings),
                "input_hashes": input_hashes, "code_sha256": source_hashes,
                "selection": "highest round(training-prefix score,10), ties lower drawdown then turnover then id",
                "normalization_groups": "36 same-base-strategy candidates per training prefix; rules-only selection is restricted to24 within the same36 normalization; six fixed validation cases per evaluation period",
                "state_reset": "confirmation counter resets at each selected model boundary; account and orders persist",
                "risk_free_source": "https://fred.stlouisfed.org/series/DGS3MO",
                "risk_free_lag": "observation date + one weekday, strictly earlier than return date; latest vintage",
                "risk_free_conversion": "(1 + annual_percent/100) ** (1/252) - 1; yield proxy approximation",
                "cash_interest": "zero, unchanged from baseline engine", "broker_orders_sent": False,
                "network_during_training": False, "hard_drawdown_cap": None,
                "latest_fit": "same fixed candidates on full527 sessions after all chronological selections",
                "outer_validation_used_for_selection": False}
    write_json(output / "protocol.json", protocol)
    protocol_hash = sha256(output / "protocol.json")
    (output / "models").mkdir()
    from ndxbots.backtest.intraday import IntradaySimulator
    from ndxbots.backtest.intraday_prices import IntradayPriceStore
    store = IntradayPriceStore(settings.intraday_root)
    all_scores, selections, rules_selections = [], [], []
    for fold in folds:
        rows, selection, rule_selection = train_one(output, fold, candidates, frames, observations, settings, store, risk_free, scoring)
        all_scores.extend(rows)
        selections.append(selection)
        rules_selections.append(rule_selection)
        csv(output / "candidate_scores.csv", all_scores)
        write_json(output / "selected_parameters.json", selections)
        print(f"SELECT {fold['fold_id']} combined={selection['candidate_id']} rules={rule_selection['candidate_id']}", flush=True)
    learned = FrozenRouter(observations, folds, selections, candidates)
    rules = FrozenRouter(observations, folds, rules_selections, candidates)
    cutoff = folds[0]["train_end"]
    policies = {"weighted_search": learned, "weighted_rules": rules,
                "previous_v2": FrozenWalkForwardPolicy(observations, folds, prior_models),
                "baseline": None, "fixed_half": BootstrapThenPolicy(cutoff, FixedPolicy(.5)),
                "manual_rules": BootstrapThenPolicy(cutoff, RulePolicy(observations, RuleConfig(**config["rules"])))}
    schedule = learned.provenance(dates)
    csv(output / "policy_schedule.csv", schedule)
    results, comparisons, checks, fold_comparisons = {}, [], {}, []
    simulator = IntradaySimulator(settings, *frames, minute_store=store)
    for name, policy in policies.items():
        print(f"VALIDATION {name}", flush=True)
        result = checked_simulate(simulator, settings, policy)
        metadata = (policy.provenance(dates) if hasattr(policy, "provenance") else schedule.copy())
        if name in ("baseline", "fixed_half", "manual_rules"):
            metadata["candidate_id"] = name
            metadata["training_cutoff"] = None
        checks[name] = save_validation_case(output / name, result, observations, metadata, settings)
        metrics = score_period(result, folds[0]["validation_start"], folds[-1]["validation_end"], settings.initial_cash, risk_free, scoring)
        row = {"case": name, "label": LABELS[name], **metrics}
        comparisons.append(row)
        for fold in folds:
            fold_comparisons.append({"case": name, "fold_id": fold["fold_id"], "partial": fold["is_partial"],
                **score_period(result, fold["validation_start"], fold["validation_end"], settings.initial_cash, risk_free, scoring)})
        results[name] = result
    comparisons = score_group_v3(comparisons, protocol=scoring)
    for row in comparisons:
        write_json(output / row["case"] / "validation_metrics.json", row)
    fold_comparisons = [row for fold in folds for row in score_group_v3(
        [r for r in fold_comparisons if r["fold_id"] == fold["fold_id"]], protocol=scoring)]
    common = assert_common_bootstrap(results, cutoff)
    # Final research fit is predetermined, never selected using the outer validation ranking.
    final_fold = {"fold_id": "latest", "train_start": str(dates[0].date()), "train_end": str(dates[-1].date()), "train_sessions": len(dates)}
    final_rows, latest, _ = train_one(output, final_fold, candidates, frames, observations, settings, store, risk_free, scoring)
    all_scores.extend(final_rows)
    csv(output / "candidate_scores.csv", all_scores)
    if source_hashes != {**code_hashes(root), "train_v3.py": sha256(root / "train_v3.py")}:
        raise AssertionError("Source changed during training")
    if protocol_hash != sha256(output / "protocol.json") or any(sha256(Path(p)) != h for p, h in input_hashes.items()):
        raise AssertionError("Protocol or input changed during training")
    verify_inputs(root / "data")
    acceptance = {"passed": True, "case_checks": checks, "common_bootstrap": common,
                  "candidate_replays": len(all_scores), "expected_candidate_replays": len(candidates)*(len(folds)+1),
                  "frozen_sources_and_inputs": True, "all_candidates_passed": True}
    limitations = ["完整回放只涵蓋 527 個交易日；日線有更早歷史，但分鐘資料尚不支持完整延長。",
                   "既有資料曾參與研究，這次屬於新協定的歷史研究驗證，不是全新盲測。",
                   "歷史成分來源、FINRA 發布與修訂版本仍有限制；行情補齊不能消除這些偏差。",
                   "保持每日減倉、週二/週五加倉決策及 T+1 成交；使用原有 QFQ 研究單位及 10 bps 成本。",
                   "無借券、稅費、利息及交易所排隊完整模擬；現金不計息。",
                   "穩定性以完整21交易日期間統計正收益比例及最長連續非正收益期；尾段不足一期排除。",
                   "組內最小—最大標準化對比較組成員敏感；跨組、跨期分數不可直接比較。",
                   "回撤控制兩個子項等權，穩定性三個子項等權；這是圖中未指定細節的事前研究設定，沒有額外實盤回撤上限。",
                   "最終模型以全部歷史重新選參，尚無之後新資料的驗證。"]
    summary = {"version": "0.3", "scoring": scoring, "folds": folds, "selections": selections,
               "rules_selections": rules_selections, "comparison": comparisons, "fold_comparison": fold_comparisons,
               "latest_model": latest, "checks": acceptance, "limitations": limitations,
               "validation_start": folds[0]["validation_start"], "validation_end": folds[-1]["validation_end"],
               "protocol_sha256": protocol_hash, "completed_at": datetime.now(timezone.utc).isoformat()}
    csv(output / "validation_summary.csv", [{"case": r["case"], "label": r["label"], **flat_metrics(r)} for r in comparisons])
    csv(output / "validation_folds.csv", [flat_metrics(r) for r in fold_comparisons])
    write_json(output / "summary.json", summary)
    write_json(output / "acceptance.json", acceptance)
    render_report(output / "report.html", summary, results)
    return summary


def main(root):
    parser = argparse.ArgumentParser(description="Early Winter 0.3 weighted risk-control training")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--risk-free", type=Path, default=root / "research_inputs" / "DGS3MO.csv")
    args = parser.parse_args()
    output = (args.output or root / "runs" / f"stage3-{datetime.now():%Y%m%d-%H%M%S}").resolve()
    if output.exists():
        parser.error(f"Output exists: {output}")
    output.mkdir(parents=True)
    try:
        with patch("socket.socket.connect", side_effect=RuntimeError("Training is offline")), patch("socket.create_connection", side_effect=RuntimeError("Training is offline")):
            execute(root, output, args.risk_free.resolve())
        print(f"PASS {output / 'report.html'}", flush=True)
        return 0
    except Exception as exc:
        write_json(output / "failure.json", {"error_type": type(exc).__name__, "error": str(exc)})
        raise
