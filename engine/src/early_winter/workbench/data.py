"""Read historical research artifacts without changing their frozen contents.

Only direct experiment directories under runs/ and research_history/ are
catalogued. Historical absolute artifact paths are evidence, never read targets.
"""
from __future__ import annotations

import json
import math
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import pandas as pd


DEFAULT_EXPERIMENT = "runs/stage4-diagnosed-20261025"
RETROSPECTIVE_LIMIT = "這些資料是已看過歷史行情上的研究結果，不是未見資料或實盤績效證明。"
CASE_LABELS = {
    "primary": "v0.4 主方案", "fixed_half": "固定半倉", "baseline": "原策略",
    "incumbent": "v0.4 逐段政策", "initial-h006": "初始 h006",
    "always_half": "固定 ×0.5", "always_one": "固定 ×1", "always_zero": "固定 ×0",
    "rules": "人工規則", "manual_rules": "人工規則", "walk_forward": "逐段選參",
}
RUN_LABELS = {
    "stage4-diagnosed-20261025": "v0.4 · 研究基準",
    "stage3-user-score-20261025": "v0.3 · 加權評分",
    "stage2-first": "v0.2 · 逐段學習",
    "stage1-acceptance": "v0.1 · 基準驗收",
    "factor-session-20261028": "因子研究 · 兩輪實驗",
    "codex-session-20261028": "記憶研究 · 兩輪實驗",
    "research-loop-v1": "研究循環 · 離線驗收",
    "memory-events-v1": "記憶事件 · 抽取驗收",
    "v0.4": "v0.4 · 整合驗證",
}
METRICS = (
    "total_return", "sharpe", "max_drawdown", "max_underwater_sessions",
    "cagr", "total_costs", "total_turnover", "average_close_gross", "sessions",
    "initial_equity", "ending_equity", "score", "fill_rows", "action_switches",
)
TABLES = {"curve", "fills", "decisions", "holdings", "completion", "targets"}


class ArtifactError(ValueError):
    """A selected artifact is missing, malformed, or outside the repository."""


def _root(root: str | Path) -> Path:
    return Path(root).resolve()


def _safe_path(root: Path, relative: str | Path) -> Path:
    value = str(relative).replace("\\", "/")
    parts = PurePosixPath(value).parts
    if not parts or value.startswith("/") or ":" in value or ".." in parts:
        raise ArtifactError("資料路徑無效。")
    target = (root / value).resolve()
    if not target.is_relative_to(root):
        raise ArtifactError("資料路徑超出專案。")
    return target


def _experiment_dir(root: Path, experiment_id: str) -> Path:
    if not isinstance(experiment_id, str):
        raise ArtifactError("實驗識別碼無效。")
    parts = PurePosixPath(experiment_id.replace("\\", "/")).parts
    if len(parts) != 2 or parts[0] not in {"runs", "research_history"}:
        raise ArtifactError("請選擇 runs 或 research_history 中的一個實驗。")
    directory = _safe_path(root, experiment_id)
    if not directory.is_dir():
        raise ArtifactError("找不到這個實驗。請重新整理實驗清單。")
    return directory


def _json(path: Path, *, optional: bool = False) -> dict[str, Any]:
    if optional and not path.is_file():
        return {}
    try:
        if path.stat().st_size > 20_000_000:
            raise ArtifactError("JSON 檔案超過讀取上限。")
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ArtifactError(f"無法讀取 {path.name}，請檢查檔案內容。") from None
    if not isinstance(value, dict):
        raise ArtifactError(f"{path.name} 應為 JSON 物件。")
    return value


