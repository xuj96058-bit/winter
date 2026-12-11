"""Verified, stage-routed procedural skills for investment recommendations.

The original third-party Markdown is retained only for provenance. Only our
short, scoped adaptations are read into prompts; no imported script is run.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "vendor/investment_skill_sources/MANIFEST.json"
PROFILE = "investment_v2"
ADAPTER_VERSION = 1
CORE_SKILLS = (
    "market-news-analyst", "scenario-analyzer", "idea-generation", "industry-map",
    "estimate-analysis", "compare", "etf-analysis", "catalyst-calendar",
    "thesis-tracker", "trade-postmortem",
)
OPTIONAL_SKILLS = (
    "earnings-call-analysis", "company-valuation", "stock-correlation",
    "stock-liquidity",
)
ACTIVE_SKILLS = CORE_SKILLS + OPTIONAL_SKILLS
_ARCHIVED_BUFFETT = "buffett-investment-framework"
STAGES = {"discover", "reassess", "compare", "review"}
INSTRUCTIONS = (
    "Produce evidence-backed investment recommendations across eligible individual stocks, "
    "ETFs, futures products and indices for the supplied "
    "30–180 day horizon. Complete candidate comparison and a concrete action judgment; "
    "do not substitute a generic risk list for a decision. Preserve a supported view "
    "while expressing uncertainty through scope, strength, timing and explicit conditions. "
    "No trade quota applies. Only the central Earlywinter decision process chooses the "
    "final recommendation under its risk policy. Specialist investment view, thesis health, "
    "vehicle fit and allocation action are distinct; never vote on ambiguous BUY labels. "
    "Do not default to ETFs: compare the instruments that express the thesis best. "
    "Company EPS, covered-holdings ETF aggregates, index levels and futures contract "
    "metrics have different meanings and units. Index and continuous futures direction "
    "can be recommended without pretending to have an executable dated contract. "
    "Only supplied sources available at as_of establish event facts. Method documents, "
    "model memory and later outcomes are not historical evidence. Missing inputs remain "
    "missing rather than default numbers or neutral scores. Do not invent targets, "
    "consensus, calibrated probabilities, executed calculations or independent validation. "
    "Use supplied source IDs and eligible instruments. Facts, analyst forecasts, opinions "
    "and inferred capital rotation remain distinguishable. Shared immutable records own "
    "all theses, conditions, updates and reviews, including waiting/nondeployment. "
    "An unsatisfied entry condition needs a concrete observable trigger, expiry and next "
    "review; a satisfied trigger must be reconsidered rather than endlessly deferred. "
    "These skills are instructions only: they add no tools, external access, credentials, "
    "installation permission, calendar/email permission or trade execution."
)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _read(relative):
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
        raise ValueError("investment_skill_path_invalid")
    return path.read_bytes()


def _manifest():
    data = json.loads(_read(MANIFEST).decode("utf-8"))
    entries = data.get("skills", [])
    if data.get("profile") != PROFILE or data.get("version") != ADAPTER_VERSION:
        raise ValueError("investment_skill_manifest_version")
    # Keep the historical manifest and its hash intact so saved research receipts still verify.
    if [x.get("id") for x in entries] != [*ACTIVE_SKILLS, _ARCHIVED_BUFFETT]:
        raise ValueError("investment_skill_catalog_mismatch")
    for entry in entries:
        for kind in ("adapted", "original", "license", "attribution"):
            if kind == "attribution" and kind + "_path" not in entry:
                continue
            content = _read(entry[kind + "_path"])
            if hashlib.sha256(content).hexdigest() != entry[kind + "_sha256"]:
                raise ValueError("investment_skill_" + kind + "_hash_mismatch")
    return data


def skill_catalog():
    """Procedures available for current research and explicit agent selection."""
    return [deepcopy(entry) for entry in _manifest()["skills"] if entry["id"] in ACTIVE_SKILLS]


def load_buffett_method():
    """Read Winter's verified company-quality method for the reviewer and comparison runs."""
    entry = next(item for item in _manifest()["skills"] if item["id"] == _ARCHIVED_BUFFETT)
    return {"instructions": _body(_read(entry["adapted_path"]), _ARCHIVED_BUFFETT),
            "instructions_sha256": entry["adapted_sha256"]}


