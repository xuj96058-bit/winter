"""Offline research leads, explicit financial scenarios, and evidence-led reviews.

This module never calls a remote model, reads credentials, or executes supplied formulas.
Rules propose questions, not verified causal links or investment recommendations.
Numeric quote checks are mechanical; an analyst must still verify the meaning.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone, date, time
from decimal import Decimal, InvalidOperation
import hashlib
import re
from urllib.parse import urlsplit, urlunsplit


SECTORS = {"ai_infrastructure", "consumer_retail"}
ENGINE_VERSION = 1
_RATIO = "ratio"
_BASE_FIELDS = {"base_revenue", "exposed_share", "comparable_share", "base_gross_margin"}
_AI_FIELDS = {
    "base_revenue": "money", "exposed_share": "share", "demand_growth": "growth",
    "realization_rate": "share", "incremental_margin": "share",
    "incremental_opex": "money", "incremental_capex": "money",
    "incremental_working_capital": "money",
}
_RETAIL_FIELDS = {
    "base_revenue": "money", "comparable_share": "share", "traffic_growth": "growth",
    "ticket_growth": "growth", "new_space_growth": "growth", "base_gross_margin": "share",
    "gross_margin_change": "margin_change", "incremental_opex": "money",
    "incremental_capex": "money", "incremental_working_capital": "money",
}
_SCALE = {"thousand": Decimal(1000), "million": Decimal(10**6),
          "billion": Decimal(10**9), "trillion": Decimal(10**12),
          "千": Decimal(1000), "萬": Decimal(10000), "万": Decimal(10000),
          "億": Decimal(10**8), "亿": Decimal(10**8), "兆": Decimal(10**12)}
_NUMBER = re.compile(r"(?<![\w.])([+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?:\s*(%|percent|thousand|million|billion|trillion|千|萬|万|億|亿|兆))?", re.I)


def _time(value, label="timestamp"):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an ISO timestamp with timezone")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"invalid {label}") from None
    if result.tzinfo is None:
        raise ValueError(f"{label} requires timezone")
    return result.astimezone(timezone.utc)


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{label} must be a finite number, not text or boolean")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"invalid {label}") from None
    if not result.is_finite() or abs(result) > Decimal("1e24"):
        raise ValueError(f"{label} must be finite and within supported magnitude")
    return result


def _normal_url(source):
    url = str(source.get("url") or "")
    parsed = urlsplit(url)
    # A fragment does not create an independent source. Tracking query strings
    # are deliberately discarded; provenance should prefer an explicit origin ID.
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", ""))


def _source_families(sources):
    """Treat either a common original release or common URL as one origin."""
    parents = {}

    def find(key):
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for source in sources:
        identity = ("id", source["id"])
        keys = [identity]
        if source.get("origin_id"):
            keys.append(("origin", str(source["origin_id"])))
        if _normal_url(source):
            keys.append(("url", _normal_url(source)))
        text = str(source.get("text") or source.get("content") or "").strip()
        if text:
            keys.append(("text", hashlib.sha256(text.encode("utf-8")).hexdigest()))
        for key in keys:
            parents[find(key)] = find(identity)
    return {source["id"]: find(("id", source["id"])) for source in sources}


def _available(source):
    published = _time(source.get("published_at"), "source published_at")
    available = _time(source.get("available_at") or source["published_at"], "source available_at")
    return max(published, available)


def _source_map(sources, as_of):
    cutoff = _time(as_of, "as_of")
    found = {}
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("id"), str) or not source["id"]:
            raise ValueError("each source requires a nonempty id")
        if source["id"] in found and found[source["id"]] != source:
            raise ValueError("conflicting duplicate source id")
        if _available(source) <= cutoff:
            found[source["id"]] = source
    return found


def _quote_numbers(quote):
    for match in _NUMBER.finditer(quote):
        number = Decimal(match.group(1).replace(",", "").replace("−", "-"))
        suffix = (match.group(2) or "").lower()
        scale = Decimal(".01") if suffix in {"%", "percent"} else _SCALE.get(suffix, Decimal(1))
        yield number, scale, number * scale


def _citation(value, source_map, label, *, required=True):
    ids = value.get("source_ids", [])
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
        raise ValueError(f"{label} source_ids must be strings")
    if required and not ids:
        raise ValueError(f"{label} requires source_ids")
    if any(i not in source_map for i in ids):
        raise ValueError(f"{label} cites an unknown or future source")
    return list(dict.fromkeys(ids))


def _validate_quote(value, number, source_map, label):
    ids = _citation(value, source_map, label)
    quote = value.get("evidence_quote")
    if not isinstance(quote, str) or not quote.strip():
        raise ValueError(f"{label} requires an exact evidence_quote")
    if not any(quote in str(source_map[i].get("text") or source_map[i].get("content") or "") for i in ids):
        raise ValueError(f"{label} evidence_quote is absent from cited source text")
    declared_unit = value.get("unit")
    explicit_currencies = set(re.findall(r"\b(?:USD|EUR|GBP|HKD|CNY|JPY|CAD|AUD|CHF)\b", quote.upper()))
    explicit_currencies.update(code for symbol, code in (("€", "EUR"), ("£", "GBP"), ("HK$", "HKD"), ("US$", "USD")) if symbol in quote)
    if isinstance(declared_unit, str) and re.fullmatch(r"[A-Z]{3}", declared_unit) and explicit_currencies and declared_unit not in explicit_currencies:
        raise ValueError(f"{label} currency contradicts evidence_quote")
    parsed = list(_quote_numbers(quote))
    # Quoted magnitude/percentage must agree: '$61.9 billion' is not $61.9.
    if not any(abs(total - number) <= max(Decimal("1e-12"), abs(number) * Decimal("1e-12")) for _, _, total in parsed):
        raise ValueError(f"{label} value does not match a number and scale in evidence_quote")
    if "evidence_value" in value or "evidence_scale" in value:
        ev = _number(value.get("evidence_value"), f"{label} evidence_value")
        scale = _number(value.get("evidence_scale"), f"{label} evidence_scale")
        if scale not in {Decimal(1), Decimal(1000), Decimal(10000), Decimal(10**6), Decimal(10**8), Decimal(10**9), Decimal(10**12), Decimal(".01")}:
            raise ValueError("unsupported evidence_scale")
        if ev * scale != number or not any(raw == ev and quoted_scale == scale for raw, quoted_scale, _ in parsed):
            raise ValueError(f"{label} explicit evidence scale does not match quote")
    return ids


def _input(value, *, label, kind, period, currency, sources):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must include value, unit, period and provenance")
    number = _number(value.get("value"), label)
    expected_unit = currency if kind == "money" else _RATIO
    if value.get("unit") != expected_unit:
        raise ValueError(f"{label} unit must be {expected_unit}")
    if value.get("period") != period:
        raise ValueError(f"{label} period must match {period}")
    assumption = value.get("assumption", False)
    if not isinstance(assumption, bool):
        raise ValueError(f"{label} assumption must be boolean")
    if assumption:
        if not isinstance(value.get("reason"), str) or not value["reason"].strip():
            raise ValueError(f"{label} assumption requires reason")
        _citation(value, sources, label, required=False)
    else:
        _validate_quote(value, number, sources, label)
    if kind == "share" and not Decimal(0) <= number <= Decimal(1):
        raise ValueError(f"{label} must be between 0 and 1")
    if kind == "growth" and number < -1:
        raise ValueError(f"{label} cannot be below -100%")
    if kind == "margin_change" and not -1 <= number <= 1:
        raise ValueError(f"{label} must be between -1 and 1")
    if label == "base_revenue" and number <= 0:
        raise ValueError("base_revenue must be positive")
    return number


_FACETS = {
    "ai_infrastructure": {
        "demand": ("demand", "orders", "order", "capex", "capital expenditure", "需求", "訂單", "資本開支"),
        "capacity": ("capacity", "delivery", "deliveries", "grid", "power", "deployment", "產能", "交付", "電網", "部署", "電力"),
        "cash": ("receivable", "contract asset", "cash conversion", "cash flow", "working capital", "應收", "合同資產", "現金流", "回款", "營運資金"),
    },
    "consumer_retail": {
        "sales": ("traffic", "ticket", "price", "volume", "comparable", "same-store", "客流", "客單", "價格", "銷量", "同店"),
        "inventory": ("inventory", "inventories", "markdown", "discount", "庫存", "折扣", "清貨"),
        "margin": ("margin", "gross profit", "product mix", "毛利", "產品組合", "利潤率"),
    },
}
_GENERIC = {"ai", "人工智能", "人工智慧", "retail", "零售", "technology", "科技", "growth", "增長", "demand", "需求", "margin", "毛利", "capacity", "產能", "cash", "sales"}
_TEMPLATES = {
    "ai_infrastructure": [
        ({"demand", "capacity"}, "AI需求與交付容量", "需求或資本開支的變化能否按期轉成可交付收入？", "資本開支可能包含替換設備；交付瓶頸或產品組合可能改變收入兌現。", "若交付時程、可用產能或客戶驗收與假設不符，重新估計收入實現率。"),
        ({"capacity", "cash"}, "AI交付與現金回收", "交付或部署進展是否同步轉成收入與現金回收？", "應收或合同資產變化可能來自季節性或付款條款，尚不足以證明需求轉弱。", "若回款、驗收或營運資金資料推翻原機制，撤回或縮小假說。"),
    ],
    "consumer_retail": [
        ({"sales", "inventory"}, "零售量價與庫存", "客流、客單或同店銷售的變化是否伴隨庫存與折扣壓力？", "庫存變化可能反映季節性、展店或提前備貨；同店口徑也可能不同。", "若同口徑銷售、庫存周轉或折扣資料不支持傳導，修正假說。"),
        ({"sales", "margin"}, "零售量價組合與毛利", "銷售的量價變化能否轉成毛利，而非由折扣或產品組合抵銷？", "匯率、收購、渠道組合及一次性成本可能解釋部分變化。", "若同口徑毛利、價格或組合證據推翻原假設，重新計算盈利影響。"),
    ],
}


def discover_candidates(sources, sector, as_of, *, retrieval_mode="bm25", diagnostics=None):
    """Propose rule-based leads from at least two independent related sources.

    Drivers are explicit relationship tags; entities provide another join. The
    generic tag 'AI' alone cannot connect different companies into a mechanism.
    """
    if sector not in SECTORS:
        raise ValueError("unsupported sector")
    if diagnostics is not None:
        if not isinstance(diagnostics, dict):
            raise ValueError("discovery diagnostics must be a dictionary")
        diagnostics.clear()
    available = _source_map(sources, as_of)
    families = _source_families(list(available.values()))
    groups = defaultdict(list)
    for source in available.values():
        if source.get("sector") != sector:
            continue
        body = " ".join([str(source.get("title", "")), str(source.get("text", "")), *map(str, source.get("drivers", []))]).lower()
        facets = {key for key, terms in _FACETS[sector].items() if any(term in body for term in terms)}
        if not facets:
            continue
        entities = {str(e).strip().casefold() for e in source.get("entities", []) if str(e).strip()}
        drivers = {str(d).strip().casefold() for d in source.get("drivers", []) if str(d).strip()}
        keys = {("entity", e) for e in entities if e not in _GENERIC}
        keys |= {("driver", d) for d in drivers if d not in _GENERIC and len(d) > 2}
        for key in keys:
            groups[key].append((source, facets))
    candidates, seen = [], set()
    for (relation_type, relation), members in sorted(groups.items()):
        for needed, title, hypothesis, counter, invalidation in _TEMPLATES[sector]:
            origins = {}
            for source, facets in sorted(members, key=lambda row: (_available(row[0]), row[0]["id"])):
                if facets & needed:
                    origin = families[source["id"]]
                    if origin not in origins:
                        origins[origin] = (source, set(facets))
                    else:
                        origins[origin][1].update(facets)
            if len(origins) < 2 or not needed.issubset(set().union(*(f for _, f in origins.values()))):
                continue
            source_ids = sorted(s["id"] for s, _ in origins.values())
            signature = (title, tuple(source_ids))
            if signature in seen:
                continue
            seen.add(signature)
            selected = [s for s, _ in origins.values()]
            candidates.append({
                "title": f"{title}｜{relation}", "sector": sector, "source_ids": source_ids,
                "hypothesis": hypothesis, "counterargument": counter, "invalidation": invalidation,
                "entities": sorted({str(e) for s in selected for e in s.get("entities", [])}),
                "drivers": sorted({str(d) for s in selected for d in s.get("drivers", [])}),
                "status": "research_lead", "discovery_method": "rules_based", "requires_review": True,
                "relation": {"type": relation_type, "value": relation},
                "independent_source_count": len(origins), "as_of": as_of,
                "limitations": ["規則產生的待核研究線索；共用實體或標籤不證明因果關係。", "尚未核實財務幅度、當時市場共識及估值。", "未使用模型API；須核對原文與關鍵反證。"],
            })
    candidates.extend(_semantic_candidates(list(available.values()), sector, as_of,
        retrieval_mode=retrieval_mode, existing=candidates, diagnostics=diagnostics))
    return candidates


def _semantic_candidates(sources, sector, as_of, *, retrieval_mode, existing, diagnostics=None):
    """Use semantic similarity only to propose unverified cross-news questions.

    Source identity, complete current text and both time fields are checked
    before any text reaches the local encoder. No similarity is promoted into
    a causal statement, model input, market consensus or historical fact.
    """
    if retrieval_mode == "bm25":
        if diagnostics is not None:
            diagnostics.update(requested_mode="bm25", effective_mode="bm25", algorithm="rules_based")
        return []
    from .workbench.knowledge_retrieval import rank_documents
    visible = [source for source in _source_map(sources, as_of).values() if source.get("sector") == sector]
    # Bound UI work and make omitted coverage explicit on every semantic lead.
    visible.sort(key=lambda source: (_available(source), source["id"]), reverse=True)
    eligible_count = len(visible)
    visible = visible[:100]
    if len(visible) < 2:
        if diagnostics is not None:
            diagnostics.update(requested_mode=retrieval_mode, effective_mode="not_run", reason="insufficient_sources")
        return []
    by_id = {source["id"]: source for source in visible}
    families = _source_families(visible)
    documents = {source["id"]: (source.get("title", ""), source.get("text", "")[:12000], "") for source in visible}
    identities = {sid: {"revision": source.get("content_hash") or source.get("sha256") or "current",
                       "content_hash": hashlib.sha256(str(source.get("text", "")).encode()).hexdigest()}
                  for sid, source in by_id.items()}
    seen = {tuple(sorted(item["source_ids"])) for item in existing}
    result = []
    for anchor in visible[:40]:
        query = (anchor.get("title", "") + "\n" + anchor.get("text", ""))[:12000]
        matches, profile = rank_documents(query, documents, retrieval_mode=retrieval_mode,
            namespace="research-news:" + sector, identities=identities)
        retrieval = profile.get("retrieval", {})
        if diagnostics is not None:
            diagnostics.update({key: deepcopy(value) for key, value in retrieval.items()
                if key in {"algorithm", "requested_mode", "effective_mode", "embedding_model", "fallback_reason",
                           "model_fingerprint", "index_version", "min_similarity", "vector_backend", "rrf_k"}})
        if retrieval.get("effective_mode") != "hybrid":
            break
        related = sorted(matches, key=lambda sid: (-matches[sid]["score"], sid))
        admitted = 0
        for rank, sid in enumerate(related, 1):
            pair = tuple(sorted((anchor["id"], sid)))
            hit = matches[sid]
            if (sid == anchor["id"] or families[sid] == families[anchor["id"]]
                    or pair in seen or hit.get("semantic_score", 0) <= 0):
                continue
            seen.add(pair)
            selected = [by_id[ident] for ident in pair]
            result.append({
                "title": "語意相近的跨新聞待查線索", "sector": sector, "source_ids": list(pair),
                "hypothesis": "這兩項披露是否涉及可驗證的共同商業變量或傳導關係？先核對實體、期間、口徑與中間環節。",
                "counterargument": "語意相似可能只來自相近措辭或共同背景，兩項披露也可能沒有直接商業關係。",
                "invalidation": "若原始來源、時點、實體或傳導環節不支持連結，撤回這條線索。",
                "entities": sorted({str(value) for source in selected for value in source.get("entities", [])}),
                "drivers": sorted({str(value) for source in selected for value in source.get("drivers", [])}),
                "status": "research_lead", "discovery_method": "hybrid_similarity_review_required", "requires_review": True,
                "relation": {"type": "semantic_similarity", "value": "unverified", "rank": rank,
                             "score": hit["score"], "semantic_score": hit["semantic_score"]},
                "independent_source_count": 2, "as_of": as_of,
                "retrieval_diagnostics": {key: deepcopy(value) for key, value in retrieval.items()
                    if key in {"algorithm", "requested_mode", "effective_mode", "embedding_model", "fallback_reason"}},
                "source_checks": [{"source_id": source["id"], "available_at": _available(source).isoformat(),
                                   "text_sha256": identities[source["id"]]["content_hash"]} for source in selected],
                "limitations": ["僅為本機語意檢索的待查候選；相似度不證明因果，也不產生投資結論。",
                                 "已核對來源獨立性及可用時間；仍須人工核對原文、實體、期間與反證。",
                                 f"檢索最多最近100項來源、40項查詢及12條新線索；本次共有{eligible_count}項可用來源。"],
            })
            admitted += 1
            if len(result) >= 12:
                return result
            if admitted >= 2:
                break
    return result


def _compute(kind, v):
    base = v["base_revenue"]
    if kind == "ai_capacity":
        revenue_delta = base * v["exposed_share"] * v["demand_growth"] * v["realization_rate"]
        gross_delta = revenue_delta * v["incremental_margin"]
        sensitivity = [{"input": "demand_growth", "change": .01, "unit": "ratio", "revenue_delta": float(base * v["exposed_share"] * v["realization_rate"] * Decimal(".01"))}]
    else:
        comp_growth = (1 + v["traffic_growth"]) * (1 + v["ticket_growth"]) - 1
        # New-space growth is incremental revenue as a proportion of base revenue,
        # excluding comparable-store revenue; it is not gross store-count growth.
        revenue_delta = base * (v["comparable_share"] * comp_growth + v["new_space_growth"])
        new_margin = v["base_gross_margin"] + v["gross_margin_change"]
        if not 0 <= new_margin <= 1:
            raise ValueError("forecast gross margin must be between 0 and 1")
        gross_delta = (base + revenue_delta) * new_margin - base * v["base_gross_margin"]
        sensitivity = [{"input": "traffic_growth", "change": .01, "unit": "ratio", "revenue_delta": float(base * v["comparable_share"] * (1 + v["ticket_growth"]) * Decimal(".01"))},
                       {"input": "ticket_growth", "change": .01, "unit": "ratio", "revenue_delta": float(base * v["comparable_share"] * (1 + v["traffic_growth"]) * Decimal(".01"))}]
    revenue = base + revenue_delta
    if revenue < 0:
        raise ValueError("scenario implies negative revenue")
    operating_delta = gross_delta - v["incremental_opex"]
    cash_proxy_delta = operating_delta - v["incremental_capex"] - v["incremental_working_capital"]
    return {"revenue": float(revenue), "revenue_delta": float(revenue_delta),
            "revenue_growth": float(revenue_delta / base), "gross_profit_delta": float(gross_delta),
            "operating_profit_delta": float(operating_delta), "fcf_proxy_delta": float(cash_proxy_delta),
            "sensitivity": sensitivity}


def calculate_model(spec, sources, as_of):
    """Calculate explicitly sourced or labelled scenarios, never infer missing data."""
    if not isinstance(spec, dict) or spec.get("kind") not in {"ai_capacity", "retail_sales"}:
        raise ValueError("kind must be ai_capacity or retail_sales")
    kind, period = spec["kind"], spec.get("period")
    currency = spec.get("currency")
    base_period = spec.get("base_period", period)
    if not isinstance(period, str) or not period.strip() or not isinstance(base_period, str) or not base_period.strip():
        raise ValueError("model requires period and base_period")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency must be an ISO-style three-letter code")
    source_map = _source_map(sources, as_of)
    fields = _AI_FIELDS if kind == "ai_capacity" else _RETAIL_FIELDS
    inputs = spec.get("inputs")
    if not isinstance(inputs, dict) or set(inputs) != set(fields):
        raise ValueError("inputs must contain exactly: " + ", ".join(fields))

    def compute_input_set(items):
        values = {name: _input(items[name], label=name, kind=unit_kind,
                              period=base_period if name in _BASE_FIELDS else period,
                              currency=currency, sources=source_map) for name, unit_kind in fields.items()}
        return _compute(kind, values)

    base = compute_input_set(inputs)
    scenarios = []
    scenario_specs = spec.get("scenarios", [])
    if not isinstance(scenario_specs, list) or len(scenario_specs) > 20:
        raise ValueError("scenarios must be a list of at most 20 items")
    names = set()
    for scenario in scenario_specs:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("name"), str) or not scenario["name"].strip() or scenario["name"] in names:
            raise ValueError("scenarios require unique nonempty names")
        names.add(scenario["name"])
        overrides = scenario.get("overrides")
        if not isinstance(overrides, dict) or not overrides or not set(overrides) <= set(fields):
            raise ValueError("scenario overrides must reference model inputs")
        changed = deepcopy(inputs)
        changed.update(deepcopy(overrides))
        scenarios.append({"name": scenario["name"], **compute_input_set(changed), "overrides": deepcopy(overrides)})
    comparison = {"status": "missing", "reason": "沒有同口徑的外部預期；不能宣稱存在市場預期差。"}
    expectation = spec.get("expectation")
    if expectation is not None:
        if not isinstance(expectation, dict) or expectation.get("metric") != "revenue":
            raise ValueError("expectation currently supports revenue only")
        origin = expectation.get("source_type")
        if origin not in {"company_guidance", "analyst_consensus", "scenario"}:
            raise ValueError("expectation source_type must identify its basis")
        expected_input = {**expectation, "assumption": origin == "scenario"}
        ev = _input(expected_input, label="expectation", kind="money", period=period,
                    currency=currency, sources=source_map)
        if ev <= 0:
            raise ValueError("expectation revenue must be positive")
        difference = Decimal(str(base["revenue"])) - ev
        comparison = {"status": "compared", "source_type": origin, "metric": "revenue", "period": period,
                      "value": float(ev), "difference": float(difference), "difference_ratio": float(difference / ev),
                      "source_ids": list(expectation.get("source_ids", [])),
                      "is_market_consensus": origin == "analyst_consensus",
                      "warning": "來源類型為輸入者標註，仍須核對共識的發布時間、覆蓋機構及口徑；差異本身不證明錯價。"}
    equations = (["revenue_delta = base_revenue × exposed_share × demand_growth × realization_rate",
                  "gross_profit_delta = revenue_delta × incremental_margin"] if kind == "ai_capacity" else
                 ["comparable_growth = (1 + traffic_growth) × (1 + ticket_growth) − 1",
                  "revenue_delta = base_revenue × (comparable_share × comparable_growth + new_space_growth)",
                  "gross_profit_delta = forecast_revenue × forecast_gross_margin − base_revenue × base_gross_margin"])
    equations += ["operating_profit_delta = gross_profit_delta − incremental_opex",
                  "fcf_proxy_delta = operating_profit_delta − incremental_capex − incremental_working_capital"]
    return {"engine_version": ENGINE_VERSION, "kind": kind, "as_of": as_of, "period": period,
            "base_period": base_period, "currency": currency, "status": "research_lead", "base": base,
            "scenarios": scenarios, "input_trace": deepcopy(inputs), "equations": equations,
            "expectation_comparison": comparison,
            "assumptions": [name for name, item in inputs.items() if item.get("assumption")],
            "source_ids": sorted({i for item in inputs.values() for i in item.get("source_ids", [])}
                                 | {i for sc in scenario_specs for item in sc.get("overrides", {}).values() for i in item.get("source_ids", [])}
                                 | set((expectation or {}).get("source_ids", []))),
            "limitations": ["現金流為稅前、未融資的增量近似值，未完整調整折舊、稅、利息及其他非現金項目；不是完整自由現金流或估值。",
                            "數字引用僅經原文字串與倍率機械核對，仍須人工確認會計語義、分部範圍和期間。",
                            "情境與敏感度是假設演算，不是概率預測；未評估估值、交易成本或市場是否已反映。",
                            "零售new_space_growth指新增面積貢獻收入占基期收入比，需排除同店收入重複計算。" if kind == "retail_sales" else "AI實現率是假設的收入轉換比例，未證明需求變化可直接等同公司訂單。"]}


def evaluate_metrics(case, observations, sources, observed_at):
    """Evaluate business claims on matching periods/units with later evidence.

    Partial evidence, conflicting observations, and missing metrics stay pending.
    A favourable share-price change is never proof of a business mechanism.
    """
    observed = _time(observed_at, "observed_at")
    cutoff = _time(case.get("as_of"), "case as_of")
    if observed < cutoff:
        raise ValueError("review cannot precede the research cutoff")
    try:
        deadline = date.fromisoformat(case.get("deadline", ""))
    except (TypeError, ValueError):
        raise ValueError("case requires an ISO deadline date") from None
    metrics = case.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        raise ValueError("case requires at least one evaluation metric")
    if not isinstance(observations, list):
        raise ValueError("observations must be a list")
    available = _source_map(sources, observed_at)
    results, all_ids = [], set()
    metric_identities = set()
    for metric in metrics:
        if not isinstance(metric, dict) or any(not isinstance(metric.get(k), str) or not metric[k] for k in ("target", "metric", "unit", "period")):
            raise ValueError("metric requires target, metric, unit and period")
        operator = metric.get("operator")
        if operator not in {"gte", "lte", "between"}:
            raise ValueError("unsupported metric operator")
        if operator == "between":
            low, high = _number(metric.get("low"), "metric low"), _number(metric.get("high"), "metric high")
            if low > high:
                raise ValueError("metric low cannot exceed high")
        else:
            threshold = _number(metric.get("value"), "metric value")
        identity = {k: metric[k] for k in ("target", "metric", "unit", "period")}
        identity_key = tuple(identity.values())
        if identity_key in metric_identities:
            raise ValueError("duplicate evaluation metric identity")
        metric_identities.add(identity_key)
        matching = [o for o in observations if isinstance(o, dict) and all(o.get(k) == v for k, v in identity.items())]
        validated, failures = [], []
        for observation in matching:
            try:
                number = _number(observation.get("value"), "observation value")
                ids = _validate_quote(observation, number, available, "observation")
                if not any(_available(available[i]) > cutoff for i in ids):
                    raise ValueError("outcome evidence is not later than the original cutoff")
                validated.append((number, ids))
            except ValueError as error:
                failures.append(str(error))
        result = {**identity, "expected": deepcopy(metric), "status": "pending", "source_ids": [], "actual": None}
        if failures:
            result["reason"] = "觀察未通過來源或數字核對：" + "; ".join(failures)
        elif not validated:
            result["reason"] = "缺少同標的、同指標、同期間及同單位的後續觀察。"
        elif len({value for value, _ in validated}) > 1:
            result["reason"] = "同口徑觀察存在相互矛盾的數值，須先核對版本與定義。"
            result["source_ids"] = sorted({i for _, ids in validated for i in ids})
        else:
            actual = validated[0][0]
            supported = (low <= actual <= high if operator == "between" else actual >= threshold if operator == "gte" else actual <= threshold)
            result.update(actual=float(actual), status="supported" if supported else "refuted",
                          source_ids=sorted({i for _, ids in validated for i in ids}),
                          reason="後續披露符合預先記錄的數值條件。" if supported else "後續披露不符合預先記錄的數值條件。")
        all_ids.update(result["source_ids"])
        results.append(result)
    statuses = {r["status"] for r in results}
    # Incomplete multi-metric cases do not earn a whole-case success or failure.
    verdict = ("pending" if "pending" in statuses else "mixed" if len(statuses) > 1 else next(iter(statuses)))
    deadline_end = datetime.combine(deadline, time.max, timezone.utc)
    status = "final" if observed >= deadline_end else "provisional"
    return {"engine_version": ENGINE_VERSION, "verdict": verdict, "status": status,
            "observed_at": observed_at, "source_ids": sorted(all_ids), "results": results,
            "mode": case.get("mode", "historical_replay"), "evaluation_scope": "business_metrics_only",
            "limitations": ["只核對事前記錄的業務數值條件，不等同因果成立、股價預測正確或可交易回報。",
                            "歷史重播是流程驗證；不能作為當時已作出預測的證據。",
                            "尚未到原定期限，結果僅屬暫時觀察。" if status == "provisional" else "結論只適用於已列出的指標、來源與期間。"]}
