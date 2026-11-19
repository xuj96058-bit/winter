"""Local, inspectable constraints on the evidence actually delivered to a reader.

These checks do not establish entailment, factual truth, or a confidence score.
They never retrieve more text, resolve an unknown name, or change research
actions. ``supported`` means relevant source material passes the checks below;
the answer's conclusions still need review. Snapshot freshness remains the
caller's responsibility: hashes bind a receipt to a delivered packet, not to
the current database.

Optional requirements/aliases must come from the user's request or trusted
application rules, never benchmark answers or model-generated instructions.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import re

from .knowledge_retrieval import CONCEPTS, concepts, normalize, phrase_pattern, query_terms


VERSION = 1
ORIGINAL_KINDS = {"source_excerpt", "user_added"}
_NON_ENTITIES = set("what which how why when where who explain compare please tell describe does did is are can could should the this that a an i we as before after quote give identify list calculate evaluate assess show find summarize summarise according".split())
_NON_ENTITIES.update(word for aliases in CONCEPTS.values() for alias in aliases
                     for word in re.findall(r"[a-z]+", normalize(alias)))
_EXACT_REQUEST = re.compile(r"逐字|原話|原话|原文|verbatim|exact\s+(?:quote|wording)|quote\s+(?:the|from)", re.I)
_ABSENT = re.compile(r"未披露|未提供|沒有提供|没有提供|尚無資料|尚无资料|未有數據|not\s+(?:disclosed|provided|reported)|no\s+(?:figures|data)\s+(?:available|provided)|\bunknown\b", re.I)
_CITATION = re.compile(r"\[(?:記憶|记忆|memory)\s*#(\d+)\]", re.I)
_QUOTED = re.compile(r'「([^「」\n]+)」|“([^“”\n]+)”|"([^"\n]+)"')
_RESERVED = {"evidence_assessment", "answer_validation"}
_LABELS = {"supported": "找到相關證據，仍需核對結論", "partial": "只有部分所需證據",
           "insufficient": "本次資料不足以回答這個問題", "uncertain": "候選資料需要進一步核對"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _context_hash(context):
    return _hash({key: value for key, value in context.items() if key not in _RESERVED})


def assessment_is_current(assessment, query, context):
    """Verify query/delivered-context binding; this does not check DB revocation."""
    return (isinstance(assessment, dict) and assessment.get("version") == VERSION
            and assessment.get("query_sha256") == _hash(query)
            and assessment.get("context_sha256") == _context_hash(context)
            and assessment.get("fingerprint") == _hash({key: value for key, value in assessment.items()
                                                        if key != "fingerprint"}))


def _time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _contains(text, term):
    return bool(phrase_pattern(normalize(term)).search(normalize(text)))


def _strings(value, name):
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(name + " must be a list of nonempty strings")
    return list(dict.fromkeys(item.strip() for item in value))


def _entities(query):
    values = []
    for match in re.finditer(r"\b[A-Z][A-Za-z0-9]*(?:[&.-][A-Z][A-Za-z0-9]*)*\b", query):
        word = match.group()
        if (normalize(word) not in _NON_ENTITIES and query_terms(word) and not re.fullmatch(r"(?:FY|Q)\d+", word)
                and len(word) > 1):
            values.append(word)
    for match in re.finditer(r"[\u3400-\u9fff]{2,12}(?:公司|集團|集团|銀行|银行|科技)", query):
        word = re.sub(r"^(?:請問|请问|請比較|请比较|比較|比较|關於|关于)", "", match.group())
        if not concepts(word):
            values.append(word)
    return list(dict.fromkeys(values))


def _requirements(query, supplied):
    supplied = {} if supplied is None else dict(supplied)
    unknown = set(supplied) - {"entities", "periods", "topics", "exact_quote", "as_of"}
    if unknown:
        raise ValueError("Unknown evidence requirement: " + sorted(unknown)[0])
    cutoff_match = re.search(r"(?:截至|截止|as\s+of|before)\s*(\d{4}-\d{2}-\d{2}(?:T[\d:+.Z-]+)?)", query, re.I)
    period_query = query if cutoff_match is None else query[:cutoff_match.start()] + query[cutoff_match.end():]
    periods = list(dict.fromkeys(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", period_query)))
    periods += ["Q" + value for value in re.findall(r"\bQ([1-4])\b", period_query, re.I)]
    result = {"entities": _entities(query), "periods": periods,
              "topics": sorted(concepts(query)), "exact_quote": bool(_EXACT_REQUEST.search(query)),
              "as_of": cutoff_match.group(1) if cutoff_match else None,
              "asks_disclosure": bool(re.search(r"(?:是否|有沒有|有没有|\b(?:did|does|was|were)\b).*?(?:披露|公布|提供|disclose|report|provide)", query, re.I))}
    for key in ("entities", "periods", "topics"):
        if key in supplied:
            result[key] = _strings(supplied[key], key)
    if any(topic not in CONCEPTS for topic in result["topics"]):
        raise ValueError("topics must use known bilingual concept keys")
    if "exact_quote" in supplied:
        if type(supplied["exact_quote"]) is not bool:
            raise ValueError("exact_quote must be a boolean")
        result["exact_quote"] = supplied["exact_quote"]
    if "as_of" in supplied:
        result["as_of"] = supplied["as_of"]
    if result["as_of"] is not None and _time(result["as_of"]) is None:
        raise ValueError("as_of must be an ISO date or timestamp")
    return result


def _rows(context):
    snapshot = context.get("snapshot", {})
    books = {row.get("source_id"): row for row in context.get("books", []) if isinstance(row, dict)}
    allowed = {row.get("id") for row in snapshot.get("sources", []) if isinstance(row, dict)}
    stamps = {row.get("id"): row for row in snapshot.get("memories", []) if isinstance(row, dict)}
    output = []
    counts = Counter(row.get("memory_id") for row in context.get("memories", [])
                     if isinstance(row, dict) and type(row.get("memory_id")) is int)
    for row in context.get("memories", []):
        if not isinstance(row, dict):
            continue
        identifier = row.get("memory_id")
        reasons = []
        if type(identifier) is not int or identifier < 1 or counts[identifier] != 1:
            reasons.append("invalid_or_duplicate_memory_id")
        ids = row.get("source_ids", [])
        if not isinstance(ids, list) or not ids or any(not isinstance(sid, str) for sid in ids):
            reasons.append("missing_source_ids")
            ids = []
        if not allowed:
            reasons.append("source_scope_unknown")
        elif not set(ids).issubset(allowed):
            reasons.append("outside_source_scope")
        if any(sid not in books or "status" not in books[sid] for sid in ids):
            reasons.append("source_status_unverified")
        if any(sid in books and books[sid].get("status", "ready") != "ready" for sid in ids):
            reasons.append("source_not_ready")
        if row.get("status", "active") != "active" or row.get("stale"):
            reasons.append("memory_not_active")
        if type(row.get("revision")) is not int or identifier not in stamps:
            reasons.append("memory_version_unverified")
        elif stamps[identifier].get("revision") != row.get("revision"):
            reasons.append("memory_version_mismatch")
        if not isinstance(row.get("text"), str) or not row.get("text", "").strip():
            reasons.append("empty_delivered_text")
        output.append((row, reasons))
    return output


def _period_matches(text, period):
    if re.fullmatch(r"Q[1-4]", period, re.I):
        n = int(period[1])
        return bool(re.search(r"\bq\s*" + str(n) + r"\b|第?" + "一二三四"[n - 1] + r"季", text, re.I))
    if re.fullmatch(r"\d{4}", period):
        return bool(re.search(r"(?<!\d)" + period + r"(?!\d)", text))
    return _contains(text, period)


def _period_scope(periods, matched):
    # Distinct years can be compared; year and quarter must match together.
    years = [value for value in periods if re.fullmatch(r"\d{4}", value)]
    quarters = [value for value in periods if re.fullmatch(r"Q[1-4]", value, re.I)]
    other = set(periods) - set(years) - set(quarters)
    return ((not years or bool(set(years) & set(matched)))
            and (not quarters or bool(set(quarters) & set(matched))) and other.issubset(matched))


def _absence_topics(text, requested):
    sentences = [part for part in re.split(r"[。.!?\n;；]", text) if part.strip()]
    absent = []
    for topic in requested:
        relevant = [part for part in sentences if topic in concepts(part, [topic])]
        if relevant and all(_ABSENT.search(part) for part in relevant):
            absent.append(topic)
    return absent


def assess_evidence(query, context, *, requirements=None, entity_aliases=None):
    """Assess only delivered evidence; all four outcomes are advisory.

    The returned ``claims`` are traceable checks on requested topics/entities,
    not machine-certified assertions about the world. No text or query copy is
    included. Cross-language concept aliases can establish topic coverage;
    unrecognized paraphrases remain uncertain instead of being auto-rejected.
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("A nonempty user query is required")
    if not isinstance(context, dict):
        raise ValueError("A delivered knowledge context is required")
    needed = _requirements(query, requirements)
    aliases = {} if entity_aliases is None else dict(entity_aliases)
    if any(not isinstance(name, str) or not name.strip() for name in aliases):
        raise ValueError("Entity alias keys must be names")
    aliases = {name: [name] + _strings(values, "entity aliases") for name, values in aliases.items()}
    terms = [term for term in query_terms(query) if not term.isdigit()
             and not any(_contains(name, term) for name in needed["entities"])]
    cutoff = _time(needed["as_of"])
    packet_cutoff = _time(context.get("as_of", context.get("snapshot", {}).get("as_of")))
    evidence, gaps = [], []

    def gap(code, message):
        if not any(row["code"] == code for row in gaps):
            gaps.append({"code": code, "message": message})

    for row, excluded in _rows(context):
        text = row.get("text", "")
        text = text if isinstance(text, str) else ""
        matched_topics = sorted(concepts(text, needed["topics"]))
        matched_terms = [term for term in terms if _contains(text, term)]
        entity_matches = [name for name in needed["entities"] if any(_contains(text, alias) for alias in aliases.get(name, [name]))]
        period_matches = [value for value in needed["periods"] if _period_matches(text, value)]
        reasons = list(excluded)
        times = [_time(row.get(key)) for key in ("known_at", "available_at", "published_at", "updated_at") if row.get(key)]
        if cutoff and any(value is not None and value > cutoff for value in times):
            reasons.append("after_requested_cutoff")
        time_unknown = bool(cutoff and (any(value is None for value in times)
            or not times and (packet_cutoff is None or packet_cutoff > cutoff)))
        original = row.get("kind") in ORIGINAL_KINDS
        understanding = row.get("understanding", {}) if row.get("learning_status") == "ready" else {}
        understanding_text = json.dumps(understanding, ensure_ascii=False) if isinstance(understanding, dict) else ""
        learned_topics = sorted(concepts(understanding_text, needed["topics"]))
        topical = bool(matched_topics or len(matched_terms) >= 2 or any(len(term) >= 4 for term in matched_terms))
        in_scope = (not needed["entities"] or bool(entity_matches)) and _period_scope(needed["periods"], period_matches)
        absent_topics = _absence_topics(text, matched_topics)
        absent = (bool(matched_topics) and set(absent_topics) == set(matched_topics)
                  or not matched_topics and bool(_ABSENT.search(text)))
        source_ids = row.get("source_ids", [])
        evidence.append({"memory_id": row.get("memory_id"), "source_ids": source_ids[:] if isinstance(source_ids, list) else [],
            "revision": row.get("revision"), "kind": row.get("kind"), "original": original,
            "eligible": not reasons, "excluded_reasons": reasons, "entities": entity_matches,
            "periods": period_matches, "topics": matched_topics, "matched_terms": matched_terms[:12],
            "understanding_topics": learned_topics, "topical": topical, "request_scope_matches": in_scope,
            "time_unverified": time_unknown, "absence_notice": absent,
            "absence_topics": absent_topics,
            "supported_topics": matched_topics if needed["asks_disclosure"] else sorted(set(matched_topics) - set(absent_topics)),
            "truncated": bool(row.get("truncated"))})
    eligible = [row for row in evidence if row["eligible"]]
    relevant = [row for row in eligible if row["topical"] and row["request_scope_matches"]
                and (needed["asks_disclosure"] or not row["absence_notice"])]
    originals = [row for row in relevant if row["original"]]
    claims = []
    for field in ("entities", "periods", "topics"):
        for value in needed[field]:
            # An in-scope mention with an explicit information gap cannot
            # fill another company's comparison slot. Topic checks likewise
            # use the supplied facts, not a mention that says they are absent.
            match_field = "supported_topics" if field == "topics" else field
            matched = [row for row in relevant if value in row[match_field]]
            claims.append({"requirement": field, "value": value, "state": "matched" if matched else "missing",
                "memory_ids": [row["memory_id"] for row in matched],
                "source_ids": sorted({sid for row in matched for sid in row["source_ids"]})})
            if not matched:
                gap("missing_" + field, {"entities": "沒有在交付原文中核對到指定主體，不能改用另一個主體作答。",
                    "periods": "沒有核對到問題指定的資料期間。", "topics": "部分問題主題未在交付文字中找到可核對的對應。"}[field])
    missing_topics = set(needed["topics"]) - {topic for row in originals for topic in row["supported_topics"]}
    hard_boundary = {"outside_source_scope", "source_not_ready", "memory_not_active", "memory_version_mismatch",
                     "after_requested_cutoff", "invalid_or_duplicate_memory_id"}
    explicit_boundary = any(hard_boundary.intersection(row["excluded_reasons"]) for row in evidence)
    if not evidence:
        status = "insufficient"
        count = context.get("retrieval_diagnostics", {}).get("candidate_count", context.get("coverage", {}).get("available_count", 0))
        candidate_state = "no_candidates" if not count else "no_delivered_evidence"
        gap(candidate_state, "本次未交付可引用的記憶；這不等於整個知識庫沒有答案，也不是生成模型出錯。")
    elif not eligible:
        candidate_state = "rejected"
        status = "insufficient" if explicit_boundary else "uncertain"
        gap("source_or_version_boundary", "候選未通過來源、版本或可用時間檢查；不能引用作答。")
    elif (needed["entities"] or needed["periods"]) and not any(row["request_scope_matches"] for row in eligible):
        status, candidate_state = "insufficient", "rejected"
        gap("request_scope_mismatch", "交付片段沒有同時對應要求的主體與期間，不能把不同對象或時期拼成答案。")
    elif not relevant:
        status, candidate_state = "uncertain", "weak"
        if any(row["absence_notice"] and row["request_scope_matches"] and row["topical"] for row in eligible):
            status = "insufficient"
            gap("explicit_information_gap", "相關片段明示資料未披露或未知，不能補寫數字或結論。")
        else:
            gap("topic_not_locally_verified", "已有候選，但本機規則無法確認足夠的主題對應；語意相似仍須閱讀原文核對。")
    elif not originals or missing_topics or any(claim["state"] == "missing" for claim in claims):
        status, candidate_state = "partial", "usable"
        gap("partial_original_support", "只能回答已找到原文支持的部分；理解摘要、方法或歷史案例須另外標示。")
    else:
        status, candidate_state = "supported", "usable"
    if needed["exact_quote"] and not originals:
        gap("original_quote_unavailable", "逐字引用必須來自所交付的原始片段；不能引用衍生理解冒充作者原話。")
        if status == "supported":
            status = "partial"
    if any(row["time_unverified"] for row in relevant):
        gap("requested_cutoff_unverified", "交付資料缺少足以核對指定截止時間的資訊。")
        if status == "supported":
            status = "uncertain"
    if len(needed["entities"]) > 1 and len(needed["periods"]) > 1:
        gap("comparison_alignment_unverified", "涉及多個主體與期間；須逐項核對配對，不能把不同片段的數字拼接。")
        if status == "supported":
            status = "uncertain"
    ids = {row["memory_id"] for row in relevant}
    if any(edge.get("kind") == "contradicts" and edge.get("from_id") in ids and edge.get("to_id") in ids
           for edge in context.get("relations", []) if isinstance(edge, dict)):
        gap("conflicting_evidence", "相關記憶包含矛盾關係，須呈現分歧及條件，不能只選一邊作定論。")
        if status == "supported":
            status = "uncertain"
    result = {"version": VERSION, "status": status, "label": _LABELS[status], "candidate_state": candidate_state,
        "query_sha256": _hash(query), "context_sha256": _context_hash(context),
        "requirements_sha256": _hash({"requirements": needed, "entity_aliases": aliases}),
        "requirements": needed, "claims": claims, "evidence": evidence, "gaps": gaps,
        "eligible_memory_ids": [row["memory_id"] for row in eligible],
        "supporting_memory_ids": [row["memory_id"] for row in relevant],
        "original_memory_ids": [row["memory_id"] for row in originals],
        "answer_constraints": ["只回答交付片段直接支持的內容，列出缺口並引用記憶編號。",
            "不同主體、期間及資料類型不得互相替代；相關性和引用格式不代表結論成立。",
            "區分原文、已保存理解及本次推論；方法、歷史案例和反證不會自動成為本次事件事實。",
            "user_added 是使用者提供文字，不能單憑此歸為作者原話。",
            "若逐字引用，必須逐字匹配所引用記憶的原始文字。"],
        "limitations": ["這是本機證據條件診斷，沒有執行語義蘊涵或事實驗證。",
            "主體與時間抽取可能遺漏；不認得的跨語言別名及改寫需要人工或模型核對。",
            "雜湊只綁定本次交付內容；引用前仍需現有來源版本撤銷檢查。"],
        "entailment_checked": False}
    result["fingerprint"] = _hash(result)
    return result


