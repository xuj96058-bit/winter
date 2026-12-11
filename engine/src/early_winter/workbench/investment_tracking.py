"""Structured investment chat, public evidence, and the shared immutable ledger.

No thresholds are extracted from prose. Only the model's validated structured
conditions can enter the condition engine. No function here executes trades.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import re

from jsonschema import validate, ValidationError
from ..sector_conditions import condition_schema, validate_conditions, evaluate_conditions
from ..sector_opportunities import OpportunityStore, _hash, _sources


CONTRACT = "chat_investment_v1"
LOGIC = {"entry": "all", "invalidation": "any", "catalyst": "any"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _time(value):
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("tracking_time_requires_timezone")
    return parsed.astimezone(timezone.utc)


def investment_question(question):
    if not isinstance(question, str) or re.search(r"翻譯|翻译|translate|改寫|改写", question, re.I):
        return False
    if re.search(r"推[薦荐].{0,16}(書|书|教材|課程|课程)|recommend.{0,20}\b(books?|courses?|laptops?)\b", question, re.I):
        return False
    decision = re.search(r"投資建議|投资建议|推薦|推荐|怎[麼麽么]看|值得.{0,8}[買买投]|[買买賣卖]入|配置|加[倉仓]|減[倉仓]|未來.{0,12}[月週周]|未来.{0,12}[月周]|入場條件|入场条件|追[蹤踪].{0,8}[條条]件|investment advice|recommend|should.{0,12}(buy|sell|invest)|outlook", question, re.I)
    if not decision:
        return False
    finance = re.search(r"投資|投资|股票|個股|个股|美股|港股|板塊|板块|指數|指数|期貨|期货|半導體|半导体|公用事業|公用事业|電力|电力|黃金|黄金|原油|輝達|英偉達|英伟达|博通|\b(stock|equity|equities|index|indices|futures?|invest|investment|semiconductors?|utilities|ETF)\b", question, re.I)
    return bool(finance or mentioned_symbols(question) or requested_market_symbols(question))


def requested_market_symbols(question):
    """Unverified explicit tokens, subsequently checked against Yahoo metadata.

    A dollar/caret/futures marker is explicit. Bare uppercase tokens require
    finance or buy/sell context; ordinary English words are never uppercased.
    """
    explicit = re.findall(r"(?<![A-Za-z0-9])\$([A-Za-z][A-Za-z0-9.-]{0,11})(?![A-Za-z0-9.-])", question)
    explicit += re.findall(r"(?<![A-Za-z0-9])(?:\^[A-Z][A-Z0-9]{0,11}|[A-Z0-9]{1,8}=F)(?![A-Za-z0-9])", question)
    financial = re.search(r"股票|個股|个股|投資|投资|指數|指数|期貨|期货|股價|股价|值得.{0,8}[買买]|[買买賣卖]入|\b(stock|equity|investment|invest|ETF|shares|futures?|index|indices)\b|should.{0,12}(buy|sell)", question, re.I)
    stop = {"AI", "API", "ETF", "USD", "EPS", "PE", "PEG", "CEO", "CFO", "GDP", "CPI", "PCE", "YOY", "QOQ",
        "EV", "EBITDA", "EBIT", "FCF", "ROE", "ROA", "ROIC", "WACC", "DCF", "RSI", "MACD", "ATR", "CAGR", "NAV", "AUM", "TAM", "NTM", "LTM", "FY", "FY1", "FY2", "SEC", "FOMC", "US", "USA", "HK", "ADR",
        "BUY", "SELL", "HOLD", "WAIT", "WHAT", "WHEN", "WHICH", "SHOULD", "COULD", "WOULD", "THE", "AND", "FOR", "THIS", "THAT", "NOW", "NOT", "NEWS", "STOCK", "STOCKS", "SHARE", "SHARES", "INDEX", "FUTURE"}
    bare = re.findall(r"(?<![A-Za-z0-9.^=])[A-Z][A-Z0-9.-]{1,7}(?![A-Za-z0-9.^=])", question) if financial else []
    return list(dict.fromkeys([s.upper() for s in explicit] + [s for s in bare if s not in stop]))[:12]


def mentioned_symbols(question, instruments=None):
    """Resolve only exact public catalogue symbols; never invent a ticker."""
    if instruments is None:
        from ..investment_data import eligible_instruments
        instruments = eligible_instruments(_now())
    return [row["symbol"] for row in instruments if re.search(
        r"(?<![A-Za-z0-9.^=])" + re.escape(row["symbol"]) + r"(?![A-Za-z0-9.^=])", question, re.I)][:12]


def _s(n=1200, empty=False):
    return {"type": "string", "maxLength": n, **({} if empty else {"minLength": 1})}


def _obj(fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def response_schema(instruments):
    symbols = sorted({r["symbol"] for r in instruments})
    case = _obj({
        "case_id": {"type": ["string", "null"], "maxLength": 180},
        "topic_key": {**_s(60), "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$"},
        "title": _s(180), "proxy": {"type": "string", "enum": symbols},
        "asset_type": {"type": "string", "enum": ["stock", "etf", "future", "index"]},
        "sector": _s(80), "scope": _s(40), "theme": _s(120),
        "hypothesis": _s(1400), "investment_view": {"type": "string", "enum": ["bullish", "bearish", "neutral", "unknown"]},
        "action": {"type": "string", "enum": ["enter_probe", "enter", "add", "hold", "trim", "exit", "avoid", "wait"]},
        "action_reason": _s(1400), "comparison": _s(1400),
        "thesis_status": {"type": "string", "enum": ["supported", "weakened", "broken", "unclear"]},
        "horizon_days": {"type": "integer", "minimum": 1, "maximum": 180},
        "review_at": _s(64), "invalidation": _s(1200),
        "source_ids": {"type": "array", "items": _s(180), "minItems": 1, "maxItems": 24},
        "conditions": {"type": "array", "items": condition_schema(), "maxItems": 8},
        "condition_logic": _obj({role: {"type": "string", "enum": ["all", "any"]} for role in LOGIC}),
        "unmonitorable_conditions": {"type": "array", "items": _obj({"description": _s(1000), "missing_data": _s(1000),
            "role": {"type": "string", "enum": ["entry", "invalidation", "catalyst"]}, "required_for_entry": {"type": "boolean"}}), "maxItems": 8},
    })
    return _obj({"text": _s(18000), "recommendations": {"type": "array", "items": case, "maxItems": 3}})


def prepare_tracking_context(tracking_context=None, *, news_sources=(), symbols=(), include_fundamentals=True, as_of=None):
    from ..investment_data import eligible_instruments, pricing_source_rows
    from ..investment_fundamentals import fundamental_metric_catalog
    source = deepcopy(tracking_context or {})
    cutoff = as_of or source.get("as_of") or _now()
    instruments = source.get("instruments") or eligible_instruments(cutoff, source.get("instrument_catalog"))
    selected = list(dict.fromkeys(symbols or source.get("symbols") or list(source.get("pricing", {}))))[:12]
    unknown = [s for s in selected if not any(i["symbol"] == s for i in instruments)]
    if unknown and as_of is None:
        from ..investment_fundamentals import resolve_public_instruments
        resolved = resolve_public_instruments(unknown, catalog=instruments)
        instruments = list({r["symbol"]: r for r in [*instruments, *resolved.get("instruments", [])]}.values())
        source["instrument_gaps"] = resolved.get("gaps", [])
        cutoff = max([cutoff, resolved.get("effective_as_of") or _now()], key=_time)
    elif unknown:
        source["instrument_gaps"] = [{"symbol": s, "code": "not_in_point_in_time_catalogue"} for s in unknown]
    selected = [s for s in selected if any(i["symbol"] == s for i in instruments)]
    pricing = deepcopy(source.get("pricing", {}))
    if not pricing and selected and as_of is None:
        from ..investment_data import fetch_investment_prices, instrument_price_context, ROOT
        subset = [i for i in instruments if i["symbol"] in selected]
        prices, gaps = fetch_investment_prices(ROOT / "memory_training/private/chat_price_cache",
            as_of=cutoff, catalog={"instruments": subset})
        cutoff = max([cutoff, _now()], key=_time)
        pricing = instrument_price_context(prices, cutoff, {"instruments": subset})
        source["price_gaps"] = gaps
    rows = [*source.get("sources", []), *news_sources, *pricing_source_rows(pricing, cutoff)]
    observations = deepcopy(source.get("observations", []))
    catalogue_symbols = selected or [i["symbol"] for i in instruments if i.get("asset_type", "etf") in {"stock", "etf"}][:20]
    catalogue = deepcopy(source.get("metric_catalog") or [])
    if catalogue_symbols:
        catalogue.extend(fundamental_metric_catalog(catalogue_symbols, catalog=instruments))
    if include_fundamentals and selected and as_of is None:
        from ..investment_fundamentals import fetch_fundamental_evidence
        packet = fetch_fundamental_evidence(selected, **{**source.get("fundamental_options", {}), "catalog": instruments})
        rows.extend(packet.get("sources", [])); observations.extend(packet.get("observations", []))
        catalogue.extend(packet.get("metric_catalog", []))
        source["fundamental_coverage"] = packet.get("coverage", {})
        cutoff = packet.get("effective_as_of") or _now()
    for symbol, packet in pricing.items():
        values = packet.get("price_context", {})
        unit = packet.get("instrument", {}).get("quote_unit") or values.get("quote_unit") or values.get("currency") or "USD"
        if type(values.get("close")) in (int, float):
            observations.append({"metric": "close", "subject": symbol, "value": values["close"], "unit": unit,
                "source_id": packet["id"], "as_of": packet.get("measured_at",packet["as_of"]), "available_at": packet["as_of"]})
            catalogue.append({"metric": "close", "unit": unit, "kind": "threshold", "subjects": [symbol], "max_age_days": 7})
        for days, value in values.get("prior_calendar_day_price_returns_pct", {}).items():
            if type(value) not in (int, float):
                continue
            metric = "price_return_" + days + "d_pct"
            observations.append({"metric": metric, "subject": symbol, "value": value, "unit": "percent",
                "source_id": packet["id"], "as_of": packet.get("measured_at",packet["as_of"]), "available_at": packet["as_of"]})
            catalogue.append({"metric": metric, "unit": "percent", "kind": "threshold", "subjects": [symbol], "max_age_days": 7})
    cutoff = as_of or max([cutoff, _now()], key=_time)
    # Only this explicit public market channel is copied to tracking. Book
    # knowledge, original experiment notes and conversation history are excluded.
    normalized, excluded = _sources(rows, cutoff)
    observations = [o for o in observations if o.get("source_id") in normalized and max(_time(o["as_of"]), _time(o["available_at"])) <= _time(cutoff)]
    return {"as_of": cutoff, "instruments": instruments, "sources": list(normalized.values()),
        "observations": list({_hash(o): o for o in observations}.values()),
        "metric_catalog": list({_hash(m): m for m in catalogue}.values()),
        "previous_cases": deepcopy(source.get("previous_cases", [])),
        "excluded_future_source_ids": excluded, "fundamental_coverage": source.get("fundamental_coverage", {}),
        "price_gaps": source.get("price_gaps", {}), "instrument_gaps": source.get("instrument_gaps", [])}


def model_tracking_context(context):
    result = deepcopy(context)
    # The durable ledger retains full immutable snapshots. The model needs each
    # source's identity, dates, evidence and limitations, not acquisition hashes,
    # nested raw provider responses or duplicate instrument metadata. Keep every
    # supplied observation and metric definition intact, including actual values.
    source_fields = {"id", "title", "text", "url", "published_at", "available_at", "retrieved_at",
        "reconstruction", "provenance_status", "origin_id", "sectors", "entities", "entities_basis",
        "scope", "kind", "valuation_status", "price_status", "theme", "publication_basis",
        "publication_status", "original_published_at", "content_scope"}
    compact_sources = []
    for row in result["sources"]:
        compact = {k: v for k, v in row.items() if k in source_fields}
        compact["text"] = row["text"][:1600]
        if len(row["text"]) > 1600:
            compact["text_truncated"] = True
        provenance = row.get("provenance")
        if isinstance(provenance, dict):
            compact["provenance"] = {k: provenance[k] for k in ("kind", "provider", "acquisition") if k in provenance}
        compact_sources.append(compact)
    result["sources"] = compact_sources
    instrument_fields = {"symbol", "asset_type", "name", "sector", "scope", "theme", "exposure_description",
        "quote_unit", "execution_kind", "currency", "available_at", "verified_at", "source_url"}
    result["instruments"] = [{k: v for k, v in row.items() if k in instrument_fields} for row in result["instruments"]]
    previous_fields = {"case_id", "version", "topic_key", "title", "proxy", "asset_type", "sector", "scope", "theme",
        "hypothesis", "investment_view", "action", "action_reason", "comparison", "thesis_status", "horizon_days",
        "as_of", "review_at", "invalidation", "source_ids", "conditions", "condition_logic", "unmonitorable_conditions", "origin"}
    result["previous_cases"] = [{k: v for k, v in c.items() if k in previous_fields} for c in result.get("previous_cases", [])]
    result["instructions"] = (
        "Return text plus structured recommendations only for actual investment judgments. "
        "Use catalogue asset_type/sector/scope/theme exactly; indices and continuous futures may be directional references, not executable contracts. "
        "The text must agree with structured actions and conditions. Use only these PUBLIC market sources for recommendation fields; never copy private book prose. "
        "Cite canonical public source IDs in source_ids (news aliases may be used in text). "
        "Use condition_schema exactly. Only metric_catalog subject/unit/kind combinations are monitorable; do not invent a feed or guess thresholds from prose. "
        "Missing numerical data is not zero. A documented fundamental_snapshot_available/status event can monitor actual missing-data arrival without inventing its value. "
        "Place unsupported narrative criteria in unmonitorable_conditions. Choose meaningful future review_at and expires_at within horizon_days. "
        "Default condition_logic entry=all, invalidation=any,catalyst=any; choose another explicitly only with a stated reason. "
        "New cases use case_id=null; updates must preserve provided case_id/topic_key. Reconsider ranking, thesis, action and conditions after new evidence; no forced action change. "
        "Do not claim enrollment or background monitoring before the application returns its actual receipt."
    )
    if len(json.dumps(result, ensure_ascii=False)) > 65000:
        raise ValueError("tracking_context_exceeds_limit")
    return result


def _admit(recommendations, context, *, chat_id, message_id, previous=None):
    from ..sector_conditions import evaluate_condition_groups
    from ..sector_service import _public_market_source
    cutoff = context["as_of"]
    if _time(cutoff) > datetime.now(timezone.utc) + timedelta(seconds=2):
        raise ValueError("tracking_decision_time_is_future")
    sources = {r["id"]: r for r in context["sources"]}
    instruments = {r["symbol"]: r for r in context["instruments"]}
    existing = {c["case_id"]: c for c in (previous or context.get("previous_cases", []))}
    admitted, seen = [], set()
    for raw in recommendations:
        validate({"text": "validated", "recommendations": [raw]}, response_schema(context["instruments"]))
        item = deepcopy(raw); instrument = instruments[item["proxy"]]
        if any(item.get(k) != instrument.get(k, "etf" if k == "asset_type" else None) for k in ("asset_type", "sector", "scope", "theme")):
            raise ValueError("tracking_instrument_mapping_mismatch")
        review = _time(item["review_at"])
        if not _time(cutoff) < review <= _time(cutoff) + timedelta(days=item["horizon_days"]):
            raise ValueError("tracking_review_outside_horizon")
        if not set(item["source_ids"]) <= sources.keys():
            raise ValueError("tracking_unknown_source")
        if any(not _public_market_source(sources[sid]) for sid in item["source_ids"]):
            raise ValueError("tracking_nonpublic_source")
        validate_conditions(item["conditions"], cutoff, item["horizon_days"])
        monitorable, unsupported = [], deepcopy(item["unmonitorable_conditions"])
        for condition in item["conditions"]:
            supported = any(condition["metric"] == m.get("metric") and condition["unit"] == m.get("unit")
                and condition["kind"] == m.get("kind") and condition["subject"] in m.get("subjects", [])
                for m in context["metric_catalog"])
            if supported:
                monitorable.append(condition)
            else:
                unsupported.append({"description": condition["description"], "missing_data": "未連接此 metric/subject/unit/kind 資料組合。",
                    "role": condition["role"], "required_for_entry": condition["role"] == "entry", "proposed_condition": condition})
        item["model_conditions"] = deepcopy(item["conditions"])
        item["conditions"], item["unmonitorable_conditions"] = monitorable, unsupported
        prior = existing.get(item["case_id"]) if item["case_id"] else None
        if item["case_id"] and prior is None:
            raise ValueError("tracking_unknown_case")
        if prior:
            if item["topic_key"] != prior["topic_key"] or item["sector"] != prior["sector"]:
                raise ValueError("tracking_case_identity_changed")
            item["origin"] = deepcopy(prior["origin"])
        else:
            item["case_id"] = "chat:" + _hash(chat_id)[:16] + ":" + item["sector"] + ":" + item["topic_key"]
            item["origin"] = {"kind": "agent_chat", "chat_id": str(chat_id), "message_id": str(message_id)}
        if item["case_id"] in seen:
            raise ValueError("duplicate_tracking_case")
        seen.add(item["case_id"])
        item.update(as_of=cutoff, admission_contract=CONTRACT, instrument_snapshot=deepcopy(instrument),
            recommendation_kind="research_not_order", rank=len(admitted) + 1)
        checks = evaluate_conditions(item, context["observations"], cutoff, source_ids=set(sources))
        groups = evaluate_condition_groups(item, checks)
        item["condition_results"], item["condition_groups"] = checks, groups
        item["intended_action"] = item["action"]
        reasons = []
        blocked = any(g["role"] == "entry" and g["condition_ids"] and g["status"] != "met" for g in groups)
        if blocked:
            reasons.append("entry_conditions_not_met")
        if any(u.get("role") == "entry" and u.get("required_for_entry") for u in unsupported):
            reasons.append("required_entry_data_unavailable")
        if any(g["role"] == "invalidation" and g["condition_ids"] and g["status"] == "met" for g in groups):
            item["thesis_status"] = "broken"
            reasons.append("invalidation_triggered")
        if item["action"] in {"enter", "enter_probe", "add"} and (item["investment_view"] != "bullish" or item["thesis_status"] == "broken"):
            reasons.append("action_contradicts_thesis")
        if item["action"] in {"enter", "enter_probe", "add"} and reasons:
            item["action"] = "wait"
        item["actionability_reasons"] = reasons
        if instrument.get("execution_kind") in {"directional_reference", "continuous_reference"}:
            item["execution_limit"] = "方向研究；未指定可執行證券或到期合約，不代表下單指示。"
        item["direction"] = "overweight" if item["action"] in {"enter", "enter_probe", "add"} else "underweight" if item["action"] in {"trim", "exit", "avoid"} else "observe"
        item["status"] = "conditional_recommendation" if item["action"] == "wait" else "recommended"
        item["source_ids"] = sorted(set(item["source_ids"]) | {s for c in checks for s in c.get("source_ids", [])})
        if any(not _public_market_source(sources[sid]) for sid in item["source_ids"]):
            raise ValueError("tracking_nonpublic_condition_observation")
        admitted.append(item)
    return admitted


def register_chat_investment(store_or_path, response, *, chat_id, message_id, as_of=None):
    payload = response.get("tracking_payload")
    if not payload:
        return {"status": "not_registered", "reason": response.get("tracking_error") or "本次沒有結構化投資建議。", "cases": []}
    if not isinstance(chat_id, str) or not chat_id.strip() or message_id is None or isinstance(message_id, bool) or not str(message_id).strip():
        return {"status": "not_registered", "reason": "缺少已保存的對話／訊息識別碼。", "cases": []}
    opened = not isinstance(store_or_path, OpportunityStore)
    store = OpportunityStore(store_or_path) if opened else store_or_path
    try:
        context = deepcopy(payload["context"])
        if as_of is not None:
            context["as_of"] = as_of
        origin = {"kind": "agent_chat", "chat_id": str(chat_id), "message_id": str(message_id)}
        cycle_id = "chat-register-" + _hash(origin)
        if prior := store.get_cycle(cycle_id):
            return _registration_receipt(prior, reused=True)
        cases = _admit(payload["recommendations"], context, chat_id=chat_id, message_id=message_id,
            previous=store.latest(context["as_of"]))
        if not cases:
            return {"status": "not_registered", "reason": "本次沒有需追蹤的投資建議。", "cases": []}
        sources = {r["id"]: r for r in context["sources"]}
        result = {"cycle_id": cycle_id, "as_of": context["as_of"], "mode": "investment_chat", "status": "completed",
            "research_profile": "investment_v2", "model_calls": 0, "origin": origin,
            "condition_checks": [], "sector_reviews": [], "admission_contract": CONTRACT}
        store._reserve(cycle_id, context["as_of"], {"origin": origin, "payload_sha256": _hash(payload), "admission_contract": CONTRACT})
        saved = store._finish(cycle_id, result, cases, sources, {"kind": "public_market_evidence_only", "private_book_text_copied": False})
        return _registration_receipt(saved)
    except (ValueError, KeyError, TypeError, ValidationError) as error:
        return {"status": "not_registered", "reason": "invalid_tracking_response_schema" if isinstance(error, ValidationError) else str(error), "cases": []}
    finally:
        if opened:
            store.close()


def _registration_receipt(result, reused=False):
    return {"status": "registered" if result.get("status") == "completed" else "unresolved",
        "cycle_id": result.get("cycle_id"), "reused": reused,
        "cases": [{k: c.get(k) for k in ("case_id", "version", "title", "proxy", "asset_type", "action", "intended_action", "actionability_reasons", "review_at", "conditions", "condition_logic", "unmonitorable_conditions", "origin")}
            for c in result.get("candidates", [])]}


def registration_text(receipt, *, output_language="zh-Hant"):
    if output_language == "en":
        if receipt.get("status") != "registered":
            reason = receipt.get("reason") or "Check the tracking status."
            reasons = {
                "本次沒有結構化投資建議。": "This reply contains no structured investment recommendation.",
                "缺少已保存的對話／訊息識別碼。": "The saved conversation or message ID is missing.",
                "本次沒有需追蹤的投資建議。": "This reply contains no investment recommendation to track.",
            }
            return "Tracking conditions were not registered. " + str(reasons.get(reason, reason))
        details = []
        for case in receipt["cases"]:
            line = (f"{case['proxy']} (version {case['version']}) has {len(case['conditions'])} monitorable "
                    f"conditions and {len(case['unmonitorable_conditions'])} awaiting data. Next review: {case['review_at']}.")
            if case["action"] != case["intended_action"]:
                reasons = ", ".join(value.replace("_", " ") for value in case.get("actionability_reasons", []))
                line += f" The checks changed the proposed action from {case['intended_action']} to {case['action']} ({reasons})."
            details.append(line)
        return "Investment tracking registered. " + " ".join(details) + " The tracking service checks conditions and reviews recommendations. It does not place trades."
    if receipt.get("status") != "registered":
        return "條件尚未登記：" + str(receipt.get("reason") or "請查看追蹤狀態。")
    lines = []
    for c in receipt["cases"]:
        line = f"{c['proxy']}，版本 {c['version']}，{len(c['conditions'])} 個可監測條件，{len(c['unmonitorable_conditions'])} 個待接資料條件，覆核 {c['review_at']}"
        if c["action"] != c["intended_action"]:
            line += f"；模型原建議 {c['intended_action']}，條件核對後記為 {c['action']}（" + ", ".join(c.get("actionability_reasons", [])) + "）"
        lines.append(line)
    return "已登記投資追蹤：" + "；".join(lines) + "。條件檢查及重評由已啟動的追蹤服務執行，不會自動交易。"


def list_tracked_subjects(path, as_of=None):
    with OpportunityStore(path) as store:
        cases = [c for c in store.latest(as_of) if c.get("origin", {}).get("kind") == "agent_chat"]
    return sorted({s for c in cases for s in [c.get("proxy"), *(x.get("subject") for x in c.get("conditions", []))] if isinstance(s, str) and s})


def refresh_due_chat_recommendations(store_or_path, due_reviews, *, sources, observations, as_of, model,
                                     metric_catalog=None, instrument_catalog=None, budget_scope=None):
    from ..investment_data import eligible_instruments
    from ..investment_skills import build_investment_skill_context
    from ..sector_advice import tracking_evaluation_scope
    from .research_api import BudgetExceeded
    if budget_scope is None:
        budget_scope = getattr(getattr(model, "budget", None), "path", None)
    budget_scope = str(budget_scope) if isinstance(budget_scope, (str, Path)) else None
    opened = not isinstance(store_or_path, OpportunityStore)
    store = OpportunityStore(store_or_path) if opened else store_or_path
    try:
        cases = [store.get_case(r["case_id"]) for r in due_reviews]
        cases = [c for c in cases if c and c.get("origin", {}).get("kind") == "agent_chat"
            and any(r["case_id"] == c["case_id"] and r.get("version", c["version"]) == c["version"] for r in due_reviews)]
        cases = list({c["case_id"]: c for c in cases}.values())[:3]
        if not cases:
            return {"status": "no_due_chat_cases", "model_calls": 0, "candidates": []}
        from ..sector_service import _public_market_source
        unsafe = [c["case_id"] for c in cases if c.get("admission_contract") != CONTRACT
            or any(not _public_market_source(s) for s in c.get("source_snapshots", {}).values())]
        if unsafe or any(not _public_market_source(s) for s in sources):
            return {"status": "blocked_nonpublic_source", "model_calls": 0, "candidates": [],
                "case_ids": unsafe, "reason": "公開資料追蹤不能帶入未確認為公開市場來源的既有內容。"}
        normalized, _ = _sources(sources, as_of)
        for c in cases:
            for sid, source in c.get("source_snapshots", {}).items():
                normalized.setdefault(sid, source)
        instruments = eligible_instruments(as_of, instrument_catalog)
        by_symbol = {r["symbol"]: r for r in instruments}
        for c in cases:
            snapshot = c.get("instrument_snapshot")
            if isinstance(snapshot, dict) and snapshot.get("symbol") not in by_symbol:
                for row in eligible_instruments(as_of, [snapshot]):
                    by_symbol[row["symbol"]] = row
        context = {"as_of": as_of, "sources": list(normalized.values()), "observations": observations,
            "instruments": list(by_symbol.values()), "metric_catalog": metric_catalog or [],
            "previous_cases": cases}
        evaluation_scope, scope_notice = tracking_evaluation_scope(cases)
        context.update(tracking_only=True,evaluation_scope=deepcopy(evaluation_scope),scope_notice=scope_notice)
        canonical_due = [{k: r[k] for k in ("case_id", "version", "pending_check_ids") if k in r}
            for r in due_reviews if r["case_id"] in {c["case_id"] for c in cases}]
        seal = {"versions": [(c["case_id"], c["version"]) for c in cases], "due": canonical_due,
            "sources": {sid: _hash(s) for sid, s in normalized.items()}, "observations": observations,
            "budget_scope": budget_scope,"evaluation_scope":evaluation_scope}
        cycle_id = "chat-reassess-" + _hash(seal)
        if existing := store.get_cycle(cycle_id):
            return {**existing, "reused": True, "model_calls": 0}
        blocked = [c for c in store.cycles() if c.get("status") in {"failed", "started_unresolved"}
            and (c.get("admission_contract") == CONTRACT or c.get("receipt", {}).get("admission_contract") == CONTRACT)]
        if blocked:
            return {"status": "blocked_previous_failure", "model_calls": 0, "candidates": [],
                "reason": "上次對話重評未完成，請先檢查其收據；不自動重送。", "blocked_cycle_ids": [c["cycle_id"] for c in blocked]}
        deferred = [c for c in store.cycles() if c.get("status") == "deferred_budget"
            and c.get("admission_contract") == CONTRACT
            and (budget_scope is None or c.get("budget_scope") == budget_scope)]
        if deferred:
            return {"status": "deferred_budget", "model_calls": 0, "candidates": [],
                "budget_scope": budget_scope, "provider_request_submitted": False,
                "reason": "本預算期間已達上限，保留待重評條件；下個已配置預算期間再檢查。",
                "deferred_cycle_ids": [c["cycle_id"] for c in deferred]}
        payload = model_tracking_context(context)
        payload["due_reviews"] = [{
            **{k: r[k] for k in ("case_id", "version", "due_reasons", "pending_check_ids", "condition_groups", "source_ids") if k in r},
            "condition_results": [{k: v for k, v in c.items() if k in
                {"condition_id", "role", "status", "reason", "on_trigger", "source_ids"}}
                for c in r.get("condition_results", [])]}
            for r in due_reviews if r["case_id"] in {c["case_id"] for c in cases}]
        payload["skill_instructions"] = build_investment_skill_context("reassess", sources=list(normalized.values()), candidates=cases)
        payload["instructions"] += " Reassess EVERY due case and return the same case_id/topic_key. Explain the new evidence's effect; action may remain unchanged with an updated reason. This is tracking_only: reassess only evaluation_scope. Do not globally rank, downgrade or overrule omitted cases; any comparison/ranking is local to these supplied targets. Absence of a valuation, holdings or issuer report from this bounded packet is not evidence that the system lacks it. State that other cases were not reassessed this round; name any evidence gap as a gap in this packet, not the whole system."
        store._reserve(cycle_id, as_of, {"admission_contract": CONTRACT, "seal": seal})
        result = {"cycle_id": cycle_id, "as_of": as_of, "mode": "investment_chat_reassessment", "status": "failed",
            "research_profile": "investment_v2", "model_calls": 1, "condition_checks": due_reviews,
            "sector_reviews": [], "admission_contract": CONTRACT, "private_book_text_copied": False,
            "budget_scope": budget_scope,"evaluation_scope":deepcopy(evaluation_scope),"scope_notice":scope_notice}
        try:
            output = model(stage="chat_reassess", payload=payload, schema=response_schema(context["instruments"]))
            validate(output, response_schema(context["instruments"]))
            new = _admit(output["recommendations"], context, chat_id="", message_id="", previous=cases)
            if {c["case_id"] for c in new} != {c["case_id"] for c in cases}:
                raise ValueError("due_chat_cases_must_be_reassessed")
            for candidate in new:
                candidate.update(evaluation_scope=deepcopy(evaluation_scope),scope_notice=scope_notice)
            result.update(status="completed", summary=output["text"])
            return store._finish(cycle_id, result, new, normalized, {"kind": "public_skills", "private_book_text_copied": False})
        except Exception as error:
            result["error_type"] = type(error).__name__
            # Only the native channel's explicit pre-reservation proof qualifies.
            # A bare budget error (e.g. after transport/settlement) remains failed.
            if isinstance(error, BudgetExceeded) and getattr(error, "request_submitted", None) is False:
                result.update(status="deferred_budget", model_calls=0, provider_request_submitted=False,
                    budget_scope=getattr(error, "budget_scope", None) or budget_scope,
                    retry_policy="next_configured_budget_period_only",
                    reason="模型請求尚未送出；本期間預算不足，保留條件等待下個已配置預算期間。")
            # Record the failure immutably; a repeated seal returns it without a new request.
            return store._finish(cycle_id, result, [], normalized, {})
    finally:
        if opened:
            store.close()
