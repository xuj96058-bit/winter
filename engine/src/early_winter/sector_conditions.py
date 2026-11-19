"""Evidence-bound condition checks and durable review requests.

Checks never submit orders or change a recommendation. They request research of
the current thesis version and remain pending until that version is superseded.
The same SQLite ledger owns both recommendations and these append-only receipts.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math


def _moment(value):
    if not isinstance(value, str):
        raise ValueError("condition_time_requires_timezone")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ValueError("condition_time_requires_timezone") from None
    if result.tzinfo is None:
        raise ValueError("condition_time_requires_timezone")
    return result.astimezone(timezone.utc)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def condition_schema():
    """A structured output condition; null fields remain explicit."""
    fields = {
        "id": {"type": "string", "minLength": 1, "maxLength": 80,
               "pattern": "^[a-zA-Z0-9_-]+$"},
        "role": {"type": "string", "enum": ["entry", "invalidation", "catalyst"]},
        "kind": {"type": "string", "enum": ["threshold", "event"]},
        "metric": {"type": "string", "minLength": 1, "maxLength": 120},
        "subject": {"type": "string", "minLength": 1, "maxLength": 120},
        "comparator": {"type": "string", "enum": ["gte", "lte", "eq"]},
        "threshold": {"type": ["number", "null"]},
        "expected": {"type": ["string", "null"], "maxLength": 300},
        "unit": {"type": "string", "minLength": 1, "maxLength": 40},
        "expires_at": {"type": "string", "minLength": 1, "maxLength": 64},
        "max_age_days": {"type": "integer", "minimum": 1, "maximum": 180},
        "description": {"type": "string", "minLength": 1, "maxLength": 1200},
        "on_trigger": {"type": "string", "enum": ["reconsider", "enter_probe", "enter",
                                                     "trim", "exit", "invalidate"]},
    }
    return {"type": "object", "properties": fields,
            "required": list(fields), "additionalProperties": False}


def validate_conditions(conditions, as_of, horizon_days):
    """Validate definitions before they are frozen in a recommendation."""
    from jsonschema import validate, ValidationError
    start = _moment(as_of)
    if type(horizon_days) is not int or not 1 <= horizon_days <= 180:
        raise ValueError("invalid_condition_horizon")
    if not isinstance(conditions, list) or len(conditions) > 12:
        raise ValueError("invalid_conditions")
    seen = set()
    for condition in conditions:
        try:
            validate(condition, condition_schema())
        except ValidationError:
            raise ValueError("invalid_condition_definition") from None
        if condition["id"] in seen:
            raise ValueError("duplicate_condition_id")
        seen.add(condition["id"])
        if any(not condition[key].strip() for key in ("metric", "subject", "unit", "description")):
            raise ValueError("empty_condition_field")
        if type(condition["max_age_days"]) is not int:
            raise ValueError("invalid_condition_max_age")
        expiry = _moment(condition["expires_at"])
        if not start < expiry <= start + timedelta(days=horizon_days):
            raise ValueError("condition_expiry_outside_horizon")
        if condition["kind"] == "threshold":
            if not _number(condition["threshold"]) or condition["expected"] is not None:
                raise ValueError("threshold_condition_requires_finite_number")
        elif (condition["comparator"] != "eq" or condition["threshold"] is not None
              or not isinstance(condition["expected"], str) or not condition["expected"].strip()):
            raise ValueError("event_condition_requires_expected_value")
    return deepcopy(conditions)


def _observations_for(condition, observations, cutoff, allowed):
    eligible, rejection_reasons = [], []
    for row in observations:
        if not isinstance(row, dict) or (row.get("metric"), row.get("subject")) != (condition["metric"], condition["subject"]):
            continue
        sid = row.get("source_id")
        if not isinstance(sid, str) or not sid.strip() or (allowed is not None and sid not in allowed):
            rejection_reasons.append("untrusted_source")
            continue
        try:
            observed, available = _moment(row.get("as_of")), _moment(row.get("available_at"))
        except ValueError:
            rejection_reasons.append("invalid_observation_time")
            continue
        if observed > available:
            rejection_reasons.append("observation_after_availability")
            continue
        if max(observed, available) > cutoff:
            rejection_reasons.append("future_observation")
            continue
        value = row.get("value")
        valid_value = _number(value) or (isinstance(value, str) and 0 < len(value) <= 1000)
        # Never persist NaN/Infinity or arbitrary nested input objects in a receipt.
        snapshot = {"metric": condition["metric"], "subject": condition["subject"],
                    "value": value if valid_value else None,
                    "unit": row.get("unit") if isinstance(row.get("unit"), str) else None,
                    "as_of": observed.isoformat(), "available_at": available.isoformat(), "source_id": sid}
        if not valid_value:
            snapshot["invalid_value"] = True
        eligible.append(snapshot)
    return eligible, rejection_reasons


def evaluate_conditions(case, observations, as_of, source_ids=None):
    """Return deterministic per-condition results from supplied dated observations.

    Source IDs, units and subject/metric names match exactly. A newer malformed or
    conflicting observation does not silently fall back to an older good value.
    A metric may be true at decision time; that alone is not new review evidence.
    """
    cutoff = _moment(as_of)
    conditions = validate_conditions(case.get("conditions", []), case["as_of"], case.get("horizon_days", 90))
    if cutoff < _moment(case["as_of"]):
        raise ValueError("condition_check_before_thesis")
    if not isinstance(observations, (list, tuple)):
        raise ValueError("observations_must_be_a_list")
    allowed = None if source_ids is None else set(source_ids)
    results = []
    for condition in conditions:
        result = {"condition_id": condition["id"], "role": condition["role"],
                  "status": "unknown", "reason": "no_available_observation",
                  "on_trigger": condition["on_trigger"], "observation": None, "source_ids": []}
        if cutoff >= _moment(condition["expires_at"]):
            result.update(status="expired", reason="condition_expired")
        else:
            eligible, reasons = _observations_for(condition, observations, cutoff, allowed)
            if not eligible:
                if reasons:
                    result["reason"] = ",".join(sorted(set(reasons)))
            else:
                latest_at = max(row["as_of"] for row in eligible)
                latest = sorted((row for row in eligible if row["as_of"] == latest_at),
                                key=lambda row: (row["available_at"], row["source_id"], _json(row)))
                result["source_ids"] = sorted({row["source_id"] for row in latest})
                keys = {(type(row["value"]).__name__ if not _number(row["value"]) else "number",
                         float(row["value"]) if _number(row["value"]) else row["value"], row["unit"],
                         bool(row.get("invalid_value"))) for row in latest}
                if len(keys) != 1:
                    result.update(reason="conflicting_observations", conflicting_observations=latest)
                else:
                    selected = latest[-1]
                    result["observation"] = selected
                    value = selected["value"]
                    if selected.get("invalid_value"):
                        result["reason"] = "invalid_observation_value"
                    elif selected["unit"] != condition["unit"]:
                        result["reason"] = "unit_mismatch"
                    elif cutoff - _moment(selected["as_of"]) > timedelta(days=condition["max_age_days"]):
                        result["reason"] = "stale_observation"
                    elif condition["kind"] == "threshold" and not _number(value):
                        result["reason"] = "numeric_observation_required"
                    elif condition["kind"] == "event" and not isinstance(value, str):
                        result["reason"] = "event_value_required"
                    else:
                        expected = condition["threshold"] if condition["kind"] == "threshold" else condition["expected"]
                        matches = (value >= expected if condition["comparator"] == "gte" else
                                   value <= expected if condition["comparator"] == "lte" else value == expected)
                        result.update(status="met" if matches else "unmet", reason="compared_supplied_observation")
        result["evidence_sha256"] = _hash(result)
        results.append(result)
    return results


def condition_logic_schema():
    """Role-level composites are explicit; entry conditions default to ALL."""
    fields={role:{"type":"string","enum":["all","any"]} for role in ("entry","invalidation","catalyst")}
    return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}


def evaluate_condition_groups(case, results):
    """Evaluate ALL/ANY without turning missing, stale or expired data into true."""
    defaults={"entry":"all","invalidation":"any","catalyst":"any"}
    supplied=case.get("condition_logic",{})
    if not isinstance(supplied,dict) or set(supplied)-set(defaults) or any(v not in {"all","any"} for v in supplied.values()):
        raise ValueError("invalid_condition_logic")
    logic={**defaults,**supplied}
    groups=[]
    for role,operator in logic.items():
        members=[r for r in results if r["role"]==role]
        if not members:
            continue
        statuses={r["status"] for r in members}
        if operator=="all":
            status=("expired" if "expired" in statuses else "unmet" if "unmet" in statuses else
                "unknown" if "unknown" in statuses else "met")
        else:
            status=("met" if "met" in statuses else "unknown" if "unknown" in statuses else
                "unmet" if "unmet" in statuses else "expired")
        groups.append({"role":role,"operator":operator,"status":status,
            "condition_ids":[r["condition_id"] for r in members],
            "source_ids":sorted({sid for r in members for sid in r["source_ids"]})})
    return groups


def _ensure_checks(store):
    store.connection.execute("""CREATE TABLE IF NOT EXISTS sector_condition_checks(
        id TEXT PRIMARY KEY,case_id TEXT NOT NULL,version INTEGER NOT NULL,
        checked_at TEXT NOT NULL,body TEXT NOT NULL)""")
    for action in ("UPDATE", "DELETE"):
        store.connection.execute(f"""CREATE TRIGGER IF NOT EXISTS immutable_sector_condition_checks_{action.lower()}
            BEFORE {action} ON sector_condition_checks BEGIN
            SELECT RAISE(ABORT,'immutable_sector_ledger'); END""")
    store.connection.commit()


def condition_history(store, case_id):
    _ensure_checks(store)
    return [json.loads(row[0]) for row in store.connection.execute(
        "SELECT body FROM sector_condition_checks WHERE case_id=? ORDER BY checked_at,id", (case_id,))]


def collect_due_reviews(store, observations, as_of, source_ids=None, *, case_ids=None):
    """Persist checks and return still-pending review requests for latest v2 theses.

    No acknowledgement is needed: only a newer recommendation revision resolves
    an older version's pending requests. Repeated polling of identical evidence
    does not write duplicates or lose a request after a failed model call.
    """
    cutoff = _moment(as_of)
    source_ids = None if source_ids is None else set(source_ids)
    case_ids = None if case_ids is None else set(case_ids)
    _ensure_checks(store)
    due = []
    for case in store.latest(cutoff.isoformat()):
        if case.get("research_profile") != "investment_v2" or (case_ids is not None and case["case_id"] not in case_ids):
            continue
        start = _moment(case["as_of"])
        results = evaluate_conditions(case, observations, cutoff.isoformat(), source_ids)
        groups = evaluate_condition_groups(case,results)
        review_at = case.get("review_at")
        date_due = bool(review_at and _moment(review_at) <= cutoff)
        prior = [row for row in condition_history(store, case["case_id"])
                 if row["version"] == case["version"]]
        if any(_moment(row["checked_at"]) > cutoff for row in prior):
            raise ValueError("condition_check_clock_cannot_move_backwards")
        baseline = case.get("condition_results")
        baseline_known = isinstance(baseline,list) and bool(baseline)
        previous_results = (prior[-1]["condition_results"] if prior else baseline if baseline_known else
            evaluate_conditions(case, observations, case["as_of"], source_ids))
        previous = {r["condition_id"]:r for r in previous_results}
        previous_groups = {r["role"]:r["status"] for r in evaluate_condition_groups(case,previous_results)}
        reasons = ["review_date_due"] if date_due else []
        group_status={r["role"]:r["status"] for r in groups}
        for result in results:
            obs = result.get("observation")
            newer = bool(obs and _moment(obs["available_at"]) > start)
            old = previous.get(result["condition_id"], {}).get("status", "unknown")
            newly_available = bool(obs and old=="unknown" and result["status"] in {"met","unmet"}
                and (newer or prior or baseline_known))
            if (result["status"] == "met" and (newer or newly_available)
                    and group_status.get(result["role"])=="met"
                    and (old!="met" or previous_groups.get(result["role"])!="met")):
                reasons.append(result["role"] + "_condition_met:" + result["condition_id"])
            if newly_available:
                reasons.append("condition_observation_available:"+result["condition_id"])
            if result["status"] == "expired":
                reasons.append("condition_expired:" + result["condition_id"])
            elif old in {"met", "unmet"} and old != result["status"]:
                reasons.append("condition_state_changed:" + result["condition_id"])
        # Identity intentionally excludes polling time and prose reasons.
        identifier = _hash({"case_id": case["case_id"], "version": case["version"],
                            "condition_results": results, "condition_groups":groups,"review_date_due": date_due})
        existing = store.connection.execute("SELECT body FROM sector_condition_checks WHERE id=?", (identifier,)).fetchone()
        if existing:
            check = json.loads(existing[0])
        else:
            check = {"check_id": identifier, "case_id": case["case_id"], "version": case["version"],
                     "as_of": cutoff.isoformat(), "checked_at": cutoff.isoformat(),
                     "due_reasons": sorted(set(reasons)), "condition_results": results,
                     "condition_groups":groups,
                     "source_ids": sorted({sid for row in results for sid in row["source_ids"]}),
                     "recommendation_as_of": case["as_of"], "review_date_due": date_due,
                     "action": "request_research_review", "executes_trade": False}
            with store.connection:
                store.connection.execute("INSERT INTO sector_condition_checks VALUES(?,?,?,?,?)",
                    (identifier, case["case_id"], case["version"], cutoff.isoformat(), _json(check)))
        pending = {row["check_id"]: row for row in [*prior, check] if row["due_reasons"]}
        if pending:
            evidence = {}
            for row in pending.values():
                for item in row["condition_results"]:
                    snapshots = ([item["observation"]] if item.get("observation") else item.get("conflicting_observations", []))
                    for snapshot in snapshots:
                        evidence[_hash(snapshot)] = snapshot
            due.append({**check, "checked_at": cutoff.isoformat(),
                        "due_reasons": sorted({reason for row in pending.values() for reason in row["due_reasons"]}),
                        "pending_check_ids": sorted(pending), "trigger_evidence": list(evidence.values()),
                        "source_ids": sorted({sid for row in [*pending.values(), check] for sid in row["source_ids"]})})
    return due
