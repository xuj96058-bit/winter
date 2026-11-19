"""One predeclared adaptive research iteration; v3 scoring stays byte-for-byte fixed."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
import argparse
import html
import json
from unittest.mock import patch

import numpy as np
import pandas as pd

from .half_centered_policy import HalfCenteredConfig, HalfCenteredPolicy, build_shadow_observations
from .policies import FixedPolicy, RuleConfig, RulePolicy
from .runner import load_configuration, load_inputs, sha256, verify_inputs, write_json
from .scoring_v3 import DEFAULT_SCORING_PROTOCOL, score_group_v3
from .training import BootstrapThenPolicy, FrozenWalkForwardPolicy, build_folds
from .training_runner import assert_common_bootstrap, checked_simulate, code_hashes, csv, prefix_inputs, save_validation_case
from .training_v3 import FrozenRouter, candidates_v3, make_policy, load_risk_free, flat_metrics, rank, score_period


def candidates_v4():
    rows = candidates_v3()
    rows += [{"candidate_id": "f050", "family": "fixed", "parameters": {"multiplier": .5}},
             {"candidate_id": "f100", "family": "fixed", "parameters": {"multiplier": 1.}}]
    for enable_boost in (False, True):
        for vol in ((.35,) if not enable_boost else (.25, .35)):
            for stop in (-.08, -.12):
                for confirmation in (1, 3):
                    rows.append({"candidate_id": f"h{len(rows)-37:03d}", "family": "half_centered",
                        "parameters": {"enable_boost": enable_boost, "shadow_vol_limit": vol,
                            "shadow_stop_drawdown": stop, "confirmation_sessions": confirmation, "cooldown_sessions": 5}})
    if len(rows) != 50 or len({c["candidate_id"] for c in rows}) != 50:
        raise AssertionError("Expected fixed50-candidate protocol")
    return rows


def make_policy_v4(candidate, observations):
    if candidate["family"] == "fixed":
        return FixedPolicy(**candidate["parameters"])
    if candidate["family"] == "half_centered":
        return HalfCenteredPolicy(observations, HalfCenteredConfig(**candidate["parameters"]))
    return make_policy(candidate, observations)


class RouterV4(FrozenRouter):
    def __init__(self, observations, folds, selections, candidates):
        folds, selections, candidates = deepcopy(folds), deepcopy(selections), deepcopy(candidates)
        self.cutoff = pd.Timestamp(folds[0]["train_end"])
        known = {c["candidate_id"]: c for c in candidates}
        selected = {s["fold_id"]: s for s in selections}
        if len(selected) != len(folds) or set(selected) != {f["fold_id"] for f in folds}:
            raise ValueError("Frozen selections must match folds exactly")
        self.routes = []
        for fold in folds:
            choice = selected[fold["fold_id"]]
            candidate = known[choice["candidate_id"]]
            if candidate["parameters"] != choice["parameters"] or pd.Timestamp(fold["train_end"]) >= pd.Timestamp(fold["validation_start"]):
                raise ValueError("Invalid frozen policy or training cutoff")
            self.routes.append((fold, candidate, make_policy_v4(candidate, observations)))


PROCEDURES = ("primary", "incumbents_plus_fixed", "incumbents_only", "recent252")
LABELS = {"primary": "本輪：半倉起點與原策略風險", "incumbents_plus_fixed": "對照：舊候選加入固定倉位",
          "incumbents_only": "對照：僅舊候選、相同訓練流程", "recent252": "對照：最近252日選參",
          "v3": "上一輪動態模型", "weighted_rules": "上一輪僅門檻模型", "previous_v2": "Agent0.2",
          "baseline": "原策略", "fixed_half": "固定半倉", "manual_rules": "人工規則"}


def train_fold_v4(output, fold, candidates, frames, observations, settings, store, rates, scoring):
    from ndxbots.backtest.intraday import IntradaySimulator
    training_frames, training_obs = prefix_inputs(frames, observations, fold["train_end"])
    training_settings = replace(settings, bt_end=fold["train_end"])
    simulator = IntradaySimulator(training_settings, *training_frames, minute_store=store)
    dates = pd.DatetimeIndex(simulator.dates)
    if len(dates) != fold["train_sessions"] or len(dates) < 252:
        raise ValueError("Unexpected training prefix")
    bootstrap_cutoff = dates[62]
    expanding_start = str(dates[63].date())
    recent_start = str(dates[max(63, len(dates)-252)].date())
    directory = output / "training" / fold["fold_id"]
    directory.mkdir(parents=True)
    rows, recent_rows = [], []
    common_training_prefix = None
    for number, candidate in enumerate(candidates, 1):
        policy = BootstrapThenPolicy(bootstrap_cutoff, make_policy_v4(candidate, training_obs))
        try:
            result = checked_simulate(simulator, training_settings, policy)
        except Exception as exc:
            write_json(directory / "failure.json", {"candidate": candidate, "error": str(exc)})
            raise
        bootstrap_marks = result["curve"].iloc[:63][["date", "equity", "cash", "gross_exp"]].reset_index(drop=True)
        if common_training_prefix is None:
            common_training_prefix = bootstrap_marks.copy()
        else:
            pd.testing.assert_frame_equal(common_training_prefix, bootstrap_marks, check_exact=True)
        metrics = score_period(result, expanding_start, fold["train_end"], settings.initial_cash, rates, scoring)
        recent_metrics = score_period(result, recent_start, fold["train_end"], settings.initial_cash, rates, scoring)
        candir = directory / candidate["candidate_id"]
        candir.mkdir()
        csv(candir / "curve.csv", result["curve"])
        write_json(candir / "audit.json", result["audit"])
        write_json(candir / "raw_expanding.json", metrics)
        write_json(candir / "raw_recent252.json", recent_metrics)
        base = {"fold_id": fold["fold_id"], **candidate, "curve_sha256": sha256(candir / "curve.csv")}
        rows.append({**base, **flat_metrics(metrics)})
        recent_rows.append({**base, **flat_metrics(recent_metrics)})
        if number % 5 == 0:
            print(f"{fold['fold_id']} {number}/{len(candidates)} complete", flush=True)
    rows = score_group_v3(rows, protocol=scoring)
    recent_rows = score_group_v3(recent_rows, protocol=scoring)
    if not all(r["score_valid_for_selection"] for r in rows+recent_rows):
        raise ValueError("Missing complete scoring periods")
    csv(directory / "candidate_scores.csv", rows)
    csv(directory / "recent_candidate_scores.csv", recent_rows)
    selected = {
        "primary": rank(rows)[0],
        "incumbents_plus_fixed": rank([r for r in rows if r["family"] != "half_centered"])[0],
        "incumbents_only": rank([r for r in rows if r["family"] in ("rules", "recovery")])[0],
        "recent252": rank(recent_rows)[0],
    }
    choices = {}
    for procedure, choice in selected.items():
        choices[procedure] = {**fold, **choice, "procedure": procedure,
            "selection_source": "historical_prefix_only; prior outer data informed research design",
            "bootstrap_sessions": 63, "scoring": scoring}
        write_json(output / "models" / f"{fold['fold_id']}-{procedure}.json", choices[procedure])
    print("SELECT " + fold["fold_id"] + " " + " ".join(f"{k}={v['candidate_id']}" for k,v in choices.items()), flush=True)
    return rows, recent_rows, choices


def source_hashes(root):
    return {**code_hashes(root), **{name: sha256(root/name) for name in ("train_v3.py", "train_v4.py")}}


def report(path, summary, results):
    def pct(v): return f"{v:.2%}"
    rows = "".join(f"<tr><td>{html.escape(r['label'])}</td><td>{r['score']:.2f}</td><td>{r['sharpe']:.3f}</td><td>{pct(r['total_return'])}</td><td>{pct(r['max_drawdown'])}</td><td>{r['max_underwater_sessions']}</td><td>{r['total_costs']:.2f}</td></tr>" for r in summary["comparison"])
    components = "".join(f"<tr><td>{html.escape(r['label'])}</td>" + "".join(f"<td>{r['component_scores'][k]:.2f}</td>" for k in ("return","sharpe","drawdown","stability")) + "</tr>" for r in summary["comparison"])
    selection_rows = "".join(f"<tr><td>{s['fold_id']}</td><td>{s['train_end']}</td><td>{s['candidate_id']}</td><td>{s['family']}</td></tr>" for s in summary["selections"]["primary"])
    start = pd.Timestamp(summary["validation_start"])
    curves = {}
    for name in ("primary", "incumbents_plus_fixed", "v3", "fixed_half"):
        curve = results[name]["curve"].reset_index(drop=True)
        mask = pd.to_datetime(curve.date).ge(start)
        first = int(np.flatnonzero(mask)[0])
        curves[name] = np.r_[1., curve.loc[mask,"equity"].to_numpy()/float(curve.equity.iloc[first-1])]
    low = min(v.min() for v in curves.values())*.98
    high = max(v.max() for v in curves.values())*1.02
    paths, legend = [], []
    for (name, values), color in zip(curves.items(), ("#2563eb", "#0d9488", "#9333ea", "#d97706")):
        points = " ".join(f"{55+i/(len(values)-1)*810:.1f},{260-(v-low)/(high-low)*230:.1f}" for i,v in enumerate(values))
        paths.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{points}"/>')
        legend.append(f'<span style="color:{color}">● {LABELS[name]}</span>')
    grid = "".join(f'<line x1="50" x2="870" y1="{260-i*57.5}" y2="{260-i*57.5}" stroke="#e2e8f0"/><text x="0" y="{264-i*57.5}" font-size="12">{low+i*(high-low)/4:.2f}</text>' for i in range(5))
    old = summary["diagnosis"]
    differences = "".join(f"<li>{name}：{old['score_components'][key]['weighted_new_minus_half']:+.2f}分</li>" for key,name in (("sharpe","夏普"),("drawdown","回撤控制"),("return","收益"),("stability","穩定性")))
    limitations = "".join(f"<li>{html.escape(s)}</li>" for s in summary["limitations"])
    path.write_text(f'''<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Early Winter · 問題分析與第四輪訓練</title>
<style>body{{font:16px/1.75 system-ui,"Microsoft JhengHei",sans-serif;color:#14253c;background:#f8fafc;max-width:1120px;margin:35px auto;padding:0 22px}}section{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:24px;margin:20px 0;overflow-x:auto}}h1{{line-height:1.3}}table{{border-collapse:collapse;width:100%;font-size:14px}}td,th{{text-align:left;padding:9px;border-bottom:1px solid #e2e8f0;white-space:nowrap}}svg{{width:100%;height:auto}}.legend{{display:flex;gap:16px;flex-wrap:wrap}}pre{{white-space:pre-wrap;font-size:12px;background:#f1f5f9;padding:12px}}</style>
<h1>Early Winter · 問題分析與第四輪訓練</h1><p>評分程式與第三輪逐位元相同：累計淨收益25%／夏普35%／回撤控制25%／穩定性15%。</p>
<section><h2>上一輪為何落後固定半倉</h2><p>平均實際曝險61.12%對47.30%，只多賺2.47個百分點；年化波動33.49%對25.75%，最大回撤14.69%對10.90%。原比較組中的40.52分差距：</p><ul>{differences}</ul><p>成本多432.30美元，換手多約53%；並非成交筆數更多。QQQ平靜時仍可能發生持股衝擊。原候選池缺少固定半倉，無法直接選擇這個基準。</p></section>
<section><h2>本輪改動與對照</h2><p>加入固定半倉／固定原曝險，以及12個以半倉為常態的新政策；只用當時原策略虛擬帳戶的20日收益、21日波動及63日回撤，配合QQQ條件判斷是否加倉。恢復確認與冷卻期限制反覆切換，成交時點維持原設定。</p><p>所有50個候選先完成共同63日暖身，再以相同評分選參。主方案採擴大歷史；另保存僅舊候選、舊候選加固定倉位、最近252日選參三個事前設定對照。對照結果不會用來事後替換主方案。</p></section>
<section><h2>相同期間、相同比較組重新評分</h2><p>{summary['validation_start']} 至 {summary['validation_end']}，275交易日。10個策略同組標準化，因此舊策略分數也會改變；不能與上輪6策略組的分數直接相比。</p><table><tr><th>策略</th><th>總分</th><th>夏普</th><th>累計淨收益</th><th>最大回撤</th><th>最長水下日</th><th>成本</th></tr>{rows}</table></section>
<section><h2>四項分數</h2><table><tr><th>策略</th><th>收益25%</th><th>夏普35%</th><th>回撤25%</th><th>穩定15%</th></tr>{components}</table></section>
<section><h2>驗證淨值（共同起點1）</h2><div class="legend">{''.join(legend)}</div><svg viewBox="0 0 900 300" role="img" aria-label="相同起點淨值比較">{grid}{''.join(paths)}<text x="55" y="290" font-size="12">{summary['validation_start']}</text><text x="780" y="290" font-size="12">{summary['validation_end']}</text></svg></section>
<section><h2>主方案逐段選參</h2><table><tr><th>段</th><th>訓練截止</th><th>候選</th><th>類型</th></tr>{selection_rows}</table><p>全歷史最新研究擬合：{summary['latest_models']['primary']['candidate_id']}，截至2026-09-18。該最終模型尚未經之後的新行情驗證。</p></section>
<section><h2>保留的限制</h2><ul>{limitations}</ul><p>評分程式hash：{summary['scoring_sha256']}。完整協定、候選曲線、選參、檢查及模型另存本輪資料夾。</p><p><a href="https://scikit-learn.org/stable/common_pitfalls.html">驗證資料反覆用於調整模型的限制</a></p></section></html>''', encoding="utf-8")


def execute(root, output):
    previous = root/"runs/stage3-user-score-20261025"
    prior = json.loads((previous/"summary.json").read_text(encoding="utf-8"))
    prior_protocol = json.loads((previous/"protocol.json").read_text(encoding="utf-8"))
    scoring_sha = sha256(root/"src/early_winter/scoring_v3.py")
    if scoring_sha != prior_protocol["code_sha256"]["src/early_winter/scoring_v3.py"] or DEFAULT_SCORING_PROTOCOL != prior["scoring"]:
        raise AssertionError("User requires unchanged scoring code and settings")
    scoring = deepcopy(prior["scoring"])
    config, settings = load_configuration(root, root/"config/agent.json")
    frames, obs, _ = load_inputs(root, settings)
    baseline_source = previous/"baseline/curve.csv"
    baseline_curve = pd.read_csv(baseline_source, parse_dates=["date"])
    observations = build_shadow_observations(obs, baseline_curve)
    dates = obs.loc[settings.bt_start:settings.bt_end].index
    folds = build_folds(dates)
    rates, rate_frame = load_risk_free(root/"research_inputs/DGS3MO.csv", dates)
    csv(output/"risk_free_aligned.csv", rate_frame)
    csv(output/"shadow_observations.csv", observations.reset_index())
    candidates = candidates_v4()
    diagnosis_path = root/"research_inputs/v4-diagnosis/gap_analysis.json"
    diagnosis = json.loads(diagnosis_path.read_text(encoding="utf-8"))
    input_files = [root/"data/manifest.json", root/"config/agent.json", root/"config/baseline_settings.json",
                   root/"research_inputs/DGS3MO.csv", previous/"summary.json", previous/"protocol.json", baseline_source, diagnosis_path,
                   root/"runs/stage2-first/selected_parameters.json"]
    fingerprints = {str(p):sha256(p) for p in input_files}
    sources = source_hashes(root)
    protocol = {"version":"0.4", "frozen_before_any_new_candidate_replay":True,
        "created_at":datetime.now(timezone.utc).isoformat(), "scoring":scoring, "scoring_sha256":scoring_sha,
        "scoring_unchanged_from_v3":True, "candidates":candidates, "folds":folds, "settings":asdict(settings),
        "input_hashes":fingerprints, "code_sha256":sources,
        "training_bootstrap":"first63 sessions fixed1, score following sessions; account then continuous",
        "primary_selection":"expanding prefix after common bootstrap; group50, same v3 rank rounding10/dd/turnover/id",
        "ablations":list(PROCEDURES[1:]), "recent_selection":"score last min(252,training_sessions-63) sessions of same continuous path",
        "candidate_group":"all50 for all selectors; restrictions only limit eligible winners",
        "validation_group":list(LABELS), "outer_bootstrap":"same first252 fixed1 account as v3; frozen policy follows",
        "policy_state":"fresh confirmation/cooldown at selected-model boundary; account and orders persist",
        "research_status":"adaptive historical research: prior validation informed design; not unseen test",
        "validation_used_to_pick_best_ablation":False, "network_used":False, "broker_orders_sent":False,
        "shadow_feature_source":"fixed original strategy, independent of controller; causal trailing rolling features at closeT for T+1"}
    write_json(output/"protocol.json",protocol)
    phash=sha256(output/"protocol.json")
    (output/"models").mkdir()
    from ndxbots.backtest.intraday import IntradaySimulator
    from ndxbots.backtest.intraday_prices import IntradayPriceStore
    store=IntradayPriceStore(settings.intraday_root)
    selections={p:[] for p in PROCEDURES}
    all_rows, all_recent=[],[]
    for fold in folds:
        rows, recent, choices=train_fold_v4(output,fold,candidates,frames,observations,settings,store,rates,scoring)
        all_rows.extend(rows); all_recent.extend(recent)
        for p in PROCEDURES: selections[p].append(choices[p])
        csv(output/"candidate_scores.csv",all_rows)
        write_json(output/"selected_parameters.json",selections)
    cutoff=folds[0]["train_end"]
    previous_v2=json.loads((root/"runs/stage2-first/selected_parameters.json").read_text(encoding="utf-8"))
    policies={p:RouterV4(observations,folds,selections[p],candidates) for p in PROCEDURES}
    policies.update(v3=FrozenRouter(obs,folds,prior["selections"],candidates_v3()),
        weighted_rules=FrozenRouter(obs,folds,prior["rules_selections"],candidates_v3()),
        previous_v2=FrozenWalkForwardPolicy(obs,folds,previous_v2), baseline=None,
        fixed_half=BootstrapThenPolicy(cutoff,FixedPolicy(.5)),
        manual_rules=BootstrapThenPolicy(cutoff,RulePolicy(obs,RuleConfig(**config["rules"]))))
    simulator=IntradaySimulator(settings,*frames,minute_store=store)
    results,checks,comparisons,fold_comparisons={}, {}, [], []
    for name,policy in policies.items():
        print("VALIDATION "+name,flush=True)
        result=checked_simulate(simulator,settings,policy)
        schedule=(policy.provenance(dates) if hasattr(policy,"provenance") else policies["primary"].provenance(dates))
        if name in ("baseline","fixed_half","manual_rules"):
            schedule["candidate_id"]=name; schedule["training_cutoff"]=None
        checks[name]=save_validation_case(output/name,result,observations,schedule,settings)
        metrics=score_period(result,folds[0]["validation_start"],folds[-1]["validation_end"],settings.initial_cash,rates,scoring)
        comparisons.append({"case":name,"label":LABELS[name],**metrics})
        for fold in folds:
            fold_comparisons.append({"case":name,"fold_id":fold["fold_id"],"partial":fold["is_partial"],
                **score_period(result,fold["validation_start"],fold["validation_end"],settings.initial_cash,rates,scoring)})
        results[name]=result
    comparisons=score_group_v3(comparisons,protocol=scoring)
    for row in comparisons: write_json(output/row["case"]/"validation_metrics.json",row)
    fold_comparisons=[row for f in folds for row in score_group_v3([r for r in fold_comparisons if r["fold_id"]==f["fold_id"]],protocol=scoring)]
    common=assert_common_bootstrap(results,cutoff)
    # Feature generation must reproduce exactly the current unchanged baseline, not a hidden alternate path.
    pd.testing.assert_frame_equal(results["baseline"]["curve"][["date","equity"]].reset_index(drop=True),baseline_curve[["date","equity"]].reset_index(drop=True),check_exact=False,rtol=1e-12,atol=1e-9)
    for current,old in (("v3","weighted_search"),("fixed_half","fixed_half"),("baseline","baseline")):
        oldcurve=pd.read_csv(previous/old/"curve.csv",parse_dates=["date"])
        pd.testing.assert_frame_equal(results[current]["curve"][["date","equity"]].reset_index(drop=True),oldcurve[["date","equity"]].reset_index(drop=True),check_exact=False,rtol=1e-12,atol=1e-9)
    latest_fold={"fold_id":"latest","train_start":str(dates[0].date()),"train_end":str(dates[-1].date()),"train_sessions":len(dates)}
    latest_rows,latest_recent,latest=train_fold_v4(output,latest_fold,candidates,frames,observations,settings,store,rates,scoring)
    all_rows.extend(latest_rows); all_recent.extend(latest_recent)
    if source_hashes(root)!=sources or sha256(output/"protocol.json")!=phash or any(sha256(Path(p))!=h for p,h in fingerprints.items()):
        raise AssertionError("Frozen sources/protocol/inputs changed")
    verify_inputs(root/"data")
    acceptance={"passed":True,"candidate_replays":len(all_rows),"expected_candidate_replays":300,
        "validation_cases":len(results),"common_bootstrap":common,"case_checks":checks,"scoring_unchanged":True,
        "old_paths_reproduced":True,"shadow_matches_independent_baseline":True,"training_bootstrap_comparable":True,"frozen_sources_and_inputs":True}
    limitations=["本輪設計使用了上一輪已看過的驗證結果，屬於適應性歷史研究，不能宣稱全新盲測。",
        "只有527個完整交易日；前瞻能力須等待未用於設計的新資料。",
        "與v3相比同時改了候選池與共同63日訓練暖身，額外對照用於區分這些影響。",
        "分數按本輪10個策略同組正規化，公式未改，但不能與舊6策略組分數直接比較。",
        "最近252日方案是事前設定對照，不因其外層結果好而替換主方案。",
        "QQQ或策略近期風險不能保證預測個股跳空；原策略自身的虛擬帳戶特徵只包含當時資訊。",
        "原有歷史成分、FINRA發布與修訂、成交摩擦限制仍在；10bps成本、無現金利息和Tue/Fri加倉時點均未變。"]
    summary={"version":"0.4","scoring":scoring,"scoring_sha256":scoring_sha,"folds":folds,
        "selections":selections,"comparison":comparisons,"fold_comparison":fold_comparisons,"latest_models":latest,
        "checks":acceptance,"limitations":limitations,"diagnosis":diagnosis,"protocol_sha256":phash,
        "validation_start":folds[0]["validation_start"],"validation_end":folds[-1]["validation_end"],
        "completed_at":datetime.now(timezone.utc).isoformat()}
    csv(output/"candidate_scores.csv",all_rows); csv(output/"recent_candidate_scores.csv",all_recent)
    csv(output/"validation_summary.csv",[flat_metrics(r) for r in comparisons])
    csv(output/"validation_folds.csv",[flat_metrics(r) for r in fold_comparisons])
    write_json(output/"summary.json",summary); write_json(output/"acceptance.json",acceptance)
    report(output/"report.html",summary,results)
    return summary


def main(root):
    parser=argparse.ArgumentParser(description="Early Winter v0.4 unchanged-score risk-control iteration")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    output=(args.output or root/"runs"/f"stage4-{datetime.now():%Y%m%d-%H%M%S}").resolve()
    if output.exists(): parser.error(f"Output already exists: {output}")
    output.mkdir(parents=True)
    try:
        with patch("socket.socket.connect",side_effect=RuntimeError("Training is offline")),patch("socket.create_connection",side_effect=RuntimeError("Training is offline")):
            execute(root,output)
        print(f"PASS {output/'report.html'}",flush=True)
        return 0
    except Exception as exc:
        write_json(output/"failure.json",{"error_type":type(exc).__name__,"error":str(exc)})
        raise