def verify_exact_quote(quote, context, *, memory_id, source_id=None):
    """Verify an exact contiguous slice of delivered ORIGINAL text, not meaning."""
    result = {"valid": False, "memory_id": memory_id, "source_ids": [],
              "coordinate_system": "delivered_text", "entailment_checked": False}
    if not isinstance(quote, str) or not quote.strip():
        return {**result, "reason": "empty_quote"}
    candidates = [(row, reasons) for row, reasons in _rows(context) if row.get("memory_id") == memory_id]
    if len(candidates) != 1:
        return {**result, "reason": "unknown_or_duplicate_memory"}
    row, reasons = candidates[0]
    if reasons:
        return {**result, "reason": "source_or_version_boundary"}
    if row.get("kind") not in ORIGINAL_KINDS:
        return {**result, "reason": "not_original_text"}
    if source_id is not None and source_id not in row["source_ids"]:
        return {**result, "reason": "source_id_mismatch"}
    start = row["text"].find(quote)
    if start < 0:
        return {**result, "reason": "not_an_exact_delivered_slice"}
    return {**result, "valid": True, "reason": "exact_delivered_slice", "source_ids": row["source_ids"][:],
            "kind": row["kind"], "start": start, "end": start + len(quote), "quote_sha256": _hash(quote)}


