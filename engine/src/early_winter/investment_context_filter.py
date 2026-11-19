"""Deterministic, on-demand selection of already-authorized research context.

This module has no model/network/database calls and stores nothing. The caller
owns source scoping, revocation checks, the in-memory archive, and stage changes.
Selected memory text is an exact query-relevant excerpt, never a new summary.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
import re

from .investment_skills import skill_catalog
from .workbench.knowledge_retrieval import normalize, rank_documents


CONCLUSION_CORE = ("compare", "scenario-analyzer", "catalyst-calendar", "thesis-tracker")
TOOL_SKILLS = {
    "get_news": "market-news-analyst",
    "get_earnings": "estimate-analysis",
    "get_estimates": "estimate-analysis",
    "get_financials": "company-valuation",
    "get_company_info": "company-valuation",
    "get_fund_data": "etf-analysis",
    "get_sector": "industry-map",
    "get_industry": "industry-map",
    "get_calendar": "catalyst-calendar",
}


def _unique(values):
    return list(dict.fromkeys(values))


def _selected_ids(values, known):
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or v not in known for v in values):
        raise ValueError("investment_filter_unknown_skill")
    return _unique(values)


def _routes(tools):
    if not isinstance(tools, (list, tuple)) or any(not isinstance(tool, str) for tool in tools):
        raise ValueError("investment_filter_invalid_tool_list")
    # Evidence tool order is acquisition order. Rank newly relevant procedures
    # before older context; the caller decides which previous methods remain.
    return _unique(TOOL_SKILLS[t] for t in reversed(tools) if t in TOOL_SKILLS)


def select_active_skills(requested, *, stage, current=(), evidence_tools=(), candidate_tools=()):
    """Return known skill IDs for the current turn, without altering archives.

    Discover: explicit requests first, newest relevant evidence routes next,
    then recent current skills. Current is ordered oldest to newest. Compare:
    required procedures plus candidate-specific routes and explicit requests;
    there is no numerical skill quota, and prior analysis context is not
    automatically carried into the decision stage.
    """
    known = {s["id"] for s in skill_catalog()}
    requested = _selected_ids(requested, known)
    current = _selected_ids(current, known)
    evidence = _routes(evidence_tools)
    candidates = _routes(candidate_tools)
    if stage == "discover":
        return _unique([*requested, *evidence, *reversed(current)])
    if stage == "compare":
        return _unique([*CONCLUSION_CORE, *candidates, *requested])
    raise ValueError("investment_filter_invalid_stage")


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _retrieval_order(record, index):
    """Use a supplied retrieval rank/score only when it is finite and valid."""
    match = record.get("retrieval_match")
    match = match if isinstance(match, dict) else {}
    for field in ("retrieval_rank", "rank"):
        rank = record.get(field, match.get(field))
        if type(rank) is int and rank > 0:
            return (0, rank, index)
    for field in ("score", "semantic_score", "vector_score", "rrf_score"):
        value = match.get(field, record.get(field))
        if _finite(value) and value > 0:
            return (1, -value, index)
    # Already-scoped semantic retrieval may expose only ordered records. Keep
    # that order instead of interpreting a zero lexical score as irrelevance.
    return (2, index, index)


def _supplied_relevance(record):
    match = record.get("retrieval_match")
    match = match if isinstance(match, dict) else {}
    return any(_finite(match.get(field, record.get(field))) and match.get(field, record.get(field)) > 0
               for field in ("score", "semantic_score", "vector_score", "rrf_score"))


def _counterexample(record):
    return (record.get("role") in {"counterexample", "counterexamples"}
            or record.get("kind") in {"counterexample", "counterexamples"}
            or record.get("is_counterexample") is True)


def _bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _excerpt_record(original):
    text = original["text"]
    offset = original.get("offset", 0)
    total = original.get("total_chars", offset + len(text))
    if type(offset) is not int or offset < 0 or type(total) is not int or total < offset + len(text):
        raise ValueError("investment_filter_invalid_excerpt_metadata")
    record = deepcopy(original)
    record.update(offset=offset, total_chars=total,
                  excerpt_truncated=bool(original.get("excerpt_truncated"))
                  or offset > 0 or total > len(text))
    return record


_UNIT_BOUNDARY = re.compile(r'''[。！？]+["'”’」』]*|[.!?]+["'”’]*(?=\s|$)|\r?\n[ \t]*\r?\n''')
_QUALIFICATION = re.compile(
    r"\b(?:however|unless|except|only if|only when|provided that|does not|do not|"
    r"cannot|must not|caveat|counterexample|limitation)\b|"
    r"(?:但是|然而|除非|僅當|只在|不代表|並非|不能|不可|限制條件|反例|失效條件)",
    re.IGNORECASE,
)


def _source_units(original):
    """Find complete exact source sentences/paragraphs, without a size quota."""
    text, spans, start = original["text"], [], 0
    for boundary in _UNIT_BOUNDARY.finditer(text):
        end = boundary.end()
        spans.append((start, end))
        start = end
    if start < len(text):
        spans.append((start, len(text)))
    spans = [(left + len(text[left:right]) - len(text[left:right].lstrip()),
              right - len(text[left:right]) + len(text[left:right].rstrip()))
             for left, right in spans if text[left:right].strip()]
    return spans


def _relevant_unit(query, original):
    """Choose a source unit locally; never use this score to reorder memories."""
    text, spans = original["text"], _source_units(original)
    if len(spans) == 1:
        return spans, 0, {0: {"score": 1.0}}
    documents = {i: ("", text[left:right], "") for i, (left, right) in enumerate(spans)}
    scores, _ = rank_documents(query, documents, retrieval_mode="bm25")
    best = max(range(len(spans)), key=lambda i: (scores[i]["score"], -i))
    return spans, best, scores


def _qualified_unit(query, original):
    """Keep a complete claim together with directly adjacent qualifications."""
    spans, best, scores = _relevant_unit(query, original)
    text = original["text"]
    if scores[best]["score"] <= 0 and (_supplied_relevance(original)
                                      or _retrieval_order(original, 0)[0] == 0):
        # A semantically selected passage may deliberately share no literal
        # terms with the question. Without a defensible local anchor, retain
        # that passage as an atomic unit or defer it for an explicit read.
        return 0, len(text)
    left = right = best
    # Repeated copies are not additional qualifications. Do not let repeated
    # caveats or unrelated prose silently expand a useful unit to a full book.
    seen = {normalize(text[slice(*spans[best])]).strip()}
    while right + 1 < len(spans):
        candidate = text[slice(*spans[right + 1])]
        normalized = normalize(candidate).strip()
        if normalized in seen or not _QUALIFICATION.search(candidate):
            break
        right += 1
        seen.add(normalized)
    if left and _QUALIFICATION.search(text[slice(*spans[best])]):
        # A qualifying sentence depends on the claim immediately before it.
        left -= 1
        seen.add(normalize(text[slice(*spans[left])]).strip())
    while left:
        candidate = text[slice(*spans[left - 1])]
        normalized = normalize(candidate).strip()
        if normalized in seen or not _QUALIFICATION.search(candidate):
            break
        # An applicability condition may precede the claim it restricts.
        left -= 1
        seen.add(normalized)
    return spans[left][0], spans[right][1]


def _automatic_passage(query, original):
    """Retain the selected retrieval span; reduce only unexcerpted raw text.

    Upstream retrieval has already selected evidence using lexical, vector and
    reranking signals. A second local lexical pass must not undo that choice.
    Explicit reads bypass this helper and retain their requested source page.
    """
    record = _excerpt_record(original)
    if (record["excerpt_truncated"] or original.get("retrieval_match")
            or type(original.get("retrieval_rank")) is int):
        return record
    spans, best, scores = _relevant_unit(query, record)
    if scores[best]["score"] <= 0:
        # Semantic callers may supply only ordered text. Do not replace their
        # evidence with an arbitrary prefix just because words differ.
        return record
    start, end = _qualified_unit(query, record)
    left = next(i for i, span in enumerate(spans) if span[0] == start)
    right = next(i for i, span in enumerate(spans) if span[1] == end)
    seen = {normalize(record["text"][slice(*spans[i])]).strip() for i in range(left, right + 1)}
    # Include adjacent useful, nonduplicated claims. Expansion is governed by
    # relevance and source boundaries, not a fixed number of sentences/chars.
    for direction in (-1, 1):
        index = left - 1 if direction < 0 else right + 1
        while 0 <= index < len(spans):
            candidate = record["text"][slice(*spans[index])]
            normalized = normalize(candidate).strip()
            if normalized in seen or (scores[index]["score"] <= 0 and not _QUALIFICATION.search(candidate)):
                break
            if direction < 0:
                left = index
            else:
                right = index
            seen.add(normalized)
            index += direction
    return _span_record(record, spans[left][0], spans[right][1])


def _span_record(original, left, right):
    record = _excerpt_record(original)
    record.update(text=original["text"][left:right], offset=record["offset"] + left,
                  excerpt_truncated=record["excerpt_truncated"] or left > 0 or right < len(original["text"]))
    return record


def _fit_around_unit(original, unit, budget, *, minimum=None):
    """Expand around the chosen complete unit without ever cutting that unit."""
    text = original["text"]
    full = _excerpt_record(original)
    if _bytes(full) <= budget:
        return full
    left, right = unit
    lower, upper = max(right - left, minimum or 0), len(text) - 1
    best = _span_record(original, left, right)
    if _bytes(best) > budget:
        return None
    while lower <= upper:
        size = (lower + upper) // 2
        # Spend the extra room on adjacent context, favoring the following
        # qualification. Source boundaries may shift the window, never the unit.
        begin = max(0, min(left - (size - (right - left)) // 4, len(text) - size))
        candidate = _span_record(original, begin, begin + size)
        if _bytes(candidate) <= budget:
            best, lower = candidate, size + 1
        else:
            upper = size - 1
    return best


def _fit_memories(query, ordered, budget):
    full = [_excerpt_record(record) for record in ordered]
    if _bytes(full) <= budget:
        return full
    # Admit only usable complete source units, in relevance order. A huge
    # unpunctuated unit is deferred to read_memory instead of becoming a few
    # meaningless characters; the caller still owns its full archive.
    chosen, selected = [], []
    for original in ordered:
        unit = _qualified_unit(query, original)
        minimum = _span_record(original, *unit)
        if _bytes([*selected, minimum]) <= budget:
            chosen.append((original, unit))
            selected.append(minimum)
    if not selected:
        return []
    remaining = budget - _bytes(selected)
    for index, (original, unit) in enumerate(chosen):
        allowance = remaining // (len(chosen) - index)
        current = selected[index]
        fitted = _fit_around_unit(original, unit, _bytes(current) + allowance)
        if fitted is not None:
            selected[index] = fitted
            remaining -= _bytes(fitted) - _bytes(current)
    # Give any spare capacity to the highest-priority still-partial passages.
    for index, (original, unit) in enumerate(chosen):
        if remaining <= 0:
            break
        current = selected[index]
        fitted = _fit_around_unit(original, unit, _bytes(current) + remaining, minimum=len(current["text"]))
        if fitted is not None:
            selected[index] = fitted
            remaining -= _bytes(fitted) - _bytes(current)
    assert _bytes(selected) <= budget
    return selected


def select_active_memories(query, records, *, max_bytes=None, preferred_ids=()):
    """Select useful exact passages within a runtime-provided byte budget.

    ``max_bytes`` measures the compact, non-ASCII-escaped UTF-8 JSON list. None
    preserves upstream retrieval spans and explicitly requested pages, without
    a count or character quota. Raw long text is reduced to a relevant complete
    claim with adjacent qualifications even when spare context is available.
    Preferred IDs survive relevance filtering. Upstream rank/semantic scores
    are authoritative; lexical checks here never replace the retrieval order.
    Source offsets and whole-memory lengths remain intact after further fits.
    """
    if not isinstance(query, str) or len(query) > 12000 or not isinstance(records, (list, tuple)):
        raise ValueError("investment_filter_invalid_memories")
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
        raise ValueError("investment_filter_invalid_budget")
    if not isinstance(preferred_ids, (list, tuple)) or any(not isinstance(v, (str, int)) or isinstance(v, bool) for v in preferred_ids):
        raise ValueError("investment_filter_invalid_preference")
    pool, seen = [], set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("text"), str):
            raise ValueError("investment_filter_invalid_memory_record")
        if not record["text"].strip():
            continue
        identity = record.get("id", record.get("memory_id"))
        if identity is not None:
            if not isinstance(identity, (str, int)) or isinstance(identity, bool):
                raise ValueError("investment_filter_invalid_memory_identity")
            if identity in seen:
                continue
            seen.add(identity)
        pool.append(record)
    if not pool:
        if preferred_ids:
            raise ValueError("investment_filter_unknown_memory")
        return []
    identities = {record.get("id", record.get("memory_id")): index for index, record in enumerate(pool)}
    if any(identifier not in identities for identifier in preferred_ids):
        raise ValueError("investment_filter_unknown_memory")
    documents = {index: (str(record.get("title") or ""), record["text"], "")
                 for index, record in enumerate(pool)}
    matches, _ = rank_documents(query, documents, retrieval_mode="bm25")
    lexical = lambda index: matches[index]["score"]
    ordered = sorted(range(len(pool)), key=lambda i: _retrieval_order(pool[i], i))
    relevant = [i for i in ordered if lexical(i) > 0 or _supplied_relevance(pool[i])
                or _retrieval_order(pool[i], i)[0] == 0]
    ordered = relevant or ordered
    preferred = _unique(identities[identifier] for identifier in preferred_ids)
    ordered = _unique([*preferred, *ordered])
    counter = next((i for i in ordered if _counterexample(pool[i])
                    and (lexical(i) > 0 or _supplied_relevance(pool[i])
                         or _retrieval_order(pool[i], i)[0] == 0)), None)
    if counter is not None and counter not in preferred and ordered.index(counter) > max(1, len(preferred)):
        ordered.remove(counter)
        ordered.insert(max(1, len(preferred)), counter)
    rows = [_excerpt_record(pool[i]) if i in preferred else _automatic_passage(query, pool[i])
            for i in ordered]
    if max_bytes is None:
        return rows
    if max_bytes < 2:
        return []
    return _fit_memories(query, rows, max_bytes)
