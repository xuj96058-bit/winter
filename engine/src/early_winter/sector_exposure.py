"""Quoted exposure claims for unclassified inbox evidence, without rewriting it.

An exact quote validates what the model saw, not the economic interpretation.
Cross-sector transmission remains an explicit inference requiring independently
sourced entities. Original provider classifications and snapshots are preserved.
"""
from __future__ import annotations

import re
from jsonschema import ValidationError, validate

from .sector_opportunities import SECTORS, _known


def exposure_schema():
    """One audited breadth.coverage claim; non-applicable fields stay empty."""
    fields = {
        "source_id": {"type":"string", "minLength":1, "maxLength":160},
        "quote": {"type":"string", "minLength":16, "maxLength":2000},
        "scope": {"type":"string", "enum":["sector", "theme", "company", "index", "future"]},
        "sector": {"type":"string", "enum":[*SECTORS, "multi_asset"]},
        "theme": {"type":"string", "maxLength":120},
        "entity": {"type":"string", "maxLength":160},
        "relationship": {"type":"string", "enum":["direct", "cross_sector_transmission"]},
    }
    return {"type":"object", "properties":fields, "required":list(fields), "additionalProperties":False}


def _canonical(value):
    return " ".join(str(value).split()).casefold()


def _business_source(source):
    return _known(source) and source.get("kind") not in {"pricing", "market_quote", "outcome", "method"}


def _queried_entities_only(source):
    provenance = source.get("provenance", {})
    upstream = provenance.get("upstream", {}) if isinstance(provenance, dict) else {}
    basis = source.get("entities_basis") or (provenance.get("entities_basis") if isinstance(provenance, dict) else None)
    basis = basis or (upstream.get("entities_basis") if isinstance(upstream, dict) else None)
    return basis in {"queried_symbol_only", "queried_symbol_not_verified_article_mentions"}


def _quoted_entity(claim, source):
    entity = _canonical(claim["entity"])
    if not entity:
        raise ValueError("exposure_company_requires_named_entity")
    if _queried_entities_only(source):
        # A feed label is not article evidence. Keep actual quoted names usable,
        # including a different company appearing in the requested ticker feed.
        if not re.search(r"(?<![a-z0-9])" + re.escape(entity) + r"(?![a-z0-9])", _canonical(claim["quote"])):
            raise ValueError("exposure_entity_not_in_evidence")
        return entity
    entities = {_canonical(e) for e in source.get("entities", []) if _canonical(e)}
    if entity in entities:
        return entity
    # A displayed name can resolve to a single supplied ticker, but two aliases
    # of that ticker must never count as two independently corroborated issuers.
    if entity not in _canonical(claim["quote"]):
        raise ValueError("exposure_entity_not_in_evidence")
    if len(entities) == 1 and source.get("scope") == "company":
        return next(iter(entities))
    if entities and source.get("scope") == "company":
        raise ValueError("exposure_entity_metadata_conflict")
    return entity


def _direct_conflicts(claim, source):
    ranks = {"company":0, "theme":1, "sector":2}
    scope = source.get("scope", "unknown")
    if scope in ranks and claim["scope"] in ranks and ranks[claim["scope"]] > ranks[scope]:
        raise ValueError("exposure_scope_metadata_conflict")
    if source.get("sectors") and claim["sector"] not in source["sectors"]:
        raise ValueError("exposure_sector_metadata_conflict")
    if source.get("theme") and _canonical(claim["theme"]) != _canonical(source["theme"]):
        raise ValueError("exposure_theme_metadata_conflict")
    if claim["scope"] == "theme" and not claim["theme"].strip():
        raise ValueError("exposure_theme_required")


def _enough_issuers(rows):
    # Count canonical entities and independent source families, never article count.
    return len({row["entity"] for row in rows if row["entity"]}) >= 2 and \
        len({row["family"] for row in rows if row["family"]}) >= 2


