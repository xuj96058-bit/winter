"""Extract reproducible observations from saved backtests; no model calls.

All returns are already net of recorded costs. Close-T policy decisions are
context for the next session, never an explanation of the loss on day T.
"""
from __future__ import annotations

from collections import Counter
import csv
from datetime import date, datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re


EXTRACTOR_VERSION = "1.0"
SCHEMA_VERSION = 1


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _date(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{label}: expected YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def _number(value, label, positive=False):
    if isinstance(value, bool):
        raise ValueError(f"{label}: Boolean is not a number")
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise ValueError(f"{label}: missing or invalid number") from None
    if not math.isfinite(number) or (positive and number <= 0):
        raise ValueError(f"{label}: expected {'positive ' if positive else ''}finite number")
    return number


def _read(path, role, sources):
    data = path.read_bytes()
    sources.append({"role": role, "sha256": hashlib.sha256(data).hexdigest()})
    return data.decode("utf-8-sig")


def _read_json(path, role, sources):
    def reject_constant(value):
        raise ValueError(f"{role}: non-finite JSON number {value}")
    obj = json.loads(_read(path, role, sources), parse_constant=reject_constant)
    if not isinstance(obj, dict):
        raise ValueError(f"{role}: expected JSON object")
    return obj


def _read_csv(path, role, sources, required):
    reader = csv.DictReader(io.StringIO(_read(path, role, sources), newline=""))
    if (not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames))
            or not set(required).issubset(reader.fieldnames)):
        raise ValueError(f"{role}: missing or duplicate columns; required {required}")
    rows = list(reader)
    for index, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"{role} row {index}: malformed CSV row")
    return rows


def _curve(path, role, sources, initial_cash):
    rows = _read_csv(path, role, sources, ("date", "equity", "port_ret"))
    if not rows:
        raise ValueError(f"{role}: empty curve")
    previous_date, previous_equity = None, initial_cash
    for index, row in enumerate(rows, 2):
        label = f"{role} row {index}"
        row["date"] = _date(row["date"], label)
        if previous_date is not None and row["date"] <= previous_date:
            raise ValueError(f"{label}: dates must be unique and increasing")
        row["equity"] = _number(row["equity"], label + " equity", positive=True)
        row["port_ret"] = _number(row["port_ret"], label + " port_ret")
        for name in ("gross_exp", "cost", "agent_multiplier", "effective_gross_budget"):
            if name in row:
                row[name] = _number(row[name], label + " " + name)
                if row[name] < 0:
                    raise ValueError(f"{label}: {name} cannot be negative")
        if previous_equity is not None:
            expected = row["equity"] / previous_equity - 1
            if not math.isclose(row["port_ret"], expected, rel_tol=1e-8, abs_tol=1e-10):
                raise ValueError(f"{label}: port_ret does not match consecutive net equity")
        previous_date, previous_equity = row["date"], row["equity"]
    return rows


def find_max_drawdown(rows, initial_equity=None, initial_date=None):
    """Return matched peak/trough indices, or None when no drawdown exists.

    An initial anchor has index -1. Equal peaks select the latest peak;
    equal worst troughs retain the first. Recovery is observed only up to
    the last supplied row. Input rows must already be chronologically valid.
    """
    if not rows:
        return None
    if initial_equity is None:
        peak = _number(rows[0]["equity"], "initial equity", positive=True)
        peak_index, peak_date = 0, rows[0]["date"]
    else:
        peak = _number(initial_equity, "initial equity", positive=True)
        peak_index, peak_date = -1, initial_date
    worst = 0.0
    result = None
    for index, row in enumerate(rows):
        equity = _number(row["equity"], "equity", positive=True)
        if equity >= peak:
            peak, peak_index, peak_date = equity, index, row["date"]
        drawdown = equity / peak - 1
        if drawdown < worst:
            worst = drawdown
            result = {"peak_idx": peak_index, "trough_idx": index,
                      "peak_date": peak_date, "trough_date": row["date"],
                      "peak_equity": peak, "trough_equity": equity,
                      "max_drawdown": drawdown}
    if result is not None:
        recovery = next((row["date"] for row in rows[result["trough_idx"] + 1:]
                         if row["equity"] >= result["peak_equity"]), None)
        result.update(recovery_date=recovery, recovered=recovery is not None)
    return result


def _optional_tables(case_dir, sources, curve_dates):
    tables = {}
    for name in ("decisions", "fills", "completion"):
        path = case_dir / f"{name}.csv"
        if not path.exists():
            continue
        rows = _read_csv(path, f"{case_dir.name}/{name}.csv", sources, ("date",))
        previous_date = None
        for index, row in enumerate(rows, 2):
            label = f"{name}.csv row {index}"
            day = _date(row["date"], label)
            if day not in curve_dates:
                raise ValueError(f"{label}: date absent from curve")
            if previous_date and (day < previous_date or (name == "decisions" and day == previous_date)):
                raise ValueError(f"{label}: invalid date ordering")
            previous_date = day
            if "signal_date" in row:
                signal_day = _date(row["signal_date"], label + " signal_date")
                if signal_day > day:
                    raise ValueError(f"{label}: signal_date is after execution date")
            for field in ("actual_gross", "multiplier", "previous_multiplier", "cost", "quantity", "price"):
                if field in row:
                    row[field] = _number(row[field], label + " " + field)
        tables[name] = rows
    return tables