def validate_answer_citations(answer, context, *, require_citations=True, exact_quote_required=False):
    """Audit citation IDs and explicitly marked source quotations only.

    Ordinary quoted terminology is not a source quotation. A span is audited
    when introduced as an original quotation, rendered as a Markdown block
    quote, or the caller explicitly requested verbatim quoting.
    Passing this audit never certifies that prose is entailed by its citation.
    """
    if not isinstance(answer, str):
        raise ValueError("answer must be text")
    citations = list(_CITATION.finditer(answer))
    rows = {row.get("memory_id"): (row, reasons) for row, reasons in _rows(context)}
    cited = list(dict.fromkeys(int(match.group(1)) for match in citations))
    issues = []
    if require_citations and not cited:
        issues.append({"code": "missing_citations"})
    for ident in cited:
        if ident not in rows or rows[ident][1]:
            issues.append({"code": "invalid_citation", "memory_id": ident})
    quotes = []
    for match in _QUOTED.finditer(answer):
        quote = next(value for value in match.groups() if value is not None)
        following = re.match(r"[\s，,。.;；:：]*" + _CITATION.pattern, answer[match.end():], re.I)
        prefix = answer[max(0, match.start() - 60):match.start()]
        # Markdown decoration does not turn an explicit source-quote label
        # into ordinary terminology. Only the label is normalized; the quote
        # itself still has to be an exact original-text slice.
        prefix = re.sub(r"[*_`]", "", prefix)
        marked = bool(re.search(r"(?:原文|原話|原话|逐字|作者(?:寫道|写道|說|说)|文中(?:寫道|写道|指出)|verbatim|exact\s+quote|(?:author|source)\s+says)\s*[:：]?\s*$", prefix, re.I))
        if not (marked or exact_quote_required):
            continue
        if not following:
            issues.append({"code": "quote_missing_adjacent_citation"})
            continue
        ident = int(following.group(1))
        checked = verify_exact_quote(quote, context, memory_id=ident)
        quotes.append(checked)
        if not checked["valid"]:
            issues.append({"code": "invalid_exact_quote", "memory_id": ident, "reason": checked["reason"]})
    for match in re.finditer(r"(?m)^\s*>\s*([^\n]+)", answer):
        line = match.group(1).strip()
        citation = _CITATION.search(line)
        if citation is None:
            issues.append({"code": "quote_missing_adjacent_citation"})
            continue
        quote = line[:citation.start()].strip()
        ident = int(citation.group(1))
        checked = verify_exact_quote(quote, context, memory_id=ident)
        quotes.append(checked)
        if not checked["valid"]:
            issues.append({"code": "invalid_exact_quote", "memory_id": ident, "reason": checked["reason"]})
    if exact_quote_required and not quotes:
        issues.append({"code": "required_exact_quote_missing"})
    return {"version": VERSION, "valid": not issues, "citation_memory_ids": cited,
        "quote_checks": quotes, "issues": issues, "answer_sha256": _hash(answer),
        "context_sha256": _context_hash(context), "entailment_checked": False,
        "notice": "只核對引用範圍與標示的逐字引文；未判斷回答是否被證據語義支持。"}
