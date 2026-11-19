"""Command-line entry point for bounded Earlywinter research experiments.

Live commands accept credentials only from OPENAI_API_KEY or a hidden terminal
prompt. No .env/config-key files are read, and no credential argument exists.
The offline demo injects deterministic actions into the real local tool loop.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import importlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]


class CLIError(ValueError):
    """An intentionally public, credential-free usage explanation."""


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse normally echoes unrecognized values, including an accidental
        # --api-key value. Never repeat the supplied command-line contents.
        self.print_usage(sys.stderr)
        self.exit(2, "參數無效；請使用 --help。憑證只接受環境變數或隱藏輸入，請勿放在命令列。\n")


def _json(path):
    def invalid(_):
        raise CLIError("JSON 不可包含 NaN 或 Infinity。")
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), parse_constant=invalid)


def _workflow():
    return importlib.import_module("early_winter.workbench.research_experiment_workflow")


def _safe_path(value):
    path = Path(value).absolute()
    if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
           for part in (path, *path.parents)):
        raise CLIError("實驗路徑不可包含符號連結或 junction。")
    return path.resolve()


def _new_directory(value):
    path = _safe_path(value)
    if path.exists():
        raise CLIError("輸出目錄已存在；請使用新的實驗名稱。")
    path.mkdir(parents=True)
    return path


def _api(args, *, default_budget=None):
    if not args.live:
        raise CLIError("此命令會調用真實 API；請明確加入 --live。")
    budget_path = args.budget_file or default_budget
    if budget_path is None:
        raise CLIError("請用 --budget-file 指向整輪共用的預算帳本。")
    if not 0 < args.max_usd <= 15:
        raise CLIError("第一版 CLI 的整輪預算上限為 US$15，可設定更低。")
    from early_winter.workbench.research_api import Budget, ResearchAPI
    # Validate/create the shared budget before requesting any credential.
    budget = Budget(_safe_path(budget_path), max_usd=args.max_usd,
                    max_requests=args.max_requests, timeout_seconds=args.budget_seconds)
    credential = os.environ.get("OPENAI_API_KEY", "").strip()
    if not credential:
        if not sys.stdin.isatty():
            raise CLIError("未設定 OPENAI_API_KEY，且目前不是互動終端；無法安全讀取憑證。")
        credential = getpass.getpass("OpenAI API key（不顯示、不寫檔）: ").strip()
    return ResearchAPI(credential, budget, model=args.model)


def _summary(value):
    """Print receipts/status, never arbitrary report text or source documents."""
    if not isinstance(value, dict):
        return {"status": "completed", "result_type": type(value).__name__}
    fields = ("version", "status", "mode", "split", "experiment_id", "snapshot_id", "case_id",
        "snapshot_dir", "output_dir", "candidate_file", "config_id", "active_config_id", "previous_config_id",
        "base_harness_id", "candidate_harness_id", "baseline_harness_id", "candidate_run", "base_run",
        "budget", "experiment_budget", "budget_file", "wall_seconds", "quality_claim", "promotion", "decision",
        "approved_for_trial", "quality_proven", "reasons", "independent_events", "paired_runs",
        "mean_score_gain", "confidence_interval", "cost_ratio", "cost_scope", "reflection_error",
        "experience_id", "report_file", "evaluation_dir", "rollout_count", "stage_count", "limitations")
    return {key: value[key] for key in fields if key in value}


def _snapshot(args):
    from early_winter.workbench.research_experiment_store import create_snapshot
    selected = [*args.source_id, *args.source_ids]
    # create_snapshot needs .path, not an initialized KnowledgeStore. Opening an
    # existing source via KnowledgeStore here could migrate the original DB.
    knowledge = SimpleNamespace(path=_safe_path(args.knowledge))
    manifest = create_snapshot(_safe_path(args.out), knowledge, selected,
        news_db_path=_safe_path(args.news) if args.news else None, as_of=args.as_of,
        case_id=args.case_id, objective=args.objective)
    return {"status": "snapshot_created", **_summary(manifest)}


def _optimize(args):
    from early_winter.workbench.research_harness2 import run_experiment
    from early_winter.workbench.research_experiment_store import load_manifest
    snapshot = _safe_path(args.snapshot)
    load_manifest(snapshot)  # Reject stale data before obtaining credentials.
    output = _safe_path(args.out)
    if output.exists():
        raise CLIError("輸出目錄已存在；請使用新的實驗名稱。")
    api = _api(args)
    report = run_experiment(snapshot, output, api=api,
        base_config=_safe_path(args.base_config) if args.base_config else None, library_root=args.library,
        use_library=not args.no_library, split="development", event_id=args.event_id,
        max_steps=args.max_steps, timeout_seconds=args.timeout_seconds, reflect=not args.no_reflect)
    if args.registry:
        _workflow().register_candidate(args.registry, output / "candidate.json",
            experiment_report=output / "experiment.json", snapshot_dirs=[str(snapshot)])
    return {**report, "output_dir": str(output), "candidate_file": str(output / "candidate.json"),
            "budget_file": str(_safe_path(args.budget_file))}


def _evaluate(args):
    cases = _json(args.cases)
    if not isinstance(cases, list) or not cases or any(not isinstance(case, dict) for case in cases):
        raise CLIError("cases JSON 必須是非空的案例物件陣列。")
    if any(case.get("split") != "heldout" for case in cases):
        raise CLIError("evaluate 只接受 split=heldout 的獨立案例。")
    from early_winter.workbench.research_experiment_store import load_manifest
    for case in cases:
        if not case.get("event_id") or not case.get("snapshot_dir"):
            raise CLIError("每個案例必須有 snapshot_dir 與 event_id。")
        load_manifest(case["snapshot_dir"])
    output = _safe_path(args.out)
    if output.exists():
        raise CLIError("驗收輸出目錄已存在；請使用新的名稱。")
    api = _api(args)
    # Preserve the candidate file's adjacent provenance receipt. Passing only a
    # decoded config loses the development-lineage evidence used by promotion.
    report = _workflow().evaluate_configs(cases, output, api=api,
        candidate_config=_safe_path(args.candidate),
        baseline_config=_safe_path(args.base_config) if args.base_config else None,
        repeats=args.repeats, max_steps=args.max_steps)
    return {**report, "output_dir": str(output), "budget_file": str(_safe_path(args.budget_file))}


def _report(args):
    path = _safe_path(args.path)
    if path.is_dir():
        for filename in ("demo.json", "report.json", "evaluation.json", "experiment.json"):
            if (path / filename).is_file():
                path = path / filename
                break
        else:
            raise CLIError("此目錄沒有可讀取的實驗或驗收報告。")
    value = _json(path)
    if not isinstance(value, dict):
        raise CLIError("報告格式無效。")
    return {**_summary(value), "report_file": str(path)}


def _offline_model(_provider, _model, _credential, messages, _definitions):
    """A fixed fixture policy, deliberately unaffected by candidate guidance."""
    observations = [json.loads(message["content"]) for message in messages if message.get("role") == "tool"]
    if not observations:
        return {"kind": "tool", "name": "search_knowledge", "call_id": "fixture-search",
            "arguments": {"query": "Aurora revenue cash flow capital expenditure", "limit": 3}, "usage": {}}
    evidence = observations[-1].get("evidence", [])
    if not evidence:
        raise RuntimeError("Offline fixture retrieval returned no evidence.")
    identifier = evidence[0]["id"]
    return {"kind": "tool", "name": "save_research_result", "call_id": "fixture-save",
        "arguments": {"title": "Aurora 合成資料研究示範",
            "text": "Aurora Components 是合成公司；示範資料列出收入 100 百萬、經營現金流 20 百萬與資本開支 12 百萬。"
                    f"[{identifier}]\n這是固定腳本產生的示範草稿，不能用於判斷模型研究品質。",
            "citations": [identifier], "gaps": ["沒有真實公司資料、外部共識或投資績效驗證。"]}, "usage": {}}


def _offline_submit(name, _properties, _prompt, *, system, label):
    if name == "submit_experience":
        return {"cue": "合成公司事件的離線工具接線檢查",
            "lesson": "固定腳本能在隔離資料副本中檢索並保存附引用的草稿；此經驗僅驗證接線。",
            "evidence": "base、inv1、dom1 及組合執行均有 search_knowledge 與 save_research_result 的實際紀錄。",
            "limitations": "動作由固定腳本決定；不能證明候選配置、模型品質或經驗庫有效。"}
    if name != "submit_harness":
        raise ValueError("Offline fixture does not implement this submission.")
    return {"research_guidance": "先找已授權原始材料，再列出可驗證事實與資料缺口。",
        "tool_guidance": "在本地資料中查詢公司收入、現金流與資本開支，保存實際引用。",
        "method_guidance": "核對期間與單位；資料不足時明確保留缺口。",
        "notes": "離線固定候選；階段 " + label + "。只驗證上游遞迴與本地工具接線。"}


def _demo(args):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench import research_experiment_store as snapshots
    from early_winter.workbench.research_api import Budget, ResearchAPI, write_json
    from early_winter.workbench.research_harness2 import run_experiment
    from early_winter.workbench.research_evaluation import evaluate_run, seal_suite
    output = _new_directory(args.out)
    source_root = output / "synthetic_sources"
    source_root.mkdir()
    origin = KnowledgeStore(source_root / "knowledge.sqlite3")
    text = ("SYNTHETIC FIXTURE ONLY. Aurora Components is an invented company. "
        "Aurora revenue was 100 million. Operating cash flow was 20 million. "
        "Capital expenditure was 12 million. All three figures refer to the same illustrative annual period. "
        "Aurora Components 是合成公司；示範資料列出收入 100 百萬、經營現金流 20 百萬與資本開支 12 百萬。 "
        "These values are fabricated teaching data, never real market evidence or a forecast.")
    (source_root / "aurora_fixture.txt").write_text(text, encoding="utf-8")
    source = origin.import_source("aurora_fixture.txt", text.encode("utf-8"), "Aurora 合成公司示範")
    cutoff = datetime.now(timezone.utc).isoformat()
    manifest = snapshots.create_snapshot(output / "snapshots", origin, [source["id"]],
        as_of=cutoff, case_id="aurora-demo", objective="只根據已選合成資料，核對 Aurora 的收入、現金流和資本開支；列出來源與資料缺口。")
    budget_file = _safe_path(args.budget_file) if args.budget_file else output / "budget.json"
    if args.offline:
        budget = Budget(budget_file, max_usd=args.max_usd, max_requests=args.max_requests,
                        timeout_seconds=args.budget_seconds)
        api = ResearchAPI("offline-synthetic-placeholder", budget)
        overrides = {"model_step": _offline_model, "submit": _offline_submit}
        judge = None
    else:
        api = _api(args, default_budget=budget_file)
        overrides = {}
        judge = _workflow().make_judge(api, receipt_dir=output / "judge_receipts")
    report = run_experiment(manifest["snapshot_dir"], output / "optimization", api=api,
        library_root=output / "experience_library", split="development", event_id="aurora-demo-event",
        max_steps=args.max_steps, timeout_seconds=args.timeout_seconds, **overrides)
    suite = seal_suite([{"case_id": manifest["case_id"], "event_id": "aurora-demo-event",
        "snapshot_id": manifest["snapshot_id"], "as_of": cutoff, "split": "development",
        "objective": manifest["objective"]}], suite_id="synthetic-demo-only")
    evaluations = []
    for label, key in (("baseline", "base_run"), ("candidate", "candidate_run")):
        execution = _json(Path(report[key]) / "trace.json")
        execution["split"] = "development"
        record = evaluate_run(execution, manifest=suite, judge=judge)
        evaluations.append(record)
        write_json(output / "development_review" / (label + ".json"), record)
    summary = {"version": 1, "status": report["status"], "mode": "offline_fixture" if args.offline else "live_api_synthetic_data",
        "output_dir": str(output), "split": "development", "snapshot_id": manifest["snapshot_id"],
        "candidate_file": str(output / "optimization" / "candidate.json"),
        "base_harness_id": report["base_harness_id"], "candidate_harness_id": report["candidate_harness_id"],
        "rollout_count": len(list((output / "optimization" / "rollouts").glob("*/trace.json"))),
        "stage_count": len(report.get("recursion", {}).get("stages", [])),
        "experience_id": report.get("experience_id"), "reflection_error": report.get("reflection_error"),
        "budget": api.budget.summary(), "budget_file": str(budget_file),
        "quality_claim": "synthetic_development_demo_not_evidence_of_improvement",
        "quality_proven": False, "approved_for_trial": False, "promotion": "not_requested",
        "limitations": ["合成資料、單一開發事件，不能作為獨立品質驗收。",
            "離線動作固定，僅驗證工具、隔離、遞迴及保存；真實 API 模式仍是合成資料示範。",
            "未執行市場預測、交易或投資績效驗證。"]}
    write_json(output / "demo.json", summary)
    return summary


def _live_arguments(parser):
    parser.add_argument("--live", action="store_true", help="明確啟用真實、計費 API")
    parser.add_argument("--budget-file", help="整輪優化及驗收共用的 JSON 預算帳本")
    parser.add_argument("--max-usd", type=float, default=15.0)
    parser.add_argument("--max-requests", type=int, default=100)
    parser.add_argument("--budget-seconds", "--budget-timeout", dest="budget_seconds", type=int, default=14400)
    parser.add_argument("--model", choices=["gpt-6.1-sol"], default="gpt-6.1-sol")


def parser():
    result = _Parser(description="Earlywinter Harness² 研究實驗；先執行 demo --offline。")
    commands = result.add_subparsers(dest="command", required=True)
    command = commands.add_parser("snapshot", help="建立只讀來源的隔離資料快照")
    command.add_argument("--knowledge", required=True)
    command.add_argument("--source-id", action="append", default=[])
    command.add_argument("--source-ids", nargs="*", default=[])
    command.add_argument("--news")
    command.add_argument("--as-of", required=True)
    command.add_argument("--objective", required=True)
    command.add_argument("--case-id", required=True)
    command.add_argument("--out", required=True)
    command.set_defaults(handler=_snapshot)
    command = commands.add_parser("optimize", help="只在 development 快照上執行 k=1 優化")
    command.add_argument("--snapshot", required=True)
    command.add_argument("--out", required=True)
    command.add_argument("--event-id")
    command.add_argument("--base-config")
    command.add_argument("--library")
    command.add_argument("--no-library", action="store_true")
    command.add_argument("--no-reflect", action="store_true")
    command.add_argument("--registry")
    command.add_argument("--max-steps", type=int, default=8)
    command.add_argument("--timeout-seconds", type=int, default=300)
    _live_arguments(command)
    command.set_defaults(handler=_optimize)
    command = commands.add_parser("evaluate", help="在獨立 heldout 案例上比較固定配置")
    command.add_argument("--cases", required=True)
    command.add_argument("--candidate", required=True)
    command.add_argument("--base-config")
    command.add_argument("--out", required=True)
    command.add_argument("--repeats", type=int, default=2)
    command.add_argument("--max-steps", type=int, default=8)
    _live_arguments(command)
    command.set_defaults(handler=_evaluate)
    command = commands.add_parser("report", help="只讀現有實驗／驗收摘要")
    command.add_argument("path")
    command.set_defaults(handler=_report)
    command = commands.add_parser("promote", help="驗收通過後啟用已註冊候選")
    command.add_argument("--registry", required=True)
    command.add_argument("--config-id", required=True)
    command.add_argument("--evaluation-dir", required=True)
    command.set_defaults(handler=lambda args: _workflow().promote_candidate(
        args.registry, args.config_id, evaluation_dir=args.evaluation_dir))
    command = commands.add_parser("rollback", help="回退到上一個可用配置")
    command.add_argument("--registry", required=True)
    command.set_defaults(handler=lambda args: _workflow().rollback(args.registry))
    command = commands.add_parser("demo", help="建立合成來源並執行四次研究、三個改進階段與反思")
    command.add_argument("--out", required=True)
    command.add_argument("--max-steps", type=int, default=8)
    command.add_argument("--timeout-seconds", type=int, default=300)
    _live_arguments(command)
    command.add_argument("--offline", action="store_true", help="固定腳本＋真實本地工具，零 API 調用")
    command.set_defaults(handler=_demo)
    return result


def main(argv=None):
    command_parser = parser()
    args = command_parser.parse_args(argv)
    try:
        if args.command == "demo" and args.offline == args.live:
            raise CLIError("demo 必須且只能選擇 --offline 或 --live。")
        if hasattr(args, "max_usd") and not 0 < args.max_usd <= 15:
            raise CLIError("第一版 CLI 的預算須大於零且不超過 US$15。")
        report = args.handler(args)
        print(json.dumps(_summary(report), ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    except CLIError as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as error:
        # Do not render arbitrary exception text: a provider/library may include
        # request details. Durable local receipts retain safe failure categories.
        print(json.dumps({"status": "error", "error_type": type(error).__name__,
            "message": "操作未完成；請檢查輸入、來源有效性與實驗狀態。未知遠端請求不會自動重送。"},
            ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