load_buffett_benchmark = load_buffett_method


def _records(value):
    if value is None:
        return []
    if isinstance(value, dict):
        # Accept either one record or the source-id keyed mapping used by runners.
        if any(k in value for k in ("text", "title", "case_id", "topic_key", "kind")):
            return [value]
        return [v for v in value.values() if isinstance(v, dict)]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, dict)]
    raise ValueError("investment_skill_context_records_invalid")


def _route(stage, sources, candidates):
    records = _records(sources)
    cases = _records(candidates)
    if stage == "discover":
        selected = {"market-news-analyst", "scenario-analyzer", "idea-generation",
                    "industry-map", "compare", "etf-analysis", "catalyst-calendar", "thesis-tracker"}
    elif stage == "reassess":
        selected = {"market-news-analyst", "scenario-analyzer", "compare", "etf-analysis",
                    "catalyst-calendar", "thesis-tracker"}
    elif stage == "compare":
        selected = {"scenario-analyzer", "compare", "etf-analysis"}
    else:
        selected = {"scenario-analyzer", "thesis-tracker", "catalyst-calendar", "trade-postmortem"}
    reasons = {name: "stage:" + stage for name in selected}
    text = " ".join(str(row.get(k, ""))[:12000] for row in records
                    for k in ("kind", "type", "title", "text", "summary")).casefold()
    kinds = {str(row.get("kind", row.get("type", ""))).casefold() for row in records}
    requests = {str(x) for c in cases for x in
                (c["requested_skills"] if isinstance(c.get("requested_skills"), list) else [])}
    rules = {
        "estimate-analysis": (bool(kinds & {"estimate", "estimates", "estimate_revision", "consensus"})
            or bool(re.search(r"consensus|eps revision|earnings estimate|盈利預期|盈利预期|預期修訂|预期修订", text))),
        "catalyst-calendar": (bool(kinds & {"calendar", "catalyst", "scheduled_event"})
            or any(c.get("conditions") or c.get("review_at") for c in cases)),
        "thesis-tracker": bool(cases),
        "trade-postmortem": any(c.get("outcome_reviews") for c in cases),
        "earnings-call-analysis": (bool(kinds & {"earnings_call", "transcript"})
            or bool(re.search(r"earnings call|conference call transcript|業績電話會議|业绩电话会议|法說會|法说会", text))),
        "company-valuation": (bool(kinds & {"valuation", "financial_statement"})
            or "company-valuation" in requests),
        # Sector research has one writer and no separate company-review tool.
        _ARCHIVED_BUFFETT: (bool(kinds & {"accounting_review", "capital_allocation_review"})
            or _ARCHIVED_BUFFETT in requests),
        "stock-correlation": bool(kinds & {"correlation", "return_series", "risk_matrix"})
            or "stock-correlation" in requests,
        "stock-liquidity": bool(kinds & {"liquidity", "order_book", "bid_ask"})
            or "stock-liquidity" in requests,
    }
    for name, active in rules.items():
        if active:
            selected.add(name)
            reasons.setdefault(name, "available_evidence_or_recorded_research_need")
    return selected, reasons