def assess_exposure(item, sources, families):
    """Return metadata/quoted breadth receipts; never mutate source classifications.

    Direct coverage describes the source. Cross-sector coverage describes the
    target recommendation exposure and needs two quoted entities from two source
    families. Quote checks are syntactic; transmission semantics remain inference.
    """
    breadth = item.get("breadth", {})
    ids = breadth.get("evidence_ids", [])
    if not isinstance(ids, list) or any(sid not in sources for sid in ids):
        raise ValueError("exposure_source_unavailable")
    coverage = breadth.get("coverage", [])
    if not isinstance(coverage, list) or len(coverage) > 6:
        raise ValueError("invalid_exposure_coverage")
    target_sector, target_scope = item["sector"], item["scope"]
    target_theme = _canonical(item.get("theme", ""))
    if target_scope in {"company", "index", "future"}:
        # A single-issuer thesis needs evidence for that issuer, not evidence
        # spanning two other companies as a broad-sector thesis would require.
        target = _canonical(item.get("proxy", ""))
        direct = [sid for sid in ids if _business_source(sources[sid])
                  and not _queried_entities_only(sources[sid])
                  and target in {_canonical(e) for e in sources[sid].get("entities", [])}
                  and sources[sid].get("scope") in {target_scope, "company"}]
        receipts = []
        for claim in coverage:
            validate(claim, exposure_schema())
            if claim["source_id"] not in ids:
                raise ValueError("exposure_source_not_cited")
            source = sources[claim["source_id"]]
            if claim["quote"] not in source["text"]:
                raise ValueError("exposure_quote_not_in_source")
            entity = _quoted_entity(claim, source)
            matched = (claim["relationship"] == "direct" and claim["scope"] == target_scope
                       and entity in {target, target_theme})
            receipts.append({**claim, "supports_target": matched})
            if matched and _business_source(source):
                direct.append(claim["source_id"])
        return {"established": bool(direct), "basis": "direct_instrument_evidence" if direct else "insufficient_exposure_evidence",
                "inferred": bool(receipts), "source_ids": sorted(set(direct)),
                "direct_entity_count": int(bool(direct)), "cross_sector_entity_count": 0,
                "cross_sector_family_count": 0, "receipts": receipts,
                "notice": "Issuer or product evidence; not a claim about the whole sector or executable contract."}
    receipts, broad_metadata, issuer_metadata, broad_claims, issuer_claims, cross_claims = [], [], [], [], [], []
    for sid in ids:
        source = sources[sid]
        if not _business_source(source) or target_sector not in source.get("sectors", []):
            continue
        theme_matches = target_scope == "sector" or _canonical(source.get("theme", "")) == target_theme
        if ((target_scope == "sector" and source.get("scope") == "sector") or
                (target_scope == "theme" and source.get("scope") == "theme" and theme_matches)):
            broad_metadata.append(sid)
        if source.get("scope") == "company" and theme_matches and not _queried_entities_only(source):
            issuer_metadata.extend({"source_id":sid, "entity":_canonical(e), "family":families.get(sid)}
                                   for e in source.get("entities", []) if _canonical(e))
    for claim in coverage:
        try:
            validate(claim, exposure_schema())
        except ValidationError:
            raise ValueError("invalid_exposure_claim") from None
        sid = claim["source_id"]
        if sid not in sources or sid not in ids:
            raise ValueError("exposure_source_not_cited")
        source = sources[sid]
        if not _business_source(source):
            raise ValueError("exposure_requires_business_evidence")
        if not claim["quote"].strip() or claim["quote"] not in source["text"]:
            raise ValueError("exposure_quote_not_in_visible_source")
        same_target = claim["sector"] == target_sector and (target_scope == "sector" or
                       _canonical(claim["theme"]) == target_theme)
        entity = _quoted_entity(claim, source) if claim["scope"] == "company" else ""
        receipt = {**claim, "canonical_entity":entity, "source_scope":source.get("scope", "unknown"),
            "source_sectors":list(source.get("sectors", [])), "source_theme":source.get("theme", ""),
            "source_family":families.get(sid), "quote_verified":True, "semantics_verified":False,
            "classification":"quoted_model_inference", "supports_target":False}
        if claim["relationship"] == "direct":
            _direct_conflicts(claim, source)
            if same_target:
                if claim["scope"] == target_scope:
                    broad_claims.append(sid)
                    receipt["supports_target"] = True
                elif claim["scope"] == "company":
                    issuer_claims.append({"source_id":sid, "entity":entity, "family":families.get(sid)})
                    receipt["supports_target"] = True
        else:
            if claim["scope"] != "company" or not entity:
                raise ValueError("cross_sector_requires_quoted_entity")
            if same_target:
                cross_claims.append({"source_id":sid, "entity":entity, "family":families.get(sid)})
                receipt["supports_target"] = True
        receipts.append(receipt)
    metadata_issuers = _enough_issuers(issuer_metadata)
    direct_issuers = _enough_issuers([*issuer_metadata, *issuer_claims])
    cross_issuers = _enough_issuers(cross_claims)
    basis = ("provided_sector_or_theme_metadata" if broad_metadata else
             "provided_independent_issuers" if metadata_issuers else
             "quoted_direct_coverage" if broad_claims else
             "quoted_independent_issuers" if direct_issuers else
             "quoted_cross_sector_transmission" if cross_issuers else
             "insufficient_exposure_evidence")
    established = basis != "insufficient_exposure_evidence"
    return {"established":established, "basis":basis,
        "inferred":established and basis.startswith("quoted_"),
        "source_ids":sorted(set(broad_metadata + [r["source_id"] for r in issuer_metadata] +
                                [r["source_id"] for r in receipts])),
        "direct_entity_count":len({r["entity"] for r in [*issuer_metadata, *issuer_claims]}),
        "cross_sector_entity_count":len({r["entity"] for r in cross_claims}),
        "cross_sector_family_count":len({r["family"] for r in cross_claims if r["family"]}),
        "receipts":receipts,
        "notice":"Exact quotes and provenance checked; exposure classification and economic transmission remain model inference."}