def _finite(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _mapping(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise ArtifactError(f"實驗資料欄位 {field} 應為 JSON 物件。")
    return value


def _sequence(value: Any, field: str) -> list:
    if not isinstance(value, list):
        raise ArtifactError(f"實驗資料欄位 {field} 應為 JSON 陣列。")
    return value


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 180:
        raise ArtifactError("方案識別碼無效。")
    if any(c in value for c in ("/", "\\", ":")) or value in {".", ".."}:
        raise ArtifactError("方案識別碼無效。")
    return value


def _case(case_id: str, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    case_id = _identifier(case_id)
    label = values.get("label") or CASE_LABELS.get(case_id, case_id)
    result = {"id": case_id, "case": case_id, "label": str(label)}
    result.update({key: _finite(values.get(key)) for key in METRICS})
    if result["total_costs"] is None:
        result["total_costs"] = _finite(values.get("costs"))
    if result["total_turnover"] is None:
        result["total_turnover"] = _finite(values.get("turnover"))
    result.update({"start": values.get("evaluation_start") or values.get("start"),
                   "end": values.get("evaluation_end") or values.get("end"),
                   "action_counts": values.get("action_counts", {}),
                   "status": values.get("status", ""), **extra})
    return result


def _case_table(root: Path, experiment_id: str, case_id: str, table: str) -> Path | None:
    directory = _experiment_dir(root, experiment_id)
    case_id = _identifier(case_id)
    if table not in TABLES:
        raise ArtifactError("不支援這種表格。")
    # Exported research evidence and new local research runs use these locations.
    # Never follow artifact_dir fields containing an old machine's absolute path.
    candidates = [directory / case_id / f"{table}.csv",
                  directory / "candidates" / case_id / "primary" / f"{table}.csv",
                  directory / "evaluations" / "candidates" / case_id / "primary" / f"{table}.csv"]
    for path in candidates:
        resolved = _safe_path(root, path.relative_to(root))
        if resolved.is_file():
            return resolved
    return None


def _load_experiment(root: str | Path, experiment_id: str) -> dict[str, Any]:
    """Normalize stage 1–4 and memory/factor-loop artifacts into one UI schema."""
    root = _root(root)
    directory = _experiment_dir(root, experiment_id)
    summary_path = _safe_path(root, directory.relative_to(root) / "summary.json")
    state_path = _safe_path(root, directory.relative_to(root) / "research_state.json")
    acceptance_path = _safe_path(root, directory.relative_to(root) / "acceptance.json")
    summary = _json(summary_path, optional=True)
    state = _json(state_path, optional=True)
    acceptance = _json(acceptance_path, optional=True)
    kind = "研究循環" if state else "歷史回測" if directory.parent.name == "runs" else "驗收紀錄"
    source_path = state_path if state else summary_path if summary else acceptance_path
    source = source_path.relative_to(root).as_posix()
    cases: list[dict[str, Any]] = []
    rounds: list[dict[str, Any]] = []
    warnings: list[str] = []
    start = summary.get("validation_start")
    end = summary.get("validation_end")
    for row in _sequence(summary.get("comparison", []), "comparison"):
        row = _mapping(row, "comparison[]")
        if row.get("case"):
            cases.append(_case(row["case"], row))
    if state:
        initial = _mapping(state.get("initial", {}), "initial")
        start = initial.get("validation_start") or start
        end = initial.get("validation_end") or end
        if isinstance(initial.get("metrics"), dict):
            cases.append(_case(initial.get("candidate_id", "initial-h006"), initial["metrics"],
                               label="初始 h006", status="initial", parameters=initial.get("parameters", {})))
        for name, metrics in _mapping(state.get("baselines", {}), "baselines").items():
            cases.append(_case(name, _mapping(metrics, f"baselines.{name}"), status="baseline"))
        for arm_name, arm in _mapping(state.get("arms", {}), "arms").items():
            arm = _mapping(arm, f"arms.{arm_name}")
            for round_value in _sequence(arm.get("rounds", []), f"arms.{arm_name}.rounds"):
                round_value = _mapping(round_value, "rounds[]")
                number = round_value.get("number")
                for record in _sequence(round_value.get("records", []), "round.records"):
                    record = _mapping(record, "records[]")
                    evaluation = _mapping(record.get("evaluation", {}), "record.evaluation")
                    candidate_id = record.get("candidate_id") or evaluation.get("candidate_id")
                    if not candidate_id:
                        continue
                    proposal = _mapping(record.get("proposal", {}), "record.proposal")
                    assessment = _mapping(record.get("assessment", {}), "record.assessment")
                    arm_label = {"distilled": "蒸餾記憶", "raw": "原文記憶", "none": "無記憶"}.get(arm_name, arm_name)
                    row = _case(candidate_id, _mapping(evaluation.get("metrics", {}), "evaluation.metrics"),
                                label=f"{arm_label} · 第 {number} 輪 {candidate_id.rsplit('-', 1)[-1]}",
                                status=record.get("status", ""), arm=arm_name, round=number,
                                eligible=assessment.get("eligible"),
                                hypothesis=proposal.get("hypothesis", ""),
                                parameters=evaluation.get("parameters", {}))
                    cases.append(row)
                    rounds.append({"arm": arm_name, "round": number, "candidate_id": candidate_id,
                                   "status": record.get("status", ""), "eligible": assessment.get("eligible"),
                                   "hypothesis": proposal.get("hypothesis", ""),
                                   "expected_effect": proposal.get("expected_effect", ""),
                                   "failure_conditions": proposal.get("failure_conditions", ""),
                                   "checks": assessment.get("checks", {}),
                                   "delta": assessment.get("delta", {}),
                                   "completed_at": round_value.get("completed_at")})
    if not cases and directory.parent.name == "runs":
        # Stage 1 keeps one summary per directly nested case; no recursive scan.
        for child in sorted(directory.iterdir()):
            if child.is_dir() and (child / "summary.json").is_file():
                path = _safe_path(root, child.relative_to(root) / "summary.json")
                cases.append(_case(child.name, _json(path)))
    unique: dict[str, dict[str, Any]] = {}
    for case in cases:
        case["curve_available"] = _case_table(root, experiment_id, case["id"], "curve") is not None
        unique[case["id"]] = case
    cases = list(unique.values())
    if not start:
        start = next((c["start"] for c in cases if c.get("start")), None)
    if not end:
        end = next((c["end"] for c in cases if c.get("end")), None)
    if cases and not any(c["curve_available"] for c in cases):
        warnings.append("此實驗只保存摘要；目前沒有可繪圖的資金曲線。")
    if not cases:
        warnings.append("此紀錄未包含可比較的策略績效。")
    limitations = summary.get("limitations", [])
    if not isinstance(limitations, list):
        limitations = [str(limitations)]
    limitations = [RETROSPECTIVE_LIMIT, *[str(v) for v in limitations]]
    folds = summary.get("fold_comparison", [])
    if isinstance(folds, list) and any(isinstance(r, dict) and abs(_finite(r.get("sharpe")) or 0) > 20 for r in folds):
        warnings.append("部分短期分段有極端 Sharpe，請連同現金曝險與原始收益解讀，避免只看綜合分數。")
    api = _mapping(state.get("api_summary", {}), "api_summary")
    # Only public usage fields enter the UI/context; old local machine paths do not.
    api_summary = {key: api.get(key) for key in (
        "model", "mode", "calls_completed", "calls_failed", "calls_reserved", "max_calls",
        "cost_usd", "observed_cost_usd", "prompt_tokens", "completion_tokens") if key in api}
    return {"id": experiment_id.replace("\\", "/"), "label": RUN_LABELS.get(directory.name, directory.name),
            "kind": kind, "start": start, "end": end, "cases": cases, "case_count": len(cases),
            "fold_comparison": folds if isinstance(folds, list) else [], "rounds": rounds,
            "limitations": list(dict.fromkeys(limitations)), "api_summary": api_summary,
            "source": source, "summary_path": source, "warnings": warnings,
            "version": summary.get("version"), "status": state.get("status", ""),
            "passed": acceptance.get("passed"), "checks": summary.get("checks", {}),
            "scoring": summary.get("scoring", {}), "acceptance": {k: acceptance.get(k) for k in (
                "passed", "rounds", "model_proposals", "real_engine_candidates", "tests") if k in acceptance},
            "created_at": state.get("created_at") or summary.get("completed_at") or summary.get("generated_at")}


def load_experiment(root: str | Path, experiment_id: str) -> dict[str, Any]:
    """Expose schema problems as user-readable artifact errors, not tracebacks."""
    try:
        return _load_experiment(root, experiment_id)
    except ArtifactError:
        raise
    except (TypeError, AttributeError, KeyError):
        raise ArtifactError("實驗資料結構不完整，請檢查摘要與研究紀錄欄位。") from None


def list_experiments(root: str | Path) -> list[dict[str, Any]]:
    """Discover only run roots, retaining damaged entries with a visible error."""
    root = _root(root)
    entries = []
    for parent_name in ("runs", "research_history"):
        parent = _safe_path(root, parent_name)
        if not parent.is_dir():
            continue
        for directory in sorted(parent.iterdir()):
            if not directory.is_dir():
                continue
            if not any((directory / filename).is_file() for filename in
                       ("summary.json", "research_state.json", "acceptance.json")):
                continue
            experiment_id = f"{parent_name}/{directory.name}"
            try:
                experiment = load_experiment(root, experiment_id)
                entry = {key: experiment[key] for key in
                         ("id", "label", "kind", "start", "end", "case_count", "source", "created_at")}
                entry["errors"] = []
            except (ArtifactError, TypeError, AttributeError) as error:
                entry = {"id": experiment_id, "label": RUN_LABELS.get(directory.name, directory.name),
                         "kind": "讀取失敗", "start": None, "end": None, "case_count": 0,
                         "source": experiment_id, "created_at": None,
                         "errors": [str(error) if isinstance(error, ArtifactError) else "實驗資料結構不完整。"]}
            entries.append(entry)
    return sorted(entries, key=lambda e: (e["id"] != DEFAULT_EXPERIMENT, e["id"].startswith("research_history/"), e["id"]))


def load_table(root: str | Path, experiment_id: str, case_id: str, table: str = "fills") -> pd.DataFrame:
    root = _root(root)
    experiment = load_experiment(root, experiment_id)
    if case_id not in {c["id"] for c in experiment["cases"]}:
        raise ArtifactError("這個實驗沒有指定的方案。")
    path = _case_table(root, experiment_id, case_id, table)
    if path is None:
        return pd.DataFrame()
    if path.stat().st_size > 50_000_000:
        raise ArtifactError("表格超過 50 MB，請使用原始檔案檢視。")
    try:
        frame = pd.read_csv(path, encoding="utf-8-sig")
        for column in ("date", "signal_date"):
            if column in frame:
                frame[column] = pd.to_datetime(frame[column], errors="raise")
        return frame
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except (OSError, ValueError, UnicodeError, pd.errors.ParserError):
        raise ArtifactError(f"{table}.csv 的資料格式無效。") from None


def load_curve(root: str | Path, experiment_id: str, case_id: str) -> pd.DataFrame:
    frame = load_table(root, experiment_id, case_id, "curve")
    if frame.empty:
        return frame
    if not {"date", "equity"}.issubset(frame):
        raise ArtifactError("曲線需要 date 與 equity 欄位。")
    if frame["date"].duplicated().any():
        raise ArtifactError("曲線存在重複日期。")
    try:
        frame["equity"] = pd.to_numeric(frame["equity"], errors="raise")
    except (ValueError, TypeError):
        raise ArtifactError("曲線淨值不是有效數字。") from None
    if not frame["equity"].map(lambda v: math.isfinite(v) and v > 0).all():
        raise ArtifactError("曲線淨值必須是有限正數。")
    return frame.sort_values("date", ignore_index=True)


def build_context(root: str | Path, experiment_id: str, case_ids: Iterable[str] | None = None,
                  max_chars: int = 18000) -> str:
    """Bounded, valid JSON containing selected evidence, never raw chat/key settings."""
    if max_chars < 1000:
        raise ValueError("max_chars must be at least 1000")
    experiment = load_experiment(root, experiment_id)
    selected = set(case_ids) if case_ids is not None else {c["id"] for c in experiment["cases"]}
    unknown = selected - {c["id"] for c in experiment["cases"]}
    if unknown:
        raise ArtifactError("所選方案不屬於這個實驗。")
    cases = [{key: value for key, value in case.items() if key in {"id", "label", "status", "eligible", "round", *METRICS}}
             for case in experiment["cases"] if case["id"] in selected]
    value = {"experiment_id": experiment["id"], "label": experiment["label"], "source": experiment["source"],
             "period": {"start": experiment["start"], "end": experiment["end"]},
             "evidence_status": RETROSPECTIVE_LIMIT, "cases": cases,
             "limitations": experiment["limitations"][:6], "warnings": experiment["warnings"],
             "research_rounds": [r for r in experiment["rounds"] if r["candidate_id"] in selected],
             "api_summary": experiment["api_summary"],
             "interpretation": "收益與回撤是比例值；總收益不是年化收益。不同組的綜合分數不能直接比較。缺少曲線時不能推測逐日持倉。"}
    def encode():
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    encoded = encode()
    if len(encoded) > max_chars:
        value["research_rounds"] = [{k: row.get(k) for k in ("arm", "round", "candidate_id", "status", "eligible")}
                                    for row in value["research_rounds"]]
        value["context_truncated"] = True
        encoded = encode()
    if len(encoded) > max_chars:
        value["limitations"] = [RETROSPECTIVE_LIMIT]
        encoded = encode()
    while len(encoded) > max_chars and value["research_rounds"]:
        value["research_rounds"].pop()
        encoded = encode()
    while len(encoded) > max_chars and value["cases"]:
        value["cases"].pop()
        value["context_truncated"] = True
        encoded = encode()
    if len(encoded) > max_chars:
        raise ArtifactError("實驗摘要超過上下文上限。")
    return encoded
