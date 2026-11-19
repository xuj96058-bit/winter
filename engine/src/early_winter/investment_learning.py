"""Cutoff-safe outcome context and validated learning for the shared ledger.

This module never writes a separate memory store. The owning cycle persists the
validated postmortems atomically with its other results and reuses corrections.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

from jsonschema import validate


OUTCOME_FIELDS = (
    "status", "symbol", "benchmark", "primary_horizon_days", "direction",
    "investment_view", "thesis_direction", "allocation_action", "price_return_pct",
    "excess_return_pp", "absolute_price_success", "relative_success", "matured_at",
    "hypothesis_outcome", "cause", "waiting_review_required", "waiting_reason_assessment",
    "entry_trigger_recorded", "entry_trigger_first_seen_at", "next_recommendation_at", "notice",
)
CASE_FIELDS = (
    "as_of", "title", "hypothesis", "mechanism", "investment_view", "thesis_status",
    "action", "action_reason", "horizon_days", "proxy", "conditions", "review_at",
    "invalidation", "source_ids",
)


def _time(value):
    if not isinstance(value, str):
        raise ValueError("learning_date_required")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("learning_timezone_required")
    return moment.astimezone(timezone.utc)


def _available(source, cutoff):
    try:
        available = _time(source["available_at"])
        published = _time(source.get("published_at") or source["available_at"])
        if published > available or available > cutoff:
            return False
        captured = source.get("retrieved_at") or source.get("captured_at")
        if captured and _time(captured) > cutoff and not source.get("reconstruction"):
            return False
        return bool(source.get("id") and source.get("text"))
    except (KeyError, TypeError, ValueError):
        return False


def collect_outcome_context(store, as_of, max_reviews=3):
    """Return the latest unprocessed final reviews actually available at cutoff.

Future completed cycles cannot suppress historical work. A review with partial
or future outcome evidence is omitted as a whole, so its lesson cannot leak it.
"""
    cutoff = _time(as_of)
    if type(max_reviews) is not int or not 0 <= max_reviews <= 3:
        raise ValueError("learning_review_bound")
    processed = set()
    for cycle in store.cycles():
        if cycle.get("status") != "completed":
            continue
        try:
            if _time(cycle["as_of"]) > cutoff:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        processed.update(row.get("review_id") for row in cycle.get("postmortems", [])
                         if isinstance(row, dict))
    rows = []
    seen = set()
    for latest in store.latest(as_of):
        for review in store.reviews(latest["case_id"]):
            identifier = review.get("review_id")
            if not identifier or identifier in processed or identifier in seen or review.get("status") != "final":
                continue
            try:
                observed = _time(review["observed_at"])
                matured = _time(review.get("matured_at") or review["observed_at"])
                original = store.get_case(review["case_id"], review["version"])
                if not original or not matured <= observed <= cutoff:
                    continue
                if matured < _time(original["as_of"]) + timedelta(days=original["horizon_days"]):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            evidence = review.get("sources", [])
            if not evidence or not all(isinstance(s, dict) and _available(s, cutoff) for s in evidence):
                continue
            outcome = review.get("outcome", {})
            if not isinstance(outcome, dict):
                continue
            row = {"case_id": review["case_id"], "version": review["version"],
                   "review_id": identifier, "observed_at": observed.isoformat(),
                   "matured_at": matured.isoformat(), "lesson": str(review.get("lesson", ""))[:1600],
                   "original_direction": review.get("original_direction", original.get("direction")),
                   "original_case": {k: deepcopy(original[k]) for k in CASE_FIELDS if k in original},
                   "outcome": {k: deepcopy(outcome[k]) for k in OUTCOME_FIELDS if k in outcome},
                   "sources": deepcopy(evidence)}
            rows.append(row)
            seen.add(identifier)
    return sorted(rows, key=lambda r: (r["observed_at"], r["review_id"]), reverse=True)[:max_reviews]


def postmortem_schema():
    """Strict item schema; the owning response wraps it in a max-three array."""
    def text(limit):
        return {"type": "string", "minLength": 1, "maxLength": limit}
    properties = {
        "review_id": text(160), "case_id": text(200),
        "version": {"type": "integer", "minimum": 1},
        "assessment": text(1600), "process_correction": text(1600),
        "evidence_ids": {"type": "array", "items": text(160), "minItems": 1,
                         "maxItems": 12, "uniqueItems": True},
    }
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def validate_postmortems(items, expected, sources):
    """Require every supplied review exactly once, bound to its own evidence."""
    validate(items, {"type": "array", "items": postmortem_schema(), "maxItems": 3})
    expected_by_id = {row["review_id"]: row for row in expected}
    if len(expected_by_id) != len(expected):
        raise ValueError("duplicate_expected_postmortem")
    ids = [row["review_id"] for row in items]
    if len(ids) != len(set(ids)) or set(ids) != set(expected_by_id):
        raise ValueError("postmortem_review_coverage_mismatch")
    source_ids = set(sources) if isinstance(sources, dict) else {s["id"] for s in sources}
    for row in items:
        original = expected_by_id[row["review_id"]]
        if row["case_id"] != original["case_id"] or row["version"] != original["version"]:
            raise ValueError("postmortem_case_version_mismatch")
        allowed = {source["id"] for source in original["sources"]}
        if not set(row["evidence_ids"]) <= allowed & source_ids:
            raise ValueError("postmortem_evidence_mismatch")
        if not row["assessment"].strip() or not row["process_correction"].strip():
            raise ValueError("postmortem_assessment_required")
    return deepcopy(items)
