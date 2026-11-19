"""Versioned procedural skills for the bounded sector/news research runtime.

This adapter loads no executable third-party code. Upstream files are retained
for provenance; only the reviewed, outcome-free procedures below enter prompts.
Skills are current methodology, never evidence available at a historical date.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("baseline", "skills_v1", "investment_v2")
ADAPTER_VERSION = 1
UPSTREAM_COMMIT = "fdfff010e1efe181ebe9c11a0109ef5f8b736147"
UPSTREAM_REPOSITORY = "tradermonty/claude-trading-skills"
SKILL_NAMES = ("market-news-analyst", "scenario-analyzer")
UPSTREAM_SKILL_SHA256 = {
    "market-news-analyst": "a86d8f24c3c4609907995822dd579451a2b53c0d634340aecbf082213684ee0f",
    "scenario-analyzer": "d5d970761233ad2b0b93742f86b08565d2515f5675e05343ef8facb569987ba4",
}

# Reviewed adaptations deliberately exclude upstream examples, recent events,
# fixed probabilities/horizons and tool names unavailable to this runtime.
ADAPTED_PROCEDURES = {
    "market-news-analyst": (
        "Identify the material change in each supplied dated news item, its affected "
        "economic mechanism and the breadth of its evidence. Trace first-order and "
        "plausible second-order transmission through demand, supply, costs, cash flow, "
        "discount rates or risk appetite. Separate observed facts, company guidance, "
        "market expectations and your own inference. Compare with an expectation "
        "baseline only when supplied; unknown consensus stays unknown. Distinguish "
        "a broad sector effect from one issuer's news, and fundamental improvement "
        "from a price already reflecting it. Prioritize a specific evidence question "
        "that could change the decision, rather than repeatedly requesting a complete "
        "dataset. Explain the actual application with displayed evidence IDs."
    ),
    "scenario-analyzer": (
        "Construct the presently best-supported scenario and its strongest plausible "
        "alternative. Compare the evidence and causal assumptions; an unsupported "
        "possibility is a monitoring risk, not automatically a veto. State which "
        "uncertainty changes the fundamental direction, which changes confidence or "
        "timing, and which changes the allocation action. Use qualitative confidence "
        "with reasons, not invented numeric probabilities or scores. Preserve a "
        "bounded fundamental direction even when action must wait. State the "
        "observable action condition, invalidation condition and next review time. "
        "Self-check causal links, scope, disconfirming evidence and whether waiting "
        "has a concrete reason; revise the answer before submitting if needed. This "
        "self-check is by the same model and is not independent verification."
    ),
}

PROFILE_INSTRUCTIONS = (
    "Apply the following selected procedural skills within the existing source, "
    "tool, budget and completion rules. They add no tools or permissions. They are "
    "current methodology transferred to this task, not historical market evidence. "
    "Use only supplied facts whose availability does not exceed as_of; never fill "
    "gaps with known later events, outcomes, prices or model memory. Do not include "
    "a trade quota or reward directional calls. No opportunity is a valid output. "
    "For each opportunity, separate fundamental_direction from direction (the "
    "allocation action). A main or alternative scenario is a conditional explanation, "
    "not a factual forecast. Explain confidence and action_condition; give review_at "
    "as a timezone-aware ISO timestamp strictly after as_of and no later than "
    "as_of + horizon_days. Cite supplied evidence IDs in scenarios, skill applications "
    "and the reasoning self-check. An alternative may have no citations only when "
    "clearly hypothetical. Apply both selected skills to each opportunity. "
    "Review the strongest opposing argument before finalizing, and label the check "
    "same_model_self_check. Keep all existing evidence gates and temporal restrictions."
)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_profile(profile):
    if profile not in PROFILES:
        raise ValueError("unknown_sector_research_profile")
    return profile


def build_skill_context(profile="baseline"):
    """Freeze adapted instructions and upstream source fingerprints per call."""
    validate_profile(profile)
    if profile == "investment_v2":
        from .investment_skills import build_investment_skill_context
        return build_investment_skill_context()
    skills = []
    if profile == "skills_v1":
        for name in SKILL_NAMES:
            path = ROOT / "vendor" / "trading_skills" / name / "SKILL.md"
            if not path.is_file() or path.is_symlink():
                raise ValueError("sector_skill_source_missing")
            raw = path.read_bytes()
            source_hash = hashlib.sha256(raw).hexdigest()
            if source_hash != UPSTREAM_SKILL_SHA256[name]:
                raise ValueError("sector_skill_source_changed")
            skills.append({"id": name, "adapter_version": ADAPTER_VERSION,
                "instructions": ADAPTED_PROCEDURES[name],
                "upstream_commit": UPSTREAM_COMMIT,
                "upstream_repository": UPSTREAM_REPOSITORY,
                "upstream_url": "https://github.com/" + UPSTREAM_REPOSITORY + "/blob/" + UPSTREAM_COMMIT + "/skills/" + name + "/SKILL.md",
                "upstream_skill_sha256": source_hash,
                "adapted_instructions_sha256": hashlib.sha256(ADAPTED_PROCEDURES[name].encode()).hexdigest()})
    value = {"profile": profile, "adapter_version": ADAPTER_VERSION,
        "skills": skills, "instructions": PROFILE_INSTRUCTIONS if skills else "",
        "temporal_basis": "current_procedural_transfer_not_historical_availability" if skills else "baseline",
        "not_market_evidence": True,
        "reviewer_kind": "same_model_self_check" if skills else "none"}
    return {**value, "sha256": _hash(value)}


def skill_receipt(context):
    """Public provenance without duplicating prompt text in every saved thesis."""
    return {k: deepcopy(v) for k, v in context.items() if k not in {"instructions", "skills"}} | {
        "skills": [{k: deepcopy(v) for k, v in skill.items() if k != "instructions"}
                   for skill in context["skills"]]}


def compose_system(core, context):
    if context["profile"] == "baseline":
        return core
    sections = [context["instructions"], *(
        "Skill " + item["id"] + ": " + item["instructions"] for item in context["skills"])]
    return core + "\nSelected research skills:\n" + "\n\n".join(sections)


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _text(limit=1400):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def _enum(*items):
    return {"type": "string", "enum": list(items)}


def discovery_schema(base_schema, profile):
    """Keep baseline schema exact; extend candidate output with decision reasoning."""
    validate_profile(profile)
    schema = deepcopy(base_schema)
    if profile == "baseline":
        return schema
    refs = {"type": "array", "items": _text(160), "maxItems": 12}
    scenario = _object({"explanation": _text(), "evidence_ids": refs})
    additions = {
        "fundamental_direction": _enum("improving", "deteriorating", "mixed", "unclear"),
        "main_scenario": deepcopy(scenario), "alternative_scenario": deepcopy(scenario),
        "confidence": _object({"level": _enum("low", "moderate", "high"), "reason": _text()}),
        "action_condition": _text(), "review_at": _text(64),
        "reasoning_self_check": _object({
            "reviewer_kind": _enum("same_model_self_check"),
            "verdict": _enum("supported", "narrow_scope", "unresolved"),
            "strongest_objection": _text(), "assessment": _text(), "evidence_ids": deepcopy(refs)}),
        "skill_applications": {"type": "array", "minItems": len(SKILL_NAMES), "maxItems": len(SKILL_NAMES),
            "items": _object({"skill_id": _enum(*SKILL_NAMES),
                              "application": _text(), "evidence_ids": deepcopy(refs)})},
    }
    item = schema["properties"]["opportunities"]["items"]
    item["properties"].update(additions)
    item["required"] = list(item["properties"])
    return schema


def validate_candidate_reasoning(item, *, as_of, available_source_ids):
    """Validate references and review bounds; this is not semantic verification."""
    def moment(value):
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("invalid_skill_review_time") from None
        if parsed.tzinfo is None:
            raise ValueError("skill_review_timezone_required")
        return parsed.astimezone(timezone.utc)
    cutoff, review = moment(as_of), moment(item["review_at"])
    if not cutoff < review <= cutoff + timedelta(days=item["horizon_days"]):
        raise ValueError("skill_review_outside_horizon")
    if not item["main_scenario"]["evidence_ids"]:
        raise ValueError("main_scenario_requires_evidence")
    applications = item["skill_applications"]
    if (set(a["skill_id"] for a in applications) != set(SKILL_NAMES)
            or len(applications) != len(SKILL_NAMES)):
        raise ValueError("skill_application_required_or_duplicate")
    cited = []
    for block in [item["main_scenario"], item["alternative_scenario"],
                  item["reasoning_self_check"], *applications]:
        ids = block["evidence_ids"]
        if len(set(ids)) != len(ids) or any(sid not in available_source_ids for sid in ids):
            raise ValueError("skill_cites_unavailable_or_duplicate_evidence")
        cited.extend(ids)
    if any(not application["evidence_ids"] for application in applications):
        raise ValueError("skill_application_requires_evidence")
    return sorted(set(cited))
