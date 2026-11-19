"""Bounded sector discovery, evidence follow-up and immutable thesis revisions.

Models and evidence retrieval are injected. This module never reads credentials,
starts a worker, trades, or opens an external connection. Methodology is supplied
before discovery and is never accepted as historical market evidence.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from .research_engine import _source_families

SECTORS = {"information_technology": "XLK", "financials": "XLF", "health_care": "XLV",
    "industrials": "XLI", "energy": "XLE", "materials": "XLB", "consumer_staples": "XLP",
    "consumer_discretionary": "XLY", "utilities": "XLU", "real_estate": "XLRE",
    "communication_services": "XLC"}
VERSION = 2
MAX_NEWS = 1000
KNOWN_PROVENANCE = {"official_original", "official_excerpt", "attributed_summary", "verified_original", "market_data"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _time(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone_required")
    return result.astimezone(timezone.utc)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, maximum=3000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError("invalid_text")
    return value.strip()


def _strings(value, maximum=30):
    if not isinstance(value, list) or len(value) > maximum or any(not isinstance(v, str) or not v for v in value):
        raise ValueError("invalid_string_list")
    if len(set(value)) != len(value):
        raise ValueError("duplicate_list_item")
    return value


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _s(limit=2000):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def _a(items, maximum=12):
    return {"type": "array", "items": items, "maxItems": maximum}


def _enum(*values):
    return {"type": "string", "enum": list(values)}


REFS = _a(_s(160), 12)
CLAIM = _object({"claim": _s(), "evidence_ids": REFS})
OPPORTUNITY_SCHEMA = _object({
    "sector": _enum(*SECTORS), "topic_key": {**_s(80), "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$",
        "description": "Stable lowercase ASCII words separated by hyphens, e.g. demand-capacity-conversion. Reuse the existing key for the same mechanism."},
    "title": _s(200), "hypothesis": _s(),
    "mechanism": _s(), "direction": _enum("overweight", "underweight", "observe"),
    "horizon_days": {"type": "integer", "minimum": 30, "maximum": 180}, "proxy": _enum(*SECTORS.values()),
    "support": _a(CLAIM, 6),
    "counterarguments": _a(_object({"claim": _s(), "evidence_ids": REFS, "kind": _enum("observed", "hypothesis")}), 4),
    "pricing": _object({"assessment": _s(), "source_ids": REFS, "valuation_status": _enum("available", "partial", "unknown")}),
    "breadth": _object({"scope": _enum("sector_data", "multiple_issuers", "single_issuer", "unknown"),
                          "evidence_ids": REFS, "explanation": _s()}),
    "method_applications": _a(_object({"method_id": _s(100), "application": _s(), "evidence_ids": REFS}), 4),
    "invalidation": _s(),
    "evidence_questions": _a(_object({"question": _s(700), "purpose": _enum("breadth", "pricing", "counter", "mechanism")}), 2),
})
DISCOVERY_SCHEMA = _object({"opportunities": _a(OPPORTUNITY_SCHEMA, 2),
    "sector_reviews": _a(_object({"sector": _enum(*SECTORS), "assessment": _enum("no_signal", "watch", "needs_research"),
                                    "reason": _s(), "source_ids": REFS}), 11), "summary": _s(2000)})


def _validate(value, schema):
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) != set(schema["properties"]):
            raise ValueError("invalid_model_object_fields")
        for key, spec in schema["properties"].items():
            _validate(value[key], spec)
    elif kind == "array":
        if not isinstance(value, list) or not schema.get("minItems", 0) <= len(value) <= schema["maxItems"]:
            raise ValueError("invalid_model_array")
        for item in value:
            _validate(item, schema["items"])
    elif kind == "string":
        _text(value, schema.get("maxLength", 3000))
        if "enum" in schema and value not in schema["enum"]:
            raise ValueError("invalid_model_enum")
    elif kind == "integer":
        if type(value) is not int or not schema["minimum"] <= value <= schema["maximum"]:
            raise ValueError("invalid_model_integer")


def _sources(rows, as_of):
    cutoff, result, excluded = _time(as_of), {}, []
    if not isinstance(rows, (list, tuple)):
        raise ValueError("sources_must_be_list")
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("invalid_source")
        row = deepcopy(raw)
        ident = _text(row.get("id"), 160)
        available = _time(row.get("available_at") or row.get("as_of"))
        publication = row.get("published_at")
        if not publication and row.get("published_date"):
            publication = str(row["published_date"])[:10] + "T00:00:00+00:00"
        published = _time(publication or available.isoformat())
        if max(available, published) > cutoff:
            excluded.append(ident)
            continue
        if available < published:
            raise ValueError("available_before_publication")
        capture = row.get("retrieved_at") or row.get("captured_at")
        if capture and _time(capture) > cutoff and not row.get("reconstruction"):
            raise ValueError("later_capture_requires_explicit_reconstruction")
        if row.get("publication_precision") == "date" and available.date() <= published.date():
            raise ValueError("date_only_requires_next_day_availability")
        text = row.get("text") or row.get("body") or row.get("content")
        text = _text(text, 24000)
        url = row.get("url") or row.get("canonical_url") or ""
        parsed = urlsplit(url)
        if url and (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password):
            raise ValueError("invalid_source_url")
        provenance = row.get("provenance", "unknown")
        quality = row.get("provenance_status") or row.get("quality") or (provenance.get("kind") if isinstance(provenance, dict) else "unknown")
        sectors = row.get("sectors") or row.get("impacted_sectors") or ([row["sector"]] if row.get("sector") in SECTORS else [])
        _strings(sectors, 11)
        if any(s not in SECTORS for s in sectors):
            raise ValueError("unknown_source_sector")
        entities = row.get("entities") or ([row["company"]] if row.get("company") else row.get("tickers") or [])
        if isinstance(entities, str):
            entities = [entities]
        _strings(entities)
        normalized = {"id": ident, "title": str(row.get("title", ident))[:500], "text": text,
            "url": url, "published_at": published.isoformat(), "available_at": available.isoformat(),
            "retrieved_at": capture, "reconstruction": bool(row.get("reconstruction")),
            "provenance": provenance, "provenance_status": quality, "origin_id": row.get("origin_id") or row.get("original_source_id") or url,
            "sectors": sectors, "entities": entities, "scope": row.get("scope", "company" if entities else "unknown"),
            "kind": row.get("kind", "news"), "valuation_status": row.get("valuation_status", "unknown"),
            "price_status": row.get("price_status", "unknown"), "body_sha256": hashlib.sha256(text.encode()).hexdigest()}
        entity_basis = row.get("entities_basis")
        if not entity_basis and isinstance(provenance, dict):
            upstream = provenance.get("upstream", {})
            entity_basis = provenance.get("entities_basis") or (upstream.get("entities_basis") if isinstance(upstream, dict) else None)
            # Older broker snapshots predate the explicit field but carry this
            # unambiguous Yahoo feed provenance. Preserve their original IDs.
            if not entity_basis and provenance.get("provider") == "yahoo" and provenance.get("acquisition") == "live_news_broker":
                entity_basis = "queried_symbol_not_verified_article_mentions"
        if entity_basis:
            normalized["entities_basis"] = str(entity_basis)[:120]
        if row.get("theme"):
            normalized["theme"] = str(row["theme"])[:120]
        if "publication_basis" in row:
            for key in ("publication_basis", "publication_status", "original_published_at", "content_scope", "provider"):
                if key in row:
                    normalized[key] = deepcopy(row[key])
        if ident in result and result[ident] != normalized:
            raise ValueError("conflicting_duplicate_source_id")
        result[ident] = normalized
    if len(result) > MAX_NEWS:
        raise ValueError("source_limit_exceeded")
    return result, excluded


def _pricing_sources(pricing, as_of):
    rows = []
    for sector, packet in (pricing or {}).items():
        if sector not in SECTORS or not isinstance(packet, dict):
            raise ValueError("invalid_pricing_packet")
        moment = packet.get("as_of")
        if not moment or _time(moment) > _time(as_of):
            raise ValueError("future_or_undated_pricing")
        if packet.get("proxy", SECTORS[sector]) != SECTORS[sector]:
            raise ValueError("pricing_proxy_mismatch")
        period = packet.get("period")
        if period and (len(period) != 2 or period[0] > period[1] or period[1] >= _time(as_of).date().isoformat()):
            raise ValueError("pricing_period_not_past")
        text = packet.get("text") or packet.get("price_context")
        if not isinstance(text, str):
            text = _json(text or {"gap": "No known historical price context"})
        row = {**packet, "id": packet.get("id") or packet.get("source_id") or "P_" + SECTORS[sector] + "_" + moment[:10],
            "sector": sector, "scope": "sector", "kind": "pricing", "text": text,
            "published_at": moment, "available_at": moment,
            "provenance_status": packet.get("provenance_status", "market_data" if packet.get("provenance") else "unknown")}
        rows.append(row)
    return rows


def _methods(context, validator):
    if not isinstance(context, dict) or not isinstance(context.get("methods"), list):
        raise ValueError("method_context_required_before_discovery")
    if validator is None:
        from .sector_knowledge import validate_method_context
        validator = validate_method_context
    if validator(context) is False:
        raise ValueError("method_context_verification_failed")
    cards = {}
    for card in context["methods"]:
        ident = _text(card.get("id"), 100)
        if ident in cards:
            raise ValueError("duplicate_method_id")
        _text(card.get("text"), 24000)
        cards[ident] = deepcopy(card)
    if not cards:
        raise ValueError("no_eligible_method_cards")
    receipt = {"temporal_basis": context.get("temporal_basis"), "mode": context.get("mode"),
        "receipt": deepcopy(context.get("receipt", {})), "not_market_evidence": True,
        "methods": [{k: card[k] for k in ("id", "source_id", "source_ids", "revision", "content_sha256") if k in card}
                    for card in cards.values()]}
    receipt["context_sha256"] = _hash(context)
    return cards, receipt


def _refs(ids, sources):
    _strings(ids, 12)
    if any(ident not in sources for ident in ids):
        raise ValueError("unavailable_or_method_cited_as_event_fact")


def _known(row):
    return row["provenance_status"] in KNOWN_PROVENANCE and bool(row["url"])


def _bounded_sources(sources, mandatory=(), priority=(), queries=None):
    """Up to16 news excerpts plus all11 small sector-price packets."""
    selected_news = []
    def add(ident):
        if ident in sources and sources[ident]["kind"] != "pricing" and ident not in selected_news and len(selected_news) < 16:
            selected_news.append(ident)
    for ident in mandatory:
        add(ident)
    for ident in priority:
        add(ident)
    ordered = sorted(sources.values(), key=lambda r: (r["available_at"], r["id"]), reverse=True)
    newest_news = max((r["available_at"] for r in ordered if r["kind"] != "pricing"), default=None)
    for row in ordered:
        if row["kind"] != "pricing" and row["available_at"] == newest_news:
            add(row["id"])
    represented = set()
    # A macro article tagged to every sector does not replace company diversity.
    for row in ordered:
        if row["kind"] != "pricing" and row["scope"] == "company" and (not row["sectors"] or set(row["sectors"]) - represented):
            add(row["id"])
            if row["id"] in selected_news:
                represented.update(row["sectors"])
    for row in ordered:
        if row["kind"] != "pricing":
            add(row["id"])
    price_ids, price_sectors = [], set()
    for ident in [*mandatory, *(r["id"] for r in ordered)]:
        row = sources.get(ident)
        if row and row["kind"] == "pricing" and set(row["sectors"]) - price_sectors and len(price_ids) < 11:
            price_ids.append(ident)
            price_sectors.update(row["sectors"])
    selected = selected_news + price_ids
    result = {}
    for ident in selected:
        text, offset = sources[ident]["text"], 0
        query = (queries or {}).get(ident, "").casefold()
        stop = {"what", "when", "which", "find", "does", "with", "from", "that", "this", "sector", "evidence", "source", "independent", "official", "current"}
        terms = set(re.findall(r"[a-z][a-z0-9_-]{3,}", query)) - stop
        if terms and len(text) > 2000:
            positions = {max(0, match.start() - 400) for term in terms for match in re.finditer(re.escape(term), text.casefold())}
            if positions:
                offset = max(sorted(positions), key=lambda pos: (sum(term in text[pos:pos + 2000].casefold() for term in terms), -pos))
        # Compact only the model view. Full normalized provenance and body hashes
        # stay in sources and the immutable cycle/case snapshots.
        row = {key: deepcopy(sources[ident][key]) for key in (
            "id", "title", "url", "published_at", "available_at", "retrieved_at", "reconstruction",
            "provenance_status", "origin_id", "sectors", "entities", "scope", "kind", "valuation_status", "price_status")}
        row["title"] = row["title"][:200]
        result[ident] = {**row, "text": text[offset:offset + 2000], "excerpt_offset": offset,
            "source_excerpt": len(text) > 2000, "full_text_chars": len(text)}
    return result


def _bounded_payload(payload):
    """Leave room for provider schema/protocol overhead under the shared budget."""
    value = deepcopy(payload)
    if len(_json(value).encode("utf-8")) > 85000:
        for row in value["sources"]:
            if row["kind"] != "pricing":
                row["text"] = row["text"][:1000]
                row["source_excerpt"] = len(row["text"]) < row["full_text_chars"]
        for row in value.get("previous_hypotheses", []):
            for key in ("hypothesis", "mechanism", "invalidation"):
                row[key] = row[key][:240]
        value["context_compaction_notice"] = "Source excerpts shortened to at most1000characters; prior-thesis summaries are at most240characters. Full immutable receipts are retained. Methods were not truncated."
    if len(_json(value).encode("utf-8")) > 90000:
        raise ValueError("bounded_context_byte_limit")
    return value


def _portfolio_context(value, as_of):
    """Bound the optional past-only portfolio snapshot supplied by the caller."""
    if value is None:
        return None
    allowed = {"as_of", "cash", "nav", "holdings", "execution_policy", "initial_capital", "currency"}
    if not isinstance(value, dict) or set(value) - allowed or not {"cash", "nav", "holdings", "execution_policy"} <= set(value):
        raise ValueError("invalid_portfolio_context")
    if "as_of" in value and _time(value["as_of"]) > _time(as_of):
        raise ValueError("future_portfolio_context")
    for key in ("cash", "nav", "initial_capital"):
        if key in value and (type(value[key]) not in {int, float} or not math.isfinite(value[key]) or value[key] < 0):
            raise ValueError("invalid_portfolio_value")
    if not isinstance(value["holdings"], (dict, list)) or not isinstance(value["execution_policy"], (dict, str)):
        raise ValueError("invalid_portfolio_context")
    try:
        encoded = _json(value)
    except (TypeError, ValueError):
        raise ValueError("invalid_portfolio_context") from None
    from .workbench.research_harness import _safe_text
    _safe_text(encoded, 20000)
    if len(encoded.encode("utf-8")) > 20000:
        raise ValueError("portfolio_context_too_large")
    return json.loads(encoded)


def _research_configuration(model, requested_profile):
    from .sector_skills import build_skill_context, skill_receipt, validate_profile
    declared = getattr(model, "research_profile", None)
    profile = validate_profile(requested_profile if requested_profile is not None else declared or "baseline")
    if declared is not None and declared != profile:
        raise ValueError("sector_model_profile_mismatch")
    context = build_skill_context(profile)
    config = getattr(model, "configuration_receipt", None)
    if config is None:
        config = {"profile": profile, "skills_sha256": context["sha256"],
                  "model": "injected_model", "skill_receipt": skill_receipt(context)}
        config["sha256"] = _hash(config)
    elif (not isinstance(config, dict) or config.get("profile") != profile
          or config.get("skills_sha256") != context["sha256"]
          or config.get("sha256") != _hash({k: v for k, v in config.items() if k != "sha256"})):
        raise ValueError("sector_model_configuration_changed")
    return profile, context, deepcopy(config)


def _admit(output, sources, cards, followups, monthly_review, *, research_profile="baseline", as_of=None):
    from .sector_skills import discovery_schema, validate_candidate_reasoning
    _validate(output, discovery_schema(DISCOVERY_SCHEMA, research_profile))
    opportunities, keys = [], set()
    families = _source_families(list(sources.values()))
    for raw in output["opportunities"]:
        item = deepcopy(raw)
        sector = item["sector"]
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", item["topic_key"]):
            raise ValueError("topic_key_requires_stable_lowercase_slug")
        key = (sector, item["topic_key"])
        if key in keys or item["proxy"] != SECTORS[sector]:
            raise ValueError("duplicate_topic_or_wrong_sector_proxy")
        keys.add(key)
        if not item["support"] or not item["method_applications"]:
            raise ValueError("lead_requires_support_and_actual_method_application")
        for claim in [*item["support"], *item["counterarguments"]]:
            _refs(claim["evidence_ids"], sources)
            if not claim["evidence_ids"] and claim.get("kind") != "hypothesis":
                raise ValueError("factual_claim_requires_source")
        for app in item["method_applications"]:
            if app["method_id"] not in cards:
                raise ValueError("method_not_retrieved")
            _refs(app["evidence_ids"], sources)
            if not app["evidence_ids"] or app["application"].strip() in {app["method_id"], cards[app["method_id"]].get("title")}:
                raise ValueError("method_application_must_explain_actual_evidence")
        skill_source_ids = (validate_candidate_reasoning(item, as_of=as_of, available_source_ids=set(sources))
                            if research_profile == "skills_v1" else [])
        _refs(item["breadth"]["evidence_ids"], sources)
        _refs(item["pricing"]["source_ids"], sources)
        support_ids = sorted({sid for claim in item["support"] for sid in claim["evidence_ids"]})
        counter_ids = sorted({sid for claim in item["counterarguments"] for sid in claim["evidence_ids"]})
        relevant = [sources[sid] for sid in item["breadth"]["evidence_ids"]
                    if _known(sources[sid]) and sources[sid]["kind"] != "pricing"]
        issuer_rows = [row for row in relevant if row["scope"] == "company"]
        entities = {entity.casefold() for row in issuer_rows for entity in row["entities"]}
        family_count = len({families[row["id"]] for row in relevant})
        issuer_family_count = len({families[row["id"]] for row in issuer_rows})
        broad = (item["breadth"]["scope"] == "sector_data" and any(r["scope"] == "sector" and sector in r["sectors"] for r in relevant)
                 or item["breadth"]["scope"] == "multiple_issuers" and len(entities) >= 2 and issuer_family_count >= 2)
        inferred_cross_sector = bool(relevant) and any(sector not in r["sectors"] for r in relevant)
        pricing_rows = [sources[sid] for sid in item["pricing"]["source_ids"]]
        known_price = any(r["kind"] == "pricing" and r["price_status"] == "known" and sector in r["sectors"] and _known(r) for r in pricing_rows)
        checked_counter = any(_known(sources[sid]) for sid in counter_ids)
        counter_search = any(f["sector"] == sector and f["purpose"] == "counter" and f["status"] == "completed" for f in followups)
        declared_counter = bool(item["counterarguments"]) and all(c["kind"] == "hypothesis" for c in item["counterarguments"])
        reasons = []
        if not any(_known(sources[sid]) and sources[sid]["kind"] != "pricing" for sid in support_ids):
            reasons.append("support_provenance_unverified")
        if not broad:
            reasons.append("sector_breadth_not_established")
        if not known_price:
            reasons.append("known_sector_pricing_missing")
        if not checked_counter and not (counter_search and declared_counter):
            reasons.append("counterevidence_not_examined")
        if item["pricing"]["valuation_status"] != "unknown" and not any(r["valuation_status"] in {"partial", "available"} for r in pricing_rows):
            reasons.append("valuation_claim_not_supported")
        intended = item["direction"]
        if intended != "observe" and reasons:
            item["direction"] = "observe"
        item.update(case_id="sector:" + sector + ":" + item["topic_key"], intended_direction=intended,
            status="directional" if item["direction"] != "observe" else "research_lead" if reasons else "watch",
            gate_reasons=reasons, support_ids=support_ids, counter_ids=counter_ids,
            source_ids=sorted(set(support_ids + counter_ids + item["pricing"]["source_ids"] + item["breadth"]["evidence_ids"] +
                [sid for app in item["method_applications"] for sid in app["evidence_ids"]] + skill_source_ids)),
            breadth_receipt={"distinct_entities": sorted(entities), "independent_source_families": family_count,
                             "sector_data_available": any(r["scope"] == "sector" and sector in r["sectors"] for r in relevant),
                             "cross_sector_exposure_model_inferred": inferred_cross_sector},
            limitations=["Directional evidence gates are structural checks, not independent verification of causal claims."] +
                (["The reasoning critique is a same-model self-check, not an independent evaluator."] if research_profile == "skills_v1" else []) +
                (["Cross-sector exposure is model inferred from the cited mechanism; source classification was not rewritten or independently verified."] if inferred_cross_sector else []) +
                (["Valuation remains unknown; this is not a verified fair-value claim."] if item["pricing"]["valuation_status"] == "unknown" else []))
        opportunities.append(item)
    reviews, sectors = [], set()
    for row in output["sector_reviews"]:
        if row["sector"] in sectors:
            raise ValueError("duplicate_sector_review")
        sectors.add(row["sector"])
        _refs(row["source_ids"], sources)
        reviews.append(deepcopy(row))
    if monthly_review and sectors != set(SECTORS):
        raise ValueError("monthly_review_requires_all_11_sectors")
    return opportunities, reviews


class OpportunityStore:
    """Explicit-path SQLite ledger. Revisions/results/reviews are append-only."""
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS sector_cycles(id TEXT PRIMARY KEY,as_of TEXT NOT NULL,input_hash TEXT NOT NULL,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sector_cycle_results(cycle_id TEXT PRIMARY KEY,body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sector_revisions(case_id TEXT NOT NULL,version INTEGER NOT NULL,as_of TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(case_id,version));
            CREATE TABLE IF NOT EXISTS sector_reviews(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,version INTEGER NOT NULL,observed_at TEXT NOT NULL,body TEXT NOT NULL);
        """)
        for table in ("sector_cycles", "sector_cycle_results", "sector_revisions", "sector_reviews"):
            for action in ("UPDATE", "DELETE"):
                self.connection.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable_sector_ledger'); END")
        self.connection.commit()

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def get_case(self, case_id, version=None):
        query = "SELECT body FROM sector_revisions WHERE case_id=?"
        args = [case_id]
        if version is not None:
            query += " AND version=?"
            args.append(version)
        row = self.connection.execute(query + " ORDER BY version DESC LIMIT 1", args).fetchone()
        return json.loads(row[0]) if row else None

    def history(self, case_id):
        return [json.loads(r[0]) for r in self.connection.execute("SELECT body FROM sector_revisions WHERE case_id=? ORDER BY version", (case_id,))]

    def latest(self, as_of=None):
        result = {}
        for row in self.connection.execute("SELECT case_id,as_of,body FROM sector_revisions ORDER BY version"):
            if as_of is None or _time(row["as_of"]) <= _time(as_of):
                result[row["case_id"]] = json.loads(row["body"])
        return sorted(result.values(), key=lambda r: (r["sector"], r["topic_key"]))

    def get_cycle(self, cycle_id):
        row = self.connection.execute("SELECT body FROM sector_cycle_results WHERE cycle_id=?", (cycle_id,)).fetchone()
        if row:
            return json.loads(row[0])
        row = self.connection.execute("SELECT body FROM sector_cycles WHERE id=?", (cycle_id,)).fetchone()
        return {"cycle_id": cycle_id, "status": "started_unresolved", "receipt": json.loads(row[0])} if row else None

    def cycles(self):
        return [self.get_cycle(row[0]) for row in self.connection.execute("SELECT id FROM sector_cycles ORDER BY as_of,id")]

    def _reserve(self, cycle_id, as_of, receipt):
        with self.connection:
            self.connection.execute("INSERT INTO sector_cycles VALUES(?,?,?,?)", (cycle_id, as_of, _hash(receipt), _json(receipt)))

    def _finish(self, cycle_id, result, candidates, sources, method_receipt):
        saved = []
        with self.connection:
            for item in candidates:
                previous = self.get_case(item["case_id"])
                if previous and _time(previous["as_of"]) > _time(result["as_of"]):
                    raise ValueError("revision_clock_cannot_move_backwards")
                version = previous["version"] + 1 if previous else 1
                record = {**item, "version": version, "previous_version": previous["version"] if previous else None,
                    "previous_direction": previous["direction"] if previous else None, "as_of": result["as_of"],
                    "registered_at": _now(), "cycle_id": cycle_id, "mode": result["mode"],
                    "source_snapshots": {sid: sources[sid] for sid in item["source_ids"]},
                    "source_hashes": {sid: _hash(sources[sid]) for sid in item["source_ids"]}, "method_receipt": method_receipt,
                    "research_profile": result.get("research_profile", "baseline"),
                    "research_configuration": deepcopy(result.get("research_configuration", {})),
                    "skill_receipt": deepcopy(result.get("skill_receipt", {}))}
                record["revision_sha256"] = _hash(record)
                self.connection.execute("INSERT INTO sector_revisions VALUES(?,?,?,?)", (record["case_id"], version, result["as_of"], _json(record)))
                saved.append(record)
            result["candidates"] = saved
            self.connection.execute("INSERT INTO sector_cycle_results VALUES(?,?)", (cycle_id, _json(result)))
        return result

    def record_review(self, case_id, version, review):
        case = self.get_case(case_id, version)
        if not case or not isinstance(review, dict):
            raise ValueError("review_case_not_found")
        observed = _time(review.get("observed_at"))
        if observed < _time(case["as_of"]) or observed > datetime.now(timezone.utc):
            raise ValueError("invalid_review_time")
        status = review.get("status", "provisional")
        if status not in {"provisional", "final"}:
            raise ValueError("invalid_review_status")
        maturity = _time(review.get("matured_at", observed.isoformat()))
        if status == "final" and (maturity > observed or maturity < _time(case["as_of"]) + timedelta(days=case["horizon_days"])):
            raise ValueError("review_not_matured")
        _text(review.get("lesson"), 6000)
        sources, excluded = _sources(review.get("sources", []), observed.isoformat())
        if excluded or not sources:
            raise ValueError("review_requires_available_outcome_sources")
        record = {**deepcopy(review), "sources": list(sources.values()), "case_id": case_id, "version": version,
            "observed_at": observed.isoformat(), "status": status, "original_direction": case["direction"],
            "original_horizon_days": case["horizon_days"], "original_proxy": case["proxy"]}
        identifier = _hash(record)
        existing = self.connection.execute("SELECT body FROM sector_reviews WHERE id=?", (identifier,)).fetchone()
        if existing:
            return json.loads(existing[0])
        record.update(review_id=identifier, recorded_at=_now())
        with self.connection:
            self.connection.execute("INSERT INTO sector_reviews VALUES(?,?,?,?,?)", (identifier, case_id, version, observed.isoformat(), _json(record)))
        return record

    def reviews(self, case_id):
        return [json.loads(r[0]) for r in self.connection.execute("SELECT body FROM sector_reviews WHERE case_id=? ORDER BY observed_at,id", (case_id,))]

    def monthly_report(self, month):
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("invalid_month")
        cycles = [c for c in self.cycles() if c.get("as_of", "").startswith(month) and c.get("status") == "completed"]
        rows = []
        for sector in SECTORS:
            cases = [r for c in cycles for r in c.get("candidates", []) if r["sector"] == sector]
            reviews = [r for c in cycles for r in c.get("sector_reviews", []) if r["sector"] == sector]
            rows.append({"sector": sector, "proxy": SECTORS[sector], "candidate_revisions": len(cases),
                "direction_counts": dict(Counter(r["direction"] for r in cases)), "explicit_reviews": reviews,
                "source_ids": sorted({sid for r in cases for sid in r["source_ids"]} | {sid for r in reviews for sid in r["source_ids"]}),
                "coverage": "reviewed" if cases or reviews else "not_assessed",
                "gap": "" if cases or reviews else "No explicit sector assessment in this month; not counted as a no-action decision."})
        return {"month": month, "sectors": rows, "complete": all(r["coverage"] == "reviewed" for r in rows)}


