"""Source-grounded failure reflection, separate from price-result observations."""
from __future__ import annotations
from copy import deepcopy
import json

from .sector_service import timestamp


def _obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


TEXT = {"type": "string", "minLength": 1, "maxLength": 1800}
IDS = {"type": "array", "items": {"type": "string"}, "maxItems": 12}
SCHEMA = _obj({"case_id": TEXT, "version": {"type": "integer", "minimum": 1},
    "findings": {"type": "array", "maxItems": 4, "items": _obj({"claim": TEXT, "source_ids": IDS})},
    "possible_causes": {"type": "array", "maxItems": 4, "items": _obj({
        "category": {"type": "string", "enum": ["data", "mechanism", "profit_capture", "pricing", "timing", "scope", "unknown"]},
        "explanation": TEXT, "source_ids": IDS,
        "epistemic_status": {"type": "string", "enum": ["hypothesis", "unknown"]}})},
    "lesson": TEXT, "next_check": TEXT, "remaining_unknowns": TEXT})


def reflect_failures(store, *, as_of, news, method_context, model, max_reviews=1):
    """At most N new reflections. Each model input is limited to known evidence."""
    from .sector_opportunities import _sources
    from .sector_service import ArchiveEvidenceSearch
    pending = []
    for latest in store.latest(as_of):
        reviews = store.reviews(latest["case_id"])
        enriched = {r["version"] for r in reviews if r.get("review_kind") == "analyst_failure_reflection"}
        for review in reviews:
            if review.get("status") != "final" or timestamp(review["matured_at"]) > timestamp(as_of):
                continue
            if review.get("review_kind") != "price_outcome_with_attribution_pending" or not review.get("requires_failure_review"):
                continue
            if review["version"] in enriched or timestamp(review["observed_at"]) > timestamp(as_of):
                continue
            pending.append(review)
    unique = {}
    for review in sorted(pending, key=lambda r: r["observed_at"]):
        unique[(review["case_id"], review["version"])] = review
    pending = sorted(unique.values(), key=lambda r: (r["observed_at"], r["case_id"], r["version"]))
    completed = []
    for review in pending[:max_reviews]:
        case = store.get_case(review["case_id"], review["version"])
        search = ArchiveEvidenceSearch(news, limit=4)
        evidence_cutoff = min(timestamp(as_of), timestamp(review["matured_at"])).isoformat()
        later = search(case["topic_key"].replace("-", " ") + " earnings margin cost guidance", evidence_cutoff, case["sector"])
        candidates = [*case["source_snapshots"].values(), *review["sources"], *later]
        sources, _ = _sources(candidates, evidence_cutoff)
        # Facts are exact bounded source slices; no future outcome supplied.
        visible = {sid: {**row, "text": row["text"][:2500]} for sid, row in sources.items()}
        payload = {"as_of": as_of, "outcome_window_evidence_cutoff": evidence_cutoff, "case": {k: case[k] for k in ("case_id", "version", "as_of", "sector", "proxy", "hypothesis", "mechanism", "direction", "horizon_days", "invalidation", "counterarguments", "pricing")},
            "observed_price_result": {k: review["outcome"].get(k) for k in ("price_return_pct", "excess_return_pp", "matured_at", "absolute_price_success", "relative_success")},
            "methods": [{"id": m["id"], "text": m["text"]} for m in method_context["methods"] if m["id"] in {"K575", "K576", "K580", "K582", "K585"}],
            "sources": list(visible.values()),
            "instructions": "Review this frozen failed sector direction. Separate observed price results, sourced business facts and causal hypotheses. Never infer a proved cause from price alone. Cite supplied IDs for every factual finding; possible causes remain hypotheses/unknown. State what earlier check could have challenged the original thesis, its applicable conditions, and what remains unknown. Do not rewrite the original decision or turn one loss into a universal trading rule. Chinese response, concise."}
        result = model(stage="postmortem", payload=payload, schema=SCHEMA)
        from jsonschema import validate
        validate(result, SCHEMA)
        if result["case_id"] != case["case_id"] or result["version"] != case["version"]:
            raise ValueError("Reflection changed original case identity")
        for finding in result["findings"]:
            if not finding["source_ids"] or any(s not in visible for s in finding["source_ids"]):
                raise ValueError("Reflection finding lacks available evidence")
        for cause in result["possible_causes"]:
            if any(s not in visible for s in cause["source_ids"]):
                raise ValueError("Reflection cites unavailable evidence")
        record = {"status": "final", "observed_at": as_of, "matured_at": review["matured_at"],
            "lesson": result["lesson"] + " 下一步核對：" + result["next_check"] + " 仍未知：" + result["remaining_unknowns"],
            "sources": list(sources.values()), "requires_failure_review": True,
            "review_kind": "analyst_failure_reflection", "reflection": deepcopy(result),
            "outcome": review["outcome"], "cause": "hypotheses_only",
            "notice": "Model-written lessons; source and time validation is structural, not causal proof or automatic KB promotion."}
        completed.append(store.record_review(case["case_id"], case["version"], record))
    return completed