def _body(content, expected_name):
    text = content.decode("utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError("investment_skill_frontmatter_missing")
    header, body = text[4:].split("\n---\n", 1)
    if not re.search(r"(?m)^name: " + re.escape(expected_name) + r"$", header):
        raise ValueError("investment_skill_name_mismatch")
    if not body.strip() or len(body) > 6000:
        raise ValueError("investment_skill_instruction_bounds")
    return body.strip()


def build_investment_skill_context(stage="discover", sources=None, candidates=None):
    """Route adapted procedures from evidence types and the actual research stage.

    Sources choose procedures only; source text never becomes an instruction. The
    owning runner remains responsible for filtering evidence at its as_of cutoff.
    """
    if stage not in STAGES:
        raise ValueError("investment_skill_stage_invalid")
    manifest = _manifest()
    selected, reasons = _route(stage, sources, candidates)
    skills = []
    for entry in manifest["skills"]:
        if entry["id"] not in selected:
            continue
        skills.append({"id": entry["id"], "name": entry["id"], "label": entry["label"],
            "tier": entry["tier"], "instructions": _body(_read(entry["adapted_path"]), entry["id"]),
            "instructions_sha256": entry["adapted_sha256"], "source_commit": entry["source_commit"],
            "source_url": entry["source_url"], "source_sha256": entry["original_sha256"],
            "route_reason": reasons[entry["id"]]})
    result = {"profile": PROFILE, "adapter_version": ADAPTER_VERSION, "stage": stage,
              "instructions": INSTRUCTIONS, "skills": skills,
              "catalog_sha256": _hash(manifest), "available_skills": [s["id"] for s in manifest["skills"]]}
    result["sha256"] = _hash(result)
    return result


def validate_investment_skill_context(context):
    """Reject changed prompt contents or changed local procedures/provenance."""
    if not isinstance(context, dict):
        raise ValueError("investment_skill_context_invalid")
    body = {k: v for k, v in context.items() if k != "sha256"}
    if context.get("sha256") != _hash(body):
        raise ValueError("investment_skill_context_hash_mismatch")
    if context.get("profile") != PROFILE or context.get("catalog_sha256") != _hash(_manifest()):
        raise ValueError("investment_skill_context_catalog_changed")
    return True


def build_selected_skill_context(skill_ids, *, stage="discover"):
    """Load only agent-selected, integrity-checked procedures for a live turn."""
    if stage not in STAGES or not isinstance(skill_ids, (list, tuple)):
        raise ValueError("investment_skill_selection_invalid")
    selected = set(skill_ids)
    if not selected or not selected.issubset(ACTIVE_SKILLS):
        raise ValueError("investment_skill_selection_invalid")
    manifest = _manifest()
    skills = []
    for entry in manifest["skills"]:
        if entry["id"] in selected:
            skills.append({"id": entry["id"], "name": entry["id"], "label": entry["label"],
                "tier": entry["tier"], "instructions": _body(_read(entry["adapted_path"]), entry["id"]),
                "instructions_sha256": entry["adapted_sha256"], "source_commit": entry["source_commit"],
                "source_url": entry["source_url"], "source_sha256": entry["original_sha256"],
                "route_reason": "agent_selected:" + stage})
    result = {"profile": PROFILE, "adapter_version": ADAPTER_VERSION, "stage": stage,
              "instructions": INSTRUCTIONS, "skills": skills, "catalog_sha256": _hash(manifest),
              "available_skills": list(ACTIVE_SKILLS)}
    result["sha256"] = _hash(result)
    return result


def current_research_context(context):
    """Use the verified instructions and selection recorded for the originating decision."""
    validate_investment_skill_context(context)
    return context


def investment_skill_receipt(context):
    """Compact configuration evidence; it does not claim successful application."""
    validate_investment_skill_context(context)
    return {"profile": PROFILE, "adapter_version": ADAPTER_VERSION,
            "stage": context["stage"], "sha256": context["sha256"],
            "catalog_sha256": context["catalog_sha256"],
            "available_skills": deepcopy(context["available_skills"]),
            "skills": [{k: deepcopy(v) for k, v in s.items() if k != "instructions"}
                       for s in context["skills"]],
            "notice": "Loaded procedures, not proof of financial results or independent verification."}