def _context(rows, tables, start, end):
    segment = [r for r in rows if start <= r["date"] <= end]
    exposure = [r["gross_exp"] for r in segment if "gross_exp" in r]
    decisions = [r for r in tables.get("decisions", []) if start <= r["date"] <= end]
    fills = [r for r in tables.get("fills", []) if start <= r["date"] <= end]
    completion = [r for r in tables.get("completion", []) if start <= r["date"] <= end]
    last = decisions[-1] if decisions else None
    context = {
        "decision_timing": "Close-T decisions target a later session; they do not explain day-T P&L.",
        "causal_attribution": "not_established",
        "close_decision_reason_counts": dict(sorted(Counter(r.get("reason", "") for r in decisions).items())),
        "last_close_decision": ({k: last[k] for k in ("date", "multiplier", "previous_multiplier", "reason") if k in last}
                                if last else None),
        "end_of_day_gross_exposure": ({"minimum": min(exposure), "maximum": max(exposure),
                                       "mean": sum(exposure) / len(exposure)} if exposure else None),
        "fill_count": len(fills) if "fills" in tables else None,
        "fill_signal_dates": sorted({r["signal_date"] for r in fills if "signal_date" in r}),
        "completion_status_counts": (dict(sorted(Counter(r.get("execution_status", "") for r in completion).items()))
                                     if "completion" in tables else None),
        "available_context_tables": sorted(tables),
    }
    return context


def _period(curve, start_index, end_index, anchor_equity):
    segment = curve[start_index:end_index + 1]
    if not segment:
        raise ValueError("Empty event period")
    return {"start_equity": anchor_equity, "end_equity": segment[-1]["equity"],
            "net_return": segment[-1]["equity"] / anchor_equity - 1,
            "net_pnl": segment[-1]["equity"] - anchor_equity,
            "sessions": len(segment),
            "recorded_cost": sum(r["cost"] for r in segment) if all("cost" in r for r in segment) else None}


def to_note(identity):
    """Render facts only; no inferred explanation is inserted into memory."""
    metric, interval = identity["metrics"], identity["interval"]
    title = "最大回撤觀察" if identity["event_type"] == "max_drawdown" else "單日虧損觀察"
    lines = [f"【回測研究事件 · {title} · 原因尚未驗證】",
             f"策略：{identity['case']}；驗證區間：{identity['evaluation']['start']} 至 {identity['evaluation']['end']}。",
             f"事件損益區間：{interval['loss_start']} 至 {interval['end']}；起始淨值基準日期：{interval['anchor_date'] or '首日之前的初始資金'}。",
             f"起始淨值 {metric['start_equity']:.10f}；結束淨值 {metric['end_equity']:.10f}；淨報酬 {metric['net_return']:.8%}。"]
    if identity["event_type"] == "max_drawdown":
        lines.append(f"峰值日期：{metric['peak_date'] or '首日之前的初始資金'}；谷底日期：{metric['trough_date']}；最大回撤 {metric['max_drawdown']:.8%}。")
        lines.append("恢復日期：" + (metric["recovery_date"] or "截至驗證區間末仍未恢復") + "。")
    if metric["recorded_cost"] is not None:
        lines.append(f"區間記錄成本 {metric['recorded_cost']:.10f}；已包含在淨值中，不重複扣除。")
    for name, result in identity["comparisons"].items():
        lines.append(f"同期 {name} 淨報酬 {result['net_return']:.8%}；本策略相對報酬差 {result['strategy_minus_comparator_return']:.8%}。")
    exposure = identity["context"]["end_of_day_gross_exposure"]
    if exposure:
        lines.append(f"期間收盤實際總曝險平均 {exposure['mean']:.8f}（僅收盤快照，不代表全天曝險）。")
    lines.extend(["收盤後的決策用於後續交易日，不能直接用來解釋當日損益。",
                  "以上為歷史回測觀察；虧損、回撤或相對落後本身不證明決策錯誤。",
                  "失敗原因、改善方案及例外尚未確立，需另設對照實驗驗證。",
                  "本事件由完整指定驗證區間事後抽取，不能作為該歷史區間當時已知的記憶。",
                  "來源指紋：" + "; ".join(f"{s['role']}={s['sha256']}" for s in identity["sources"])])
    return "\n".join(lines) + "\n"