def run_cycle(news, as_of, model, method_context, store, evidence_search=None, pricing=None,
              max_followups=2, monthly_review=False, method_validator=None,
              research_profile=None, portfolio_context=None, instrument_catalog=None,
              observations=None, due_reviews=None):
    """Discover with real methods first, follow selected gaps, reassess, then freeze.

    Callable contract: model(stage='discover'|'reassess',payload=dict,schema=dict).
    evidence_search(question=str,as_of=str,sector=str) -> list or {sources:list}.
    Root must bind method_validator to its configured read-only knowledge path.
    """
    chosen_profile = research_profile or getattr(model, "research_profile", "baseline")
    if chosen_profile == "investment_v2":
        from .sector_advice import run_investment_cycle
        return run_investment_cycle(news, as_of, model, method_context, store, pricing=pricing,
            instrument_catalog=instrument_catalog, observations=observations, due_reviews=due_reviews,
            monthly_review=monthly_review, method_validator=method_validator,
            evidence_search=evidence_search, max_followups=max_followups, portfolio_context=portfolio_context)
    cutoff = _time(as_of)
    if cutoff > datetime.now(timezone.utc) or type(max_followups) is not int or not 0 <= max_followups <= 2:
        raise ValueError("invalid_cycle_bounds")
    as_of = cutoff.isoformat()
    if not isinstance(store, OpportunityStore) or not callable(model) or type(monthly_review) is not bool:
        raise ValueError("invalid_cycle_dependencies")
    from .sector_skills import discovery_schema, skill_receipt
    profile, skill_context, configuration = _research_configuration(model, research_profile)
    schema = discovery_schema(DISCOVERY_SCHEMA, profile)
    portfolio = _portfolio_context(portfolio_context, as_of)
    cards, method_receipt = _methods(method_context, method_validator)
    trigger_ids = sorted({r["id"] for r in news if isinstance(r, dict) and r.get("is_trigger")})
    sources, excluded = _sources([*news, *_pricing_sources(pricing, as_of)], as_of)
    if set(cards) & set(sources):
        raise ValueError("method_and_fact_id_collision")
    mode = "historical_replay" if cutoff < datetime.now(timezone.utc) - timedelta(hours=24) else "prospective"
    identity = {"version": VERSION, "as_of": as_of, "source_hashes": {k: _hash(v) for k, v in sorted(sources.items())},
        "method_context_sha256": method_receipt["context_sha256"], "monthly_review": monthly_review,
        "trigger_source_ids": trigger_ids,
        "research_configuration_sha256": configuration["sha256"],
        "max_followups": max_followups, "search_enabled": evidence_search is not None}
    if portfolio is not None:
        identity["portfolio_context_sha256"] = _hash(portfolio)
    cycle_id = "sector-cycle-" + _hash(identity)[:32]
    existing = store.get_cycle(cycle_id)
    if existing:
        return {**existing, "reused": True}
    latest = store.latest(as_of)
    current_views = _bounded_sources(sources, priority=trigger_ids)
    current_news = [r for r in current_views.values() if r["kind"] != "pricing"]
    current_sectors = {s for r in current_news for s in r["sectors"]}
    current_terms = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{3,}", " ".join(r["title"] + " " + r["text"] for r in current_news).casefold()))
    def relevance(case):
        words = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{3,}", (case["topic_key"] + " " + case["mechanism"] + " " + case["hypothesis"]).casefold()))
        return (case["sector"] in current_sectors, len(words & current_terms), case["as_of"], case["case_id"])
    latest = sorted(latest, key=relevance, reverse=True)
    topic_index = {}
    for case in latest[:100]:
        topic_index.setdefault(case["sector"], []).append(case["topic_key"])
    case_ranks = {c["case_id"]: i for i, c in enumerate(latest)}
    memory = [r for case in latest for r in store.reviews(case["case_id"])
              if r["status"] == "final" and _time(r["observed_at"]) <= cutoff]
    memory.sort(key=lambda r: (case_ranks[r["case_id"]], -_time(r["observed_at"]).timestamp()))
    receipt = {**identity, "mode": mode, "created_at": _now(), "excluded_future_source_ids": excluded,
               "method_receipt": method_receipt, "source_snapshots": sources,
               "research_configuration": configuration, "skill_receipt": skill_receipt(skill_context)}
    store._reserve(cycle_id, as_of, receipt)
    payload = {"as_of": as_of, "mode": mode, "sectors_and_proxies": SECTORS,
        "methods": [{k: c[k] for k in ("id", "title", "text", "source_id", "revision", "content_sha256", "role") if k in c} for c in cards.values()],
        "method_temporal_basis": method_context.get("temporal_basis"),
        "methods_are_not_event_evidence": True, "sources": list(current_views.values()),
        "source_coverage": {"eligible_archive_count": len(sources), "news_displayed_limit": 16, "sector_price_limit": 11,
                            "excerpt_char_limit": 2000, "trigger_source_ids": trigger_ids,
                            "excerpt_notice": "Text is an exact slice of the supplied record; provenance_status distinguishes original excerpts and attributed summaries. Only displayed text is evidence; omitted text requires follow-up. Full provenance remains in immutable receipts."},
        "previous_hypotheses": [{k: (c[k][:240] if k in {"hypothesis", "mechanism", "invalidation"} else c[k]) for k in ("case_id", "sector", "topic_key", "hypothesis", "mechanism", "direction", "as_of", "invalidation")} for c in latest[:6]],
        "topic_index": topic_index,
        "topic_index_coverage": {"total_topics": len(latest), "displayed": min(len(latest), 100), "truncated": len(latest) > 100},
        "matured_reviews": [{k: (r[k][:800] if isinstance(r[k], str) else r[k]) for k in ("case_id", "version", "observed_at", "lesson", "original_direction")} for r in memory[:8]],
        "monthly_review": monthly_review,
        "instructions": "Use retrieved analyst methods BEFORE proposing at most two sector opportunities, prioritizing the most material changes. Find changed economic mechanisms; do not use fixed sector-winner templates. Final investment scope is sectors, while issuers are evidence. A single credible event may create an unverified research lead. Explain actual method applications, stronger counterarguments, pricing limits, and up to two specific follow-up questions per candidate. support and method_applications must each be nonempty and cite displayed sourceIDs. Reuse the existing lowercase-hyphen topic_key from the sector-grouped topic_index when updating the same sector/mechanism; six relevant prior hypotheses are summarized. Choose a30–180day horizon. Unknown valuation need not block a carefully qualified direction if breadth, pricing and counterevidence support it; current prices/past returns alone are not available valuation or consensus. Never use methods or historical case outcomes as current market facts. Never invent quotes, consensus, valuation, scores or missing data. Observing is valid; no trade quota. Monthly review requires an explicit review of every sector. Do not claim semantic verification or method calculations were executed."}
    if profile != "baseline":
        for previous, case in zip(payload["previous_hypotheses"], latest[:6]):
            for key in ("fundamental_direction", "confidence", "review_at", "action_condition"):
                if key in case:
                    previous[key] = (case[key][:240] if isinstance(case[key], str) else deepcopy(case[key]))
            for key in ("main_scenario", "alternative_scenario"):
                if key in case:
                    previous[key] = {**deepcopy(case[key]), "explanation": case[key]["explanation"][:240]}
        payload["research_skills"] = skill_receipt(skill_context)
        # Real SectorModel composes these instructions into its system prompt.
        # Injected adapters receive them explicitly rather than silently ignoring skills.
        if getattr(model, "configuration_receipt", None) is None:
            payload["skill_instructions"] = {"instructions": skill_context["instructions"], "skills": skill_context["skills"]}
    if portfolio is not None:
        payload["portfolio_context"] = portfolio
        payload["portfolio_instructions"] = (
            "Use this as_of portfolio snapshot and its execution_policy when selecting allocation actions. "
            "An overweight direction requests the stated target allocation at the next permitted execution; "
            "underweight reduces an existing holding under that policy; observe leaves holdings unchanged. "
            "Do not assume a short position, leverage or a fill at the decision-time price. "
            "Cash is permitted. No trade is required; explain the evidence and applicable action conditions.")
    result = {"cycle_id": cycle_id, "as_of": as_of, "mode": mode, "status": "failed", "reused": False,
              "candidates": [], "sector_reviews": [], "followups": [], "errors": [], "model_calls": 0,
              "reassessment": {"performed": False, "reason": "followup_disabled" if evidence_search is None else "no_followup_questions",
                               "added_source_ids": [], "changed_source_ids": []},
              "method_receipt": method_receipt, "excluded_future_source_ids": excluded}
    result.update(research_profile=profile, research_configuration=configuration,
                  skill_receipt=skill_receipt(skill_context))
    if portfolio is not None:
        result["portfolio_context_sha256"] = _hash(portfolio)
    stage = "discover"
    try:
        payload = _bounded_payload(payload)
        result["model_calls"] += 1
        initial = model(stage="discover", payload=deepcopy(payload), schema=deepcopy(schema))
        visible = {r["id"]: r for r in payload["sources"]}
        preliminary, reviews = _admit(initial, visible, cards, [], monthly_review, research_profile=profile, as_of=as_of)
        result.update(initial_discovery=deepcopy(initial), initial_source_ids=sorted(visible),
                      initial_source_hashes={k: _hash(v) for k, v in visible.items()},
                      initial_source_views={k: {"offset": v.get("excerpt_offset", 0), "chars": len(v["text"]), "text_sha256": hashlib.sha256(v["text"].encode()).hexdigest()} for k, v in visible.items()})
        if evidence_search:
            questions, seen_questions = [], set()
            for candidate in preliminary:
                for question in candidate["evidence_questions"]:
                    identity = (candidate["sector"], question["question"].strip().casefold())
                    if identity not in seen_questions and len(questions) < max_followups:
                        questions.append((candidate["sector"], question))
                        seen_questions.add(identity)
            for sector, question in questions:
                receipt = {"sector": sector, "purpose": question["purpose"], "question": question["question"],
                           "status": "failed", "source_ids": [], "excluded_future_source_ids": []}
                try:
                    found = evidence_search(question=question["question"], as_of=as_of, sector=sector)
                    raw = found.get("sources", []) if isinstance(found, dict) else found
                    if isinstance(found, dict) and found.get("status") in {"failed", "error", "unknown"}:
                        raise ValueError("followup_provider_failed")
                    admitted, future = _sources(raw, as_of)
                    if set(admitted) & set(cards):
                        raise ValueError("followup_method_fact_id_collision")
                    for ident, row in admitted.items():
                        if ident in sources and sources[ident] != row:
                            raise ValueError("followup_source_conflict")
                    if len(sources) + len(set(admitted) - set(sources)) > MAX_NEWS:
                        raise ValueError("followup_source_limit")
                    sources.update(admitted)
                    receipt.update(status="completed", source_ids=sorted(admitted), excluded_future_source_ids=future,
                                   source_hashes={k: _hash(v) for k, v in admitted.items()})
                except Exception:
                    receipt["error"] = "followup_failed_or_invalid_sources_no_retry"
                result["followups"].append(receipt)
            if questions:
                required = sorted({sid for c in preliminary for sid in c["source_ids"]})
                new_ids = [sid for f in result["followups"] for sid in f["source_ids"] if sid not in visible]
                source_queries = {sid: f["question"] for f in result["followups"] for sid in f["source_ids"]}
                proposed = _bounded_sources(sources, mandatory=required, priority=new_ids, queries=source_queries)
                def delta(views):
                    return (sorted(set(views) - set(visible)),
                        sorted(sid for sid in set(views) & set(visible)
                               if (views[sid]["text"], views[sid]["excerpt_offset"]) !=
                                  (visible[sid]["text"], visible[sid]["excerpt_offset"])))
                added, changed = delta(proposed) if source_queries else ([], [])
                if added or changed:
                    proposed_payload = _bounded_payload({**payload, "sources": list(proposed.values()),
                        "initial_discovery": initial, "followup_receipts": result["followups"]})
                    proposed = {r["id"]: r for r in proposed_payload["sources"]}
                    added, changed = delta(proposed)
                result["reassessment"] = {"performed": bool(added or changed),
                    "reason": "visible_source_evidence_changed" if added or changed else "no_visible_source_evidence_change",
                    "added_source_ids": added, "changed_source_ids": changed}
                if added or changed:
                    stage = "reassess"
                    result["model_calls"] += 1
                    payload, visible = proposed_payload, proposed
                    final = model(stage="reassess", payload=deepcopy(payload), schema=deepcopy(schema))
                else:
                    # Keep the exact original paid view. Search receipts may
                    # still affect structural admission without another model call.
                    final = initial
            else:
                final = initial
        else:
            final = initial
        candidates, reviews = _admit(final, visible, cards, result["followups"], monthly_review,
                                     research_profile=profile, as_of=as_of)
        result.update(status="completed", sector_reviews=reviews, summary=final["summary"],
                      final_discovery=deepcopy(final),
                      model_visible_source_ids=sorted(visible), model_visible_source_hashes={k: _hash(v) for k, v in visible.items()},
                      final_source_views={k: {"offset": v.get("excerpt_offset", 0), "chars": len(v["text"]), "text_sha256": hashlib.sha256(v["text"].encode()).hexdigest()} for k, v in visible.items()},
                      final_source_hashes={k: _hash(v) for k, v in sorted(sources.items())})
        return store._finish(cycle_id, result, candidates, sources, method_receipt)
    except Exception as error:
        result.update(status="failed", uncertain_request=not isinstance(error, ValueError),
                      errors=[{"stage": stage, "code": str(error) if isinstance(error, ValueError) and re.fullmatch(r"[a-z0-9_]+", str(error)) else "model_or_persistence_failed_no_retry"}])
        return store._finish(cycle_id, result, [], sources, method_receipt)


def review_case(store, case_id, version, review):
    return store.record_review(case_id, version, review)
