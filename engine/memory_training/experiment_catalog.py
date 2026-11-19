"""Read-only, bounded views of saved Early Winter experiment evidence.

This module never executes a backtest, edits an archive, or infers that a memory
caused a trade. Historical references are distinguished from later annotations.
"""
from __future__ import annotations

import csv
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re


MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TABLE_ROWS = 500
MAX_EXPERIMENTS = 200
TABLE_COLUMNS = {
    "holdings": ("date", "code", "side", "quantity", "close", "w", "value", "phase", "fold_id", "candidate_id"),
    "fills": ("date", "code", "quantity", "price", "signed_notional", "cost", "action", "side", "reason", "signal_date", "signal_candidate_id", "candidate_id", "time_et"),
    "decisions": ("date", "nav", "cash", "actual_gross", "drawdown", "multiplier", "reason", "target_gross", "scheduled_review", "phase", "fold_id", "candidate_id", "training_cutoff", "combination_score"),
}


def _finite(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期必須使用 YYYY-MM-DD。")
    date.fromisoformat(value)
    return value


class ExperimentCatalog:
    """Expose only discovered account directories under runs/research_history.

    IDs are relative POSIX paths, not filesystem input. Discovery deliberately
    excludes the large training grids. File contents are cached by mtime/size.
    All advertised performance in ``metrics`` covers the full saved curve;
    saved validation-only metrics are returned separately as reported_metrics.
    """

    def __init__(self, root):
        self.root = Path(root).resolve()
        self._cache = {}

    def _safe(self, path):
        resolved = Path(path).resolve()
        try:
            relative = resolved.relative_to(self.root)
        except ValueError:
            raise ValueError("實驗檔案不能位於專案範圍之外。") from None
        if not relative.parts or relative.parts[0] not in ("runs", "research_history"):
            raise ValueError("只接受已保存的 runs 或 research_history 實驗。")
        return resolved

    def _read(self, path, kind):
        path = self._safe(path)
        if not path.is_file():
            return None
        stat = path.stat()
        if stat.st_size > MAX_FILE_BYTES:
            raise ValueError("實驗檔案過大，無法在此檢閱器載入。")
        key = (str(path), kind, stat.st_mtime_ns, stat.st_size)
        if key not in self._cache:
            # Cache only the latest version of any given file.
            for old in list(self._cache):
                if old[:2] == key[:2]:
                    del self._cache[old]
            with path.open(encoding="utf-8-sig", newline="") as handle:
                value = list(csv.DictReader(handle)) if kind == "csv" else json.load(handle)
            self._cache[key] = _clean(value)
        return self._cache[key]

    def _discover(self):
        patterns = (
            "runs/*/curve.csv", "runs/*/*/curve.csv",
            "runs/*/candidates/*/primary/curve.csv",
            "runs/*/evaluations/candidates/*/primary/curve.csv",
            "research_history/*/candidates/*/primary/curve.csv",
            "research_history/*/evaluations/candidates/*/primary/curve.csv",
        )
        entries = {}
        for pattern in patterns:
            for curve in sorted(self.root.glob(pattern)):
                try:
                    safe = self._safe(curve)
                except ValueError:
                    continue
                if safe.is_file():
                    account = curve.parent
                    ident = account.relative_to(self.root).as_posix()
                    entries[ident] = account
        if len(entries) > MAX_EXPERIMENTS:
            raise ValueError("可檢閱實驗超過上限；請縮小此工作區的結果集合。")
        return entries

    def _lookup(self, ident):
        if not isinstance(ident, str) or ident not in self._discover():
            raise ValueError("找不到這個已保存的實驗。")
        return self._safe(self.root / ident)

    def _curve(self, account):
        raw = self._read(account / "curve.csv", "csv") or []
        points, peak, peak_date, previous = [], None, None, None
        for item in raw:
            day = _date(item.get("date"))
            if previous is not None and day <= previous:
                raise ValueError("淨值日期必須唯一且按時間遞增。")
            equity = _finite(item.get("equity", item.get("nav")))
            if equity is None or equity <= 0:
                raise ValueError("淨值包含缺失、非有限或非正數值。")
            if peak is None or equity >= peak:
                peak, peak_date = equity, day
            points.append({
                "date": day, "equity": equity, "drawdown": equity / peak - 1,
                "peak_equity": peak, "peak_date": peak_date,
                "cash": _finite(item.get("cash")),
                "gross_exp": _finite(item.get("gross_exp", item.get("actual_gross"))),
                "cost": _finite(item.get("cost")),
                "phase": item.get("phase", ""),
                "candidate_id": item.get("candidate_id", ""),
            })
            previous = day
        return points

    def _state(self, account):
        current = account
        while current != self.root:
            state_path = current / "research_state.json"
            if state_path.is_file():
                state = self._read(state_path, "json")
                if isinstance(state, dict):
                    return state, state_path.relative_to(self.root).as_posix()
            current = current.parent
        return {}, None

    def _lineage(self, account):
        state, state_path = self._state(account)
        if not state:
            return [], [], None
        candidate_id = account.parent.name if account.name == "primary" else account.name
        provenance, evidence, match = [], [], None
        arms = state.get("arms", {})
        if not isinstance(arms, dict):
            return [], [], None
        for arm, data in arms.items():
            if not isinstance(data, dict):
                continue
            rounds = data.get("rounds", [])
            for round_index, rnd in enumerate(rounds):
                for record_index, record in enumerate(rnd.get("records", [])):
                    if record.get("candidate_id") != candidate_id:
                        continue
                    match = record
                    cited = set(record.get("proposal", {}).get("memory_ids", []))
                    for memory_index, memory in enumerate(rnd.get("memories", [])):
                        memory_id = memory.get("memory_id")
                        provenance.append({
                            "source_kind": "historical_research", "memory_id": memory_id,
                            "label": "研究記憶 " + str(memory_id or memory.get("note_id", ""))[:12],
                            "raw": memory.get("raw", ""), "card": memory.get("draft", {}),
                            "source_path": state_path,
                            "locator": f"arms.{arm}.rounds[{round_index}].memories[{memory_index}]",
                            "reference_type": "used_in" if memory_id in cited else "available_not_cited",
                            "scope": "candidate_research_context_not_per_trade_cause",
                            "candidate_id": candidate_id, "round": rnd.get("number"), "arm": arm,
                            "snapshot_at": rnd.get("snapshot_at"), "approved": False,
                        })
                    generated = []
                    for field in ("outcome_import", "event_import"):
                        generated.extend(x.get("event_id") for x in record.get(field, {}).get("events", []))
                    feedback_memories = []
                    for later in rounds[round_index + 1:]:
                        for memory in later.get("memories", []):
                            if memory.get("memory_id") in generated:
                                feedback_memories.append({
                                    "memory_id": memory.get("memory_id"), "raw": memory.get("raw", ""),
                                    "card": memory.get("draft", {}), "round": later.get("number"),
                                    "reference_type": "experiment_feedback",
                                })
                    evidence.append({
                        "reference_type": "experiment_outcome", "candidate_id": candidate_id,
                        "status": record.get("status"), "assessment": record.get("assessment", {}),
                        "generated_memory_ids": generated, "feedback_memories": feedback_memories,
                        "parent_candidate_id": record.get("parent_candidate_id"),
                        "hypothesis": record.get("proposal", {}).get("hypothesis", ""),
                        "source_path": state_path,
                        "locator": f"arms.{arm}.rounds[{round_index}].records[{record_index}]",
                    })
        return provenance, evidence, match

    def _version(self, account, points, record):
        candidates = sorted({p["candidate_id"] for p in points if p.get("candidate_id")})
        current = account
        protocol, protocol_path, summary = {}, None, {}
        while current != self.root:
            path = current / "protocol.json"
            if path.is_file():
                protocol_path = self._safe(path)
                protocol = self._read(path, "json") or {}
                summary = self._read(current / "summary.json", "json") or {}
                break
            current = current.parent
        evaluation = (record or {}).get("evaluation", {})
        return {
            "artifact_id": account.relative_to(self.root).as_posix(),
            "version": summary.get("version", protocol.get("version")),
            "candidate_ids": candidates,
            "protocol_sha256": hashlib.sha256(protocol_path.read_bytes()).hexdigest() if protocol_path else None,
            "strategy_signature": evaluation.get("strategy_signature"),
            "fingerprint": evaluation.get("fingerprint"),
            "parameters": evaluation.get("parameters"),
            "strategy": evaluation.get("strategy"),
            "source": "saved_artifacts", "is_current_code_version": False,
        }

    def detail(self, ident):
        account = self._lookup(ident)
        points = self._curve(account)
        if not points:
            raise ValueError("此實驗沒有可用的淨值紀錄。")
        provenance, evidence, record = self._lineage(account)
        reported = self._read(account / "validation_metrics.json", "json") or {}
        if not reported and record:
            reported = record.get("evaluation", {}).get("metrics", {})
        available = {name: (account / (name + ".csv")).is_file() for name in TABLE_COLUMNS}
        # Validation metrics have a different initial equity from a full account
        # replay; keep them explicitly separate to prevent accidental comparison.
        metrics = {"total_return": points[-1]["equity"] / points[0]["equity"] - 1,
                   "max_drawdown": min(p["drawdown"] for p in points),
                   "initial_equity": points[0]["equity"], "ending_equity": points[-1]["equity"],
                   "sessions": len(points),
                   "total_costs": sum(p["cost"] or 0 for p in points)}
        label = " / ".join(Path(ident).parts[1:])
        return _clean({
            "id": ident, "label": label, "strategy": account.name,
            "period_start": points[0]["date"], "period_end": points[-1]["date"],
            "metrics": metrics, "metrics_scope": "full_saved_curve", "reported_metrics": reported,
            "reported_metrics_scope": "saved_validation_period",
            "curve": points, "available": available, "has_holdings": available["holdings"],
            "has_decisions": available["decisions"],
            "strategy_version": self._version(account, points, record),
            "provenance": provenance, "evidence": evidence,
            "provenance_status": "recorded" if provenance else "not_recorded",
            "notes": ["圖表與主要指標涵蓋完整保存曲線；驗證期績效另列。",
                      "收盤決策用於後續交易日，不能直接視為當日損益原因。",
                      "歷史研究記憶描述生成候選時的依據，不代表每筆交易的原因或當時已知資訊。"],
        })

    def list_experiments(self):
        result = []
        for ident in sorted(self._discover()):
            detail = self.detail(ident)
            result.append({key: detail[key] for key in (
                "id", "label", "strategy", "period_start", "period_end", "metrics", "metrics_scope",
                "has_holdings", "has_decisions", "provenance_status")})
        return result

    def inspect(self, ident, start, end):
        start, end = _date(start), _date(end)
        if start > end:
            raise ValueError("開始日期不能晚於結束日期。")
        detail = self.detail(ident)
        points = [p for p in detail["curve"] if start <= p["date"] <= end]
        if not points:
            raise ValueError("選定日期沒有交易紀錄。")
        account = self._lookup(ident)
        previous = next((p for p in reversed(detail["curve"]) if p["date"] < points[0]["date"]), points[0])
        worst = min(points, key=lambda p: p["drawdown"])
        tables, counts, truncated, signal_dates = {}, {}, {}, set()
        for name, columns in TABLE_COLUMNS.items():
            raw = self._read(account / (name + ".csv"), "csv") or []
            selected = [row for row in raw if start <= row.get("date", "") <= end]
            counts[name] = len(selected)
            truncated[name] = len(selected) > MAX_TABLE_ROWS
            tables[name] = [{key: row[key] for key in columns if key in row} for row in selected[:MAX_TABLE_ROWS]]
            if name == "fills":
                signal_dates.update(row.get("signal_date") for row in selected if row.get("signal_date"))
        # Decisions on a fill's signal date may be outside the selected interval.
        # Return them separately, keeping temporal attribution explicit.
        preceding_decisions = []
        for row in self._read(account / "decisions.csv", "csv") or []:
            if row.get("date") in signal_dates and not start <= row["date"] <= end:
                preceding_decisions.append({key: row[key] for key in TABLE_COLUMNS["decisions"] if key in row})
        notes = list(detail["notes"])
        for name, available in detail["available"].items():
            if not available:
                notes.append({"holdings": "持倉", "fills": "成交", "decisions": "決策"}[name] + "明細未包含在此封存檔案，無法補推。")
        return _clean({
            "id": ident, "interval": {"requested_start": start, "requested_end": end,
                "start": points[0]["date"], "end": points[-1]["date"], "sessions": len(points),
                "initial_equity_date": previous["date"], "initial_equity": previous["equity"],
                "ending_equity": points[-1]["equity"],
                "total_return": points[-1]["equity"] / previous["equity"] - 1},
            "drawdown": {"minimum": worst["drawdown"], "peak_date": worst["peak_date"],
                "trough_date": worst["date"], "peak_equity": worst["peak_equity"],
                "trough_equity": worst["equity"], "basis": "historical_peak_in_full_saved_curve"},
            **tables, "table_counts": counts, "table_truncated": truncated,
            "preceding_signal_decisions": preceding_decisions,
            "available": detail["available"], "curve": points,
            "interval_candidate_ids": sorted({p["candidate_id"] for p in points if p.get("candidate_id")}),
            "strategy_version": detail["strategy_version"], "provenance": detail["provenance"],
            "provenance_status": detail["provenance_status"], "evidence": detail["evidence"],
            "notes": notes,
        })