def build_events(run_dir, case="primary", worst_days=3):
    """Extract validation-only events, using identical dates for comparators.

    Required: summary.json with validation_start/end, protocol.json, and the
    case, fixed_half and baseline curve.csv files. No implicit scope fallback.
    The full CSVs are validated, including data outside the evaluation window.
    """
    if not isinstance(case, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", case):
        raise ValueError("case must be a simple case directory name")
    if type(worst_days) is not int or not 0 <= worst_days <= 100:
        raise ValueError("worst_days must be an integer in 0..100")
    root = Path(run_dir)
    sources = []
    summary = _read_json(root / "summary.json", "summary.json", sources)
    protocol = _read_json(root / "protocol.json", "protocol.json", sources)
    start = _date(summary.get("validation_start"), "validation_start")
    end = _date(summary.get("validation_end"), "validation_end")
    now = datetime.now(timezone.utc)
    if start > end or end >= now.date().isoformat():
        raise ValueError("Evaluation must be ordered and end before the current UTC date")
    settings = protocol.get("settings", protocol.get("config", {}))
    initial_cash = settings.get("initial_cash") if isinstance(settings, dict) else None
    if initial_cash is not None:
        initial_cash = _number(initial_cash, "initial_cash", positive=True)
    curves = {name: _curve(root / name / "curve.csv", f"{name}/curve.csv", sources, initial_cash)
              for name in dict.fromkeys((case, "fixed_half", "baseline"))}
    original = curves[case]
    dates = [r["date"] for r in original]
    if start not in dates or end not in dates:
        raise ValueError("Both evaluation boundary dates must exist in the case curve")
    lo, hi = dates.index(start), dates.index(end)
    evaluation_dates = dates[lo:hi + 1]
    anchor_date = dates[lo - 1] if lo else None
    if lo == 0 and initial_cash is None:
        raise ValueError("Evaluation starts at first curve row; protocol initial_cash is required")
    evaluation = {"start": start, "end": end, "sessions": len(evaluation_dates),
                  "anchor_date": anchor_date,
                  "anchor_equity": original[lo - 1]["equity"] if lo else initial_cash}
    aligned, anchors = {}, {}
    for name, curve in curves.items():
        names_dates = [r["date"] for r in curve]
        if [d for d in names_dates if start <= d <= end] != evaluation_dates:
            raise ValueError(f"{name}: evaluation dates do not match the case curve")
        first = names_dates.index(start)
        own_anchor_date = names_dates[first - 1] if first else None
        if own_anchor_date != anchor_date:
            raise ValueError(f"{name}: prior-close anchor date does not match")
        anchors[name] = curve[first - 1]["equity"] if first else initial_cash
        if anchors[name] is None:
            raise ValueError(f"{name}: initial equity unavailable")
        aligned[name] = curve[first:first + len(evaluation_dates)]
    tables = _optional_tables(root / case, sources, set(dates))
    sources.sort(key=lambda x: x["role"])
    subject = aligned[case]
    definitions = []
    drawdown = find_max_drawdown(subject, anchors[case], anchor_date)
    if drawdown is not None:
        definitions.append(("max_drawdown", drawdown["peak_idx"] + 1, drawdown["trough_idx"], drawdown))
    losses = sorted((i for i, row in enumerate(subject) if row["port_ret"] < 0),
                    key=lambda i: (subject[i]["port_ret"], subject[i]["date"]))[:worst_days]
    definitions.extend(("worst_day", index, index, None) for index in losses)
    events = []
    created = now.isoformat()
    for kind, first, last, dd in definitions:
        before_date = subject[first - 1]["date"] if first else anchor_date
        interval = {"start": (before_date or subject[first]["date"]) if kind == "max_drawdown" else subject[first]["date"],
                    "loss_start": subject[first]["date"], "end": subject[last]["date"], "anchor_date": before_date}
        subject_anchor = subject[first - 1]["equity"] if first else anchors[case]
        metrics = _period(subject, first, last, subject_anchor)
        if dd is not None:
            metrics.update({key: value for key, value in dd.items() if key not in ("peak_idx", "trough_idx")})
            metrics["drawdown"] = metrics["max_drawdown"]
        comparisons = {}
        for name in ("fixed_half", "baseline"):
            curve = aligned[name]
            comparator_anchor = curve[first - 1]["equity"] if first else anchors[name]
            result = _period(curve, first, last, comparator_anchor)
            result["strategy_minus_comparator_return"] = metrics["net_return"] - result["net_return"]
            comparisons[name] = result
        identity = {"schema_version": SCHEMA_VERSION, "extractor_version": EXTRACTOR_VERSION,
                    "case": case, "strategy_version": protocol.get("version"),
                    "evaluation": evaluation, "event_type": kind, "interval": interval,
                    "metrics": metrics, "comparisons": comparisons,
                    "context": _context(subject, tables, interval["loss_start"], interval["end"]),
                    "sources": sources, "status": "observation", "hypotheses": []}
        events.append({"event_id": digest(identity), "identity": identity,
                       "created_at": created, "available_at": created, "note": to_note(identity)})
    return events
