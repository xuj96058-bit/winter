"""Bounded book evidence retrieval and revocable, source-managed chat storage.

No remote model or network calls; optional embeddings run locally. Workbench chat storage should keep only the returned
run reference and a fixed placeholder. The actual user/assistant content lives
in the knowledge DB, where source deletion and editing already scrub linked
runs. Call load_book_chat_message before rendering or reusing any history.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import hashlib
from itertools import chain, islice, zip_longest
import json
import re

from memory_training import memory_agent as memory
from memory_training.knowledge_graph import graph_fingerprint, scoped_relations
from .knowledge_hierarchy import ranked_hierarchy
from .knowledge_excerpt import select_excerpt
from .knowledge_retrieval import (ALGORITHM, diverse_order, normalize, protect_lexical_candidates, public_match,
                                  query_terms, rank_documents)


VERSION = 2
MAX_SOURCES = 8


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_dump(value).encode("utf-8")).hexdigest()


def _ids(source_ids, *, limit=MAX_SOURCES):
    if not isinstance(source_ids, (list, tuple)) or any(not isinstance(x, str) or not x or len(x) > 200 for x in source_ids):
        raise ValueError("書籍來源識別碼無效。")
    result = sorted(set(source_ids))
    if limit is not None and len(result) > limit:
        raise ValueError("一次對話最多選擇八個書籍來源。")
    return result


def _source_snapshot(db, source_ids):
    from memory_training.knowledge_store import KnowledgeStore
    sources = []
    for source_id in source_ids:
        row = db.execute("SELECT status FROM knowledge_sources WHERE id=?", (source_id,)).fetchone()
        if row is None or row[0] != "ready":
            raise ValueError("選取的書籍已刪除或不存在，請重新選擇。")
        summary = db.execute("SELECT status,body,updated_at FROM knowledge_source_learning WHERE source_id=?", (source_id,)).fetchone()
        sources.append({"id": source_id, "fingerprint": KnowledgeStore._source_fingerprint(db, source_id),
                        "learning_version": _hash(dict(summary) if summary else {})})
    return sources


def _learning_version(item):
    learning = item["learning"]
    return _hash({key: learning.get(key) for key in ("status", "revision", "body", "updated_at")})


def _snapshot(sources, memories=(), *, graph_version=None, as_of=None):
    value = {"version": VERSION, "sources": sources, "memories": list(memories),
             "graph_fingerprint": graph_version, "as_of": as_of}
    return {**value, "fingerprint": _hash(value)}


def capture_source_snapshot(store, source_ids):
    """Only IDs, hashes and version identifiers; safe for workbench metadata."""
    selected = _ids(source_ids)
    with closing(store._open()) as db:
        db.execute("BEGIN")
        return _snapshot(_source_snapshot(db, selected), graph_version=graph_fingerprint(db, selected))


def _valid_snapshot(db, snapshot):
    try:
        if not isinstance(snapshot, dict) or type(snapshot.get("version")) is not int:
            return False
        fields = {"version", "sources", "memories", "fingerprint"}
        if snapshot["version"] == VERSION:
            fields |= {"graph_fingerprint", "as_of"}
        elif snapshot["version"] != 1:
            return False
        if (set(snapshot) != fields or not isinstance(snapshot["sources"], list)
                or not isinstance(snapshot["memories"], list)):
            return False
        core = {key: snapshot[key] for key in fields - {"fingerprint"}}
        if snapshot["fingerprint"] != _hash(core):
            return False
        for item in snapshot["sources"]:
            if not isinstance(item, dict) or set(item) != {"id", "fingerprint", "learning_version"}:
                return False
        # Snapshot validity is about provenance, not the reading UI's selection
        # quota. Research may legitimately span all caller-authorized sources.
        ids = _ids([item["id"] for item in snapshot["sources"]], limit=None)
        if not ids or len(ids) != len(snapshot["sources"]) or _source_snapshot(db, ids) != snapshot["sources"]:
            return False
        cutoff = None
        if snapshot["version"] == VERSION:
            if snapshot["graph_fingerprint"] != graph_fingerprint(db, ids):
                return False
            if snapshot["as_of"] is not None:
                cutoff = memory.timestamp(snapshot["as_of"])
        from memory_training.knowledge_store import KnowledgeStore
        for item in snapshot["memories"]:
            if (not isinstance(item, dict) or set(item) != {"id", "revision", "learning_version"}
                    or type(item["id"]) is not int or type(item["revision"]) is not int):
                return False
            current = KnowledgeStore._memory(db, item["id"])
            if (current["status"] != "active" or current["revision"] != item["revision"]
                    or not set(current["source_ids"]).issubset(ids)
                    or _learning_version(current) != item["learning_version"]
                    or not _eligible_at(db, current, cutoff)):
                return False
        return True
    except (ValueError, TypeError, KeyError):
        return False


def validate_source_snapshot(store, snapshot):
    with closing(store._open()) as db:
        db.execute("BEGIN")
        return _valid_snapshot(db, snapshot)


def _normalize(text):
    return normalize(text)


def _terms(query):
    return query_terms(query)


def _excerpt(text, terms, limit):
    return select_excerpt(text, terms, limit)


def _available_by(value, cutoff):
    if cutoff is None:
        return True
    try:
        return memory.timestamp(value, legacy=True) <= cutoff
    except (ValueError, TypeError, AttributeError):
        return False


def _eligible_at(db, item, cutoff):
    """Current versions only; a cutoff does not reconstruct overwritten text."""
    if cutoff is None:
        return True
    dates = [item["created_at"], item["updated_at"]]
    dates.extend(source["created_at"] for source in item["sources"])
    event = db.execute("SELECT imported_at,available_at FROM event_imports WHERE note_id=?", (item["id"],)).fetchone()
    if event:
        dates.extend(event)
    return all(_available_by(value, cutoff) for value in dates)


def _understanding(item, limit, cutoff=None, *, terms=None):
    learning = item["learning"]
    if (learning["status"] != "ready" or learning["revision"] != item["revision"]
            or not _available_by(learning["updated_at"], cutoff)):
        return {}, False
    body = learning["body"]
    result, truncated = {}, False
    for key in ("summary", "conditions", "limitations", "research_use"):
        value = body.get(key, "")
        if isinstance(value, str) and value:
            result[key], clipped = _excerpt(value, terms or (), limit)
            truncated |= clipped
    observations = body.get("image_observations", [])
    if isinstance(observations, list):
        visual = []
        for entry in observations[:8]:
            if not isinstance(entry, dict) or "image_id" not in entry:
                continue
            row = {"image_id": entry["image_id"]}
            for key in ("observation", "inference", "limitations"):
                value = entry.get(key, "")
                if isinstance(value, str):
                    row[key], clipped = _excerpt(value, terms or (), limit)
                    truncated |= clipped
            visual.append(row)
        if visual:
            result["image_observations"] = visual
        truncated |= len(observations) > 8
    return result, truncated


def _understanding_text(item, cutoff):
    """Rank visible prose, never incidental JSON keys such as 'conditions'."""
    # Stored learning bodies are already bounded to 24,000 characters. Rank
    # their full visible prose, then choose bounded excerpts for the request.
    body = _understanding(item, 24000, cutoff)[0]
    parts = [value for value in body.values() if isinstance(value, str)]
    for row in body.get("image_observations", []):
        parts.extend(value for key, value in row.items() if key != "image_id" and isinstance(value, str))
    return "\n".join(parts)


def _expand_ranked(ranked, candidates, relations, max_memories, max_hops):
    """Reserve bounded space for connected evidence without traversing every seed.

    Provenance edges run child -> parent. Walking parent -> every generated
    hypothesis would let repetitive Agent prose crowd out original evidence.
    Other relation kinds may be inspected from either endpoint; their original
    direction remains explicit in the delivered relation record.
    """
    base = ranked[:max_memories]
    if not base or max_hops == 0 or max_memories == 1:
        return base, {}
    items = {item["id"]: item for item in candidates}
    base_ids = {item["id"] for item in base}
    priority = {"contradicts": 0, "qualifies": 1, "supersedes": 2,
                "derived_from": 3, "supports": 4, "related": 5}
    edges = sorted(relations, key=lambda edge: (priority.get(edge["kind"], 9), str(edge["id"])))
    frontier = [item["id"] for item in base[:2]]
    visited = set(frontier)
    paths, additions = {}, []
    # At most half of a full context is displaced by relationship expansion.
    limit = min(max_memories - 1, max(2, max_memories - len(base)))
    for hop in range(1, max_hops + 1):
        upcoming = []
        for edge in edges:
            for anchor in frontier:
                if edge["from_id"] == anchor:
                    target = edge["to_id"]
                elif edge["to_id"] == anchor and edge["kind"] != "derived_from":
                    target = edge["from_id"]
                else:
                    continue
                if target not in items or target in visited:
                    continue
                visited.add(target)
                if target in base_ids and edge["kind"] not in ("contradicts", "qualifies"):
                    continue
                paths[target] = {"method": "relation", "via_memory_id": anchor,
                                 "relation_id": edge["id"], "kind": edge["kind"], "hop": hop}
                additions.append(target)
                upcoming.append(target)
                if len(additions) >= limit:
                    break
            if len(additions) >= limit:
                break
        if len(additions) >= limit or not upcoming:
            break
        frontier = upcoming
    result, included = [], set()

    def append(identifier):
        if identifier in included or len(result) >= max_memories:
            return
        path = paths.get(identifier)
        if path and path["via_memory_id"] not in included:
            append(path["via_memory_id"])
        if len(result) < max_memories:
            included.add(identifier)
            result.append(items[identifier])

    # A parent source excerpt is useful grounding even when only its generated
    # hypothesis contained the query words. Preserve source-first behavior.
    grounding = [identifier for identifier in additions
                 if paths[identifier]["kind"] == "derived_from"
                 and items[identifier]["kind"] in ("source_excerpt", "user_added")]
    for identifier in grounding[:1]:
        included.add(identifier)
        result.append(items[identifier])
    append(base[0]["id"])
    for identifier in additions:
        append(identifier)
    for item in base:
        append(item["id"])
    return result, {key: value for key, value in paths.items() if key in included}


def _retrieval_diagnostics(context):
    """Diagnostics describe only admitted records, including after budget cuts."""
    rows = context["memories"]
    context["retrieval_diagnostics"].update(
        memory_ids=[row["memory_id"] for row in rows],
        matched_concepts=sorted({concept for row in rows
            for concept in row.get("retrieval_match", {}).get("matched_concepts", [])})[:8])


def _retrieved_excerpt(text, terms, limit, match):
    """Keep a semantic-only match at its exact original-text coordinates."""
    span = match.get("_semantic_span", {})
    if (span.get("field") != "original" or type(span.get("start")) is not int
            or type(span.get("end")) is not int or not 0 <= span["start"] < span["end"] <= len(text)):
        return _excerpt(text, terms, limit)
    if len(text) <= limit:
        return text, False
    width = span["end"] - span["start"]
    start = max(0, span["start"] - max(0, limit - width) // 4)
    start = min(start, max(0, len(text) - limit))
    return text[start:start + limit], True


def _retrieved_offset(text, excerpt, match):
    """Carry the selected occurrence, including repeated identical passages."""
    span = match.get("_semantic_span", {})
    if (span.get("field") == "original" and type(span.get("start")) is int
            and type(span.get("end")) is int and 0 <= span["start"] < span["end"] <= len(text)):
        width = span["end"] - span["start"]
        start = max(0, span["start"] - max(0, len(excerpt) - width) // 4)
        start = min(start, max(0, len(text) - len(excerpt)))
        if text[start:start + len(excerpt)] == excerpt:
            return start
    offset = text.find(excerpt)
    if offset < 0:
        raise ValueError("Retrieved passage is not exact source text.")
    return offset


def build_knowledge_context(store, source_ids, query, *, max_chars=18000, max_memories=8,
                            as_of=None, include_relations=True, max_hops=1, retrieval_mode=None,
                            retrieval_profile="reading", retrieval_trace=None, cover_sources=False):
    """Return valid JSON-sized evidence, with explicit partial retrieval coverage.

    Ranking uses local BM25/concepts and optional offline semantic embeddings. Only
    active memories whose complete provenance is among selected books may enter
    the request. Source excerpts rank before ungrounded derived hypotheses when
    relevance ties. No stale understanding or stale book summary is included.
    """
    if retrieval_profile not in {"reading", "research"}:
        raise ValueError("retrieval_profile must be 'reading' or 'research'.")
    selected = _ids(source_ids, limit=None if retrieval_profile == "research" else MAX_SOURCES)
    if retrieval_trace is not None:
        if not isinstance(retrieval_trace, dict):
            raise ValueError("retrieval_trace must be a dictionary.")
        retrieval_trace.clear()
        retrieval_trace.update(profile=retrieval_profile, stages={}, candidates={}, budgets=[])
    def record_stage(name, items):
        if retrieval_trace is not None:
            retrieval_trace["stages"][name] = [item["id"] for item in items]
    if not isinstance(query, str) or len(query) > 12000:
        raise ValueError("書籍問題過長或格式無效。")
    if type(max_chars) is not int or not 768 <= max_chars <= 100000:
        raise ValueError("書籍上下文上限需介於 768 與 100000 字元。")
    if type(max_memories) is not int or not 1 <= max_memories <= 50:
        raise ValueError("每次檢索需設定一至五十條記憶。")
    if type(include_relations) is not bool or type(max_hops) is not int or not 0 <= max_hops <= 2:
        raise ValueError("知識關係設定無效；最多擴展兩層。")
    cutoff = memory.timestamp(as_of) if as_of is not None else None
    cutoff_text = cutoff.isoformat() if cutoff else None
    with closing(store._open()) as db:
        db.execute("BEGIN")
        versions = _source_snapshot(db, selected)
        graph_version = graph_fingerprint(db, selected)
        books, candidates, seen, source_cache = [], [], set(), {}
        for source_id in selected:
            source = store._source(db, source_id)
            source_cache[source_id] = source
            if not _available_by(source["created_at"], cutoff):
                continue
            learning = source["learning"]
            summary_visible = learning["status"] == "ready" and _available_by(learning["updated_at"], cutoff)
            summary_body = learning["body"] if summary_visible else {}
            summary = {key: summary_body[key][:700] for key in ("summary", "limitations")
                       if isinstance(summary_body.get(key), str)}
            books.append({"source_id": source_id, "title": source["title"], "status": source["status"],
                          "total_count": learning["total_count"], "ready_count": learning["ready_count"],
                          "summary_status": learning["status"] if summary_visible or cutoff is None else "unavailable_at_cutoff", "summary": summary,
                          "summary_truncated": any(len(summary_body[key]) > 700 for key in summary),
                          "coverage": {"retrieved_count": 0, "omitted_count": learning["total_count"]}})
            note_ids = [row[0] for row in db.execute("SELECT note_id FROM knowledge_memory_sources WHERE source_id=? ORDER BY note_id", (source_id,))]
            for note_id in note_ids:
                if note_id in seen:
                    continue
                item = store._memory(db, note_id, source_cache)
                if (item["status"] != "active" or not set(item["source_ids"]).issubset(selected)
                        or not _eligible_at(db, item, cutoff)):
                    continue
                seen.add(note_id)
                candidates.append(item)
        # Report book excerpts separately from Agent hypotheses/observations.
        # Counts follow the same complete-provenance scope as actual retrieval.
        for book in books:
            eligible = [item for item in candidates if book["source_id"] in item["source_ids"]]
            originals = [item for item in eligible if item["kind"] in ("source_excerpt", "user_added")]
            derived = [item for item in eligible if item["kind"] not in ("source_excerpt", "user_added")]
            current = lambda item: (item["learning"]["status"] == "ready" and item["learning"]["revision"] == item["revision"]
                                    and _available_by(item["learning"]["updated_at"], cutoff))
            excluded = book["total_count"] - len(eligible)
            book.update(source_total_count=book["total_count"] if cutoff is None else len(eligible),
                        excluded_provenance_count=excluded if cutoff is None else 0,
                        total_count=len(eligible), ready_count=sum(current(item) for item in eligible),
                        original_total_count=len(originals), original_ready_count=sum(current(item) for item in originals),
                        derived_total_count=len(derived), derived_ready_count=sum(current(item) for item in derived))
            if excluded:
                # A source-level summary may incorporate a mixed-source note.
                # Do not disclose it when its other book has not been selected.
                book["summary"] = {}
                book["summary_truncated"] = True
        fields = {item["id"]: (item["title"], item["text"],
                                _understanding_text(item, cutoff)) for item in candidates}
        identities = {item["id"]: {"revision": item["revision"], "learning_version": _learning_version(item)}
                      for item in candidates}
        matches, query_profile = rank_documents(query, fields, retrieval_mode=retrieval_mode,
            namespace=str(store.path.resolve()), identities=identities, retrieval_profile=retrieval_profile)
        retrieval = query_profile.get("retrieval", {"algorithm": ALGORITHM})
        record_stage("eligible", candidates)
        if retrieval_trace is not None:
            retrieval_trace["diagnostics"] = dict(retrieval)
            retrieval_trace["channels"] = {
                "lexical": sorted((ident for ident, match in matches.items()
                                   if match.get("lexical_score", match["score"]) > 0),
                                  key=lambda ident: (-matches[ident].get("lexical_score", matches[ident]["score"]), str(ident))),
                "semantic": sorted((ident for ident, match in matches.items() if match.get("semantic_rank")),
                                   key=lambda ident: matches[ident]["semantic_rank"])}
            for item in candidates:
                match = matches[item["id"]]
                retrieval_trace["candidates"][str(item["id"])] = {
                    "kind": item["kind"], "revision": item["revision"],
                    **{key: match[key] for key in ("score", "lexical_score", "semantic_score", "lexical_rank", "semantic_rank")
                       if key in match}}
        terms = query_profile["excerpt_terms"]
        def score(item):
            return (-matches[item["id"]]["score"], item["kind"] not in ("source_excerpt", "user_added"), item["id"])
        overview_words = r"概覽|總覽|總結|摘要|重點|整本|全書|核心觀點|概览|总览|总结|重点|全书|核心观点|\boverview\b|\bsummary\b|\bsummari[sz]e\b"
        normalized_query = _normalize(query)
        negation = r"(?:不要|不用|不需要|(?<!分)[別别])"
        overview = bool(re.search(overview_words, normalized_query)) and not re.search(
            negation + r".{0,3}(?:" + overview_words + r")|\b(?:don't|do not)\s+summari[sz]e\b", normalized_query)
        document_intent = r"比較|比较|對比|对比|解讀|解读|\b(?:compare|comparison|contrast|interpret)\b"
        cover_documents = cover_sources and (overview or (
            re.search(document_intent, normalized_query) and not re.search(
                negation + r".{0,3}(?:" + document_intent + r")|\b(?:don't|do not)\s+(?:compare|contrast|interpret)\b", normalized_query)))
        visual_query = bool(re.search(r"圖|图|\b(?:image|chart|picture|screenshot|photo)s?\b", normalized_query))
        ranked = sorted((item for item in candidates if overview or score(item)[0] < 0
                         or (visual_query and item.get("image_count", 0))), key=score)
        relevance_ranked = list(ranked)
        record_stage("fusion", ranked)
        originals = [item for item in ranked if item["kind"] in ("source_excerpt", "user_added")]
        originals = diverse_order(originals, matches, max_memories)
        record_stage("originals_after_diversity", originals)
        derived = [item for item in ranked if item["kind"] not in ("source_excerpt", "user_added")]
        asks_results = bool(re.search(
            r"回測|實驗|研究結果|\bbacktests?\b|\bexperiments?\b|"
            r"(?:策略|方案|組合|\bstrategy\b|\bportfolio\b).{0,24}"
            r"(?:績效|收益|回撤|結果|\bperformance\b|\bresults?\b|\breturns?\b|\bdrawdowns?\b)|"
            r"\b(?:my|our|this)\s+(?:portfolio|strategy)\b", normalized_query))
        if asks_results and "原文" not in normalized_query:
            # Keep at least one original item ahead of generated prose even if
            # the character budget ends before the entire item limit is used.
            original_slots = min(len(originals), 2, max_memories)
            ranked = originals[:1] + derived[:max_memories - original_slots] + originals[1:original_slots]
            if len(ranked) < max_memories:
                ranked += originals[original_slots:max_memories - len(ranked) + original_slots]
        else:
            # Repeated Agent hypotheses must not out-rank the book that they
            # were derived from. Reserve all but two slots for original text.
            original_slots = max(1, max_memories - 2)
            if retrieval_profile == "reading" and retrieval.get("effective_mode") == "hybrid":
                originals = protect_lexical_candidates(originals, matches, original_slots)
                retrieval["selection_policy"] = "original_lexical_guard_fair_budget_v2"
                record_stage("originals_after_lexical_protection", originals)
            ranked = originals[:original_slots] + derived[:max(0, min(2, max_memories - min(len(originals), original_slots)))]
            ranked += originals[original_slots:original_slots + max(0, max_memories - len(ranked))]
        record_stage("after_original_derived_quota", ranked)
        candidate_ids = {item["id"] for item in candidates}
        relations = [edge for edge in scoped_relations(db, selected, as_of=cutoff_text)
                     if edge["from_id"] in candidate_ids and edge["to_id"] in candidate_ids] if include_relations else []
        ranked, paths = _expand_ranked(ranked, candidates, relations, max_memories, max_hops)
        record_stage("after_relations", ranked)
        hierarchy_roles = {}
        explicit_evidence = bool(re.search(r'原文|逐字|原圖|原图|圖片|图片|圖中|图中|附圖|附图|圖表|图表|\b(?:image|chart|picture|screenshot|photo)s?\b', normalized_query))
        if not asks_results and not explicit_evidence:
            curated, hierarchy_roles = ranked_hierarchy(db, candidates, relevance_ranked[:max_memories],
                overview=overview, cutoff=cutoff, limit=max_memories,
                mandatory_pairs=[(path['via_memory_id'],ident) for ident, path in paths.items()
                                 if path['kind'] in ('contradicts','qualifies')])
            if hierarchy_roles:
                if overview:
                    ranked = curated
                else:
                    # A linked case is organizational context, not evidence of
                    # relevance. Preserve the scored evidence/counterevidence
                    # order; only directly relevant hierarchy records may fill
                    # remaining slots. A weak hit must not replace eight good
                    # excerpts with a generic method and its attached examples.
                    included = {item["id"] for item in ranked}
                    ranked += [item for item in curated if item["id"] not in included
                               and matches[item["id"]]["score"] > 0][:max(0, max_memories - len(ranked))]
        if cover_documents:
            # Reserve original evidence from every eligible document before
            # filling spare slots with normally ranked evidence. When a generic
            # comparison contains no matching terms, sample the files in turn.
            by_document = {identifier: [] for identifier in source_ids}
            for item in sorted((it for it in candidates if it["kind"] == "source_excerpt"), key=score):
                for identifier in item["source_ids"]:
                    by_document[identifier].append(item)
            representatives = [rows[0] for rows in by_document.values() if rows]
            rounds = islice(zip_longest(*by_document.values()), max_memories)
            fallback = (item for row in rounds for item in row if item)
            ordered = {}
            for item in chain(representatives, ranked, fallback):
                ordered.setdefault(item["id"], item)
                if len(ordered) == max_memories:
                    break
            ranked = list(ordered.values())
        selected_source_ids = {source for item in ranked for source in item["source_ids"]}
        record_stage("before_context_budget", ranked)
        for book in books:
            if not overview and book["source_id"] not in selected_source_ids:
                book["summary"] = {}
        context = {"kind": "book_knowledge", "books": books, "memories": [], "relations": [],
                   "coverage": {"available_count": len(candidates), "retrieved_count": 0,
                                "omitted_count": len(candidates), "partial": bool(candidates),
                                "text_truncated": False, "limit_chars": max_chars,
                                "selection": ("Local BM25/dense fusion and scoped relationships; partial retrieval"
                                              if retrieval.get("effective_mode") == "hybrid" else
                                              "Local BM25, bilingual concepts and scoped relationships; partial retrieval"),
                                "max_hops": max_hops if include_relations else 0},
                   "snapshot": _snapshot(versions, graph_version=graph_version, as_of=cutoff_text),
                   "retrieval_diagnostics": {**retrieval,
                       "query_concepts": query_profile["query_concepts"][:8],
                       "matched_concepts": [], "memory_ids": [], "candidate_count": len(candidates)}}
        if hierarchy_roles:
            context['hierarchy_notice'] = '總覽可按方法、案例及原始證據整理；具體問題保留相關性排序。方法步驟含整理者操作化；案例歸屬是組織關係，不代表已證實方法或因果。'
            if overview:
                context['coverage']['selection'] = 'Curated overview with methods, cases and scoped original evidence; partial retrieval'
        if cutoff is not None:
            context["as_of"] = cutoff_text
            context["time_scope"] = "僅提供截止時間前已知且目前仍有效的版本；不重建舊版內容、模型或檢索政策。"
        ranked_ids = {item["id"] for item in ranked}
        path_edges = {path["relation_id"] for path in paths.values()}
        ordered_edges = sorted(relations, key=lambda edge: (
            edge["id"] not in path_edges, edge["kind"] not in ("contradicts", "qualifies"), str(edge["id"])))
        for edge in ordered_edges:
            if edge["from_id"] not in ranked_ids or edge["to_id"] not in ranked_ids:
                continue
            row = {key: edge[key] for key in ("id", "from_id", "to_id", "kind", "origin", "known_at")}
            row["status"] = edge["status"]
            if edge.get("inference"):
                info = edge["inference"]
                row["inference"] = {key: info[key] for key in ("provider", "model", "confidence", "prompt_version")}
                for key in ("from_quote", "to_quote", "conditions"):
                    row["inference"][key] = info[key][:600]
                row["inference"]["conditions_truncated"] = len(info["conditions"]) > 600
            row["reason"] = edge["reason"][:320]
            row["reason_truncated"] = len(edge["reason"]) > 320
            if len(_dump(context["relations"] + [row])) > max_chars // 4:
                continue
            context["relations"].append(row)
            if len(context["relations"]) >= max_memories * 2:
                break
        if context["relations"]:
            context["relation_notice"] = "關係可能來自來源依賴、使用者標註或 Agent 推斷，須連同原文與適用條件判讀；inferred 尚未經使用者確認，confidence 僅是模型自評。主題相關不代表支持或因果，已標註不代表已驗證。"
        # Source/version metadata must remain complete; reduce summaries first.
        for book in reversed(books):
            if len(_dump(context)) <= max_chars * .45:
                break
            if book["summary"]:
                book["summary"] = {}
                book["summary_truncated"] = True
        if ranked and max_chars - len(_dump(context)) < 1000:
            # Detailed hybrid index fingerprints are useful for diagnostics but
            # must not displace all ranked evidence in a small chat context.
            # The complete diagnostics remain in retrieval_trace when requested;
            # source revisions and revocation snapshots are never compacted.
            essential = {"requested_mode", "effective_mode", "algorithm", "fallback_reason",
                         "query_concepts", "matched_concepts", "memory_ids", "candidate_count",
                         "retrieval_profile", "selection_policy"}
            diagnostics = context["retrieval_diagnostics"]
            if set(diagnostics) - essential:
                context["retrieval_diagnostics"] = {key: value for key, value in diagnostics.items() if key in essential}
                context["retrieval_diagnostics"]["details_truncated"] = True
        if len(_dump(context)) > max_chars:
            raise ValueError("所選書籍的來源資訊超過上限，請減少書籍數量。")
        snapshots = []
        selected_memories = ranked[:max_memories]
        fair_budget = cover_documents or (retrieval_profile == "reading" and retrieval.get("effective_mode") == "hybrid")
        for position, item in enumerate(selected_memories):
            before_row_chars = len(_dump(context))
            remaining = max_chars - before_row_chars
            if remaining < 650:
                break
            # Spread the same total request budget across selected candidates.
            # Otherwise early long passages can consume the budget and silently
            # remove a relevant eighth result even though ranking selected it.
            allowance = max(650, remaining // (len(selected_memories) - position) - 64) if fair_budget else remaining
            text_limit = min(1900, max(180, allowance // 2 if fair_budget else remaining // 3))
            text, clipped = _retrieved_excerpt(item["text"], terms, text_limit, matches[item["id"]])
            learning_limit = min(160, max(80, allowance // 16)) if fair_budget else min(380, max(80, remaining // 12))
            understanding, clipped_learning = _understanding(item, learning_limit, cutoff, terms=terms)
            row = {"memory_id": item["id"], "revision": item["revision"], "title": item["title"],
                   "kind": item["kind"], "locator": item["locator"], "source_ids": item["source_ids"],
                   "text": text, "text_offset": _retrieved_offset(item["text"], text, matches[item["id"]]),
                   "understanding": understanding,
                   "learning_status": item["learning"]["status"] if _available_by(item["learning"]["updated_at"], cutoff) else "unavailable_at_cutoff",
                   "truncated": clipped or clipped_learning}
            row["retrieval_match"] = public_match(matches[item["id"]])
            if item['id'] in hierarchy_roles:
                row['hierarchy_role'] = hierarchy_roles[item['id']]['role']
            if item.get("image_count", 0):
                row["image_count"] = item["image_count"]
            if item["id"] in paths:
                row["retrieval"] = paths[item["id"]]
            stamp = {"id": item["id"], "revision": item["revision"], "learning_version": _learning_version(item)}
            context["memories"].append(row)
            _retrieval_diagnostics(context)
            snapshots.append(stamp)
            context["snapshot"] = _snapshot(versions, snapshots, graph_version=graph_version, as_of=cutoff_text)
            # Trim field strings, never serialized JSON, when escaping consumes more budget.
            while (len(_dump(context)) > max_chars or (fair_budget and len(_dump(context)) - before_row_chars > allowance)) and len(row["text"]) > 160:
                row["text"], _ = _retrieved_excerpt(item["text"], terms, max(160, len(row["text"]) // 2), matches[item["id"]])
                row["text_offset"] = _retrieved_offset(item["text"], row["text"], matches[item["id"]])
                # A match can live in a saved condition rather than the raw
                # passage. Keep a small query-centered version or omit the
                # whole row below; do not silently discard that evidence.
                row["understanding"], _ = _understanding(item, 40 if fair_budget else 80, cutoff, terms=terms)
                row["truncated"] = True
            if len(_dump(context)) > max_chars:
                context["memories"].pop(); snapshots.pop()
                _retrieval_diagnostics(context)
                context["snapshot"] = _snapshot(versions, snapshots, graph_version=graph_version, as_of=cutoff_text)
                break
            if retrieval_trace is not None:
                retrieval_trace["budgets"].append({"memory_id": item["id"], "allowance_chars": allowance,
                    "original_chars": len(row["text"]), "understanding_chars": len(_dump(row["understanding"])),
                    "context_cost_chars": len(_dump(context)) - before_row_chars})
        for book in books:
            count = sum(book["source_id"] in item["source_ids"] for item in context["memories"])
            book["coverage"] = {"retrieved_count": count, "omitted_count": max(0, book["total_count"] - count)}
        count = len(context["memories"])
        context["coverage"].update(retrieved_count=count, omitted_count=len(candidates) - count,
                                   partial=count < len(candidates) or any(item["truncated"] for item in context["memories"]),
                                   text_truncated=any(item["truncated"] for item in context["memories"]))
        # Count replacements can add a few digits; remove the last record if needed.
        while len(_dump(context)) > max_chars and context["memories"]:
            context["memories"].pop(); snapshots.pop()
            _retrieval_diagnostics(context)
            context["snapshot"] = _snapshot(versions, snapshots, graph_version=graph_version, as_of=cutoff_text)
            count = len(context["memories"])
            context["coverage"].update(retrieved_count=count, omitted_count=len(candidates) - count, partial=True)
            for book in books:
                retrieved = sum(book["source_id"] in item["source_ids"] for item in context["memories"])
                book["coverage"] = {"retrieved_count": retrieved, "omitted_count": max(0, book["total_count"] - retrieved)}
        delivered = {item["memory_id"] for item in context["memories"]}
        context["relations"] = [edge for edge in context["relations"]
                                if edge["from_id"] in delivered and edge["to_id"] in delivered]
        delivered_edges = {edge["id"] for edge in context["relations"]}
        for item in context["memories"]:
            path = item.get("retrieval")
            if path and (path["via_memory_id"] not in delivered or path["relation_id"] not in delivered_edges):
                item.pop("retrieval")
        if not context["relations"]:
            context.pop("relation_notice", None)
        if len(_dump(context)) > max_chars:
            raise ValueError("書籍來源資訊超過上下文上限。")
        if retrieval_trace is not None:
            retrieval_trace["diagnostics"] = dict(retrieval)
            retrieval_trace["stages"]["delivered"] = [row["memory_id"] for row in context["memories"]]
            retrieval_trace["context_chars"] = len(_dump(context))
            retrieval_trace["max_chars"] = max_chars
            dropped = {}
            for item in candidates:
                ident = item["id"]
                if ident in delivered:
                    continue
                stage = next((name for name in ("fusion", "after_original_derived_quota", "after_relations", "before_context_budget", "delivered")
                              if ident not in retrieval_trace["stages"].get(name, [])), "delivered")
                dropped[str(ident)] = "context_budget" if stage == "delivered" else stage
            retrieval_trace["dropped_at"] = dropped
        return context


def load_knowledge_images(store, context):
    """Load only original images attached to the current retrieved memories.

    Keep bytes outside JSON context/history. Validate the same source snapshot
    before and after loading so removed or revised evidence is never reused.
    """
    from memory_training.knowledge_images import MAX_IMAGES, MAX_TOTAL_IMAGE_BYTES
    snapshot = context.get("snapshot", {})
    if not validate_source_snapshot(store, snapshot):
        raise ValueError("圖片來源已變更，請重新選擇來源並提問。")
    allowed = {item["id"] for item in snapshot["memories"]}
    images, seen, total_bytes = [], set(), 0
    for item in context.get("memories", []):
        memory_id = item["memory_id"]
        if memory_id not in allowed:
            raise ValueError("圖片不屬於本次檢索到的記憶。")
        if not item.get("image_count", 0):
            continue
        metadata = store.memory_images(memory_id)
        fresh = [entry for entry in metadata if entry["id"] not in seen]
        if len(images) + len(fresh) > MAX_IMAGES:
            raise ValueError("本次對話的原圖超過八張，請減少一併參考的來源後再提問。")
        total_bytes += sum(entry["size_bytes"] for entry in fresh)
        if total_bytes > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("本次對話的原圖合計超過 20 MB，請減少一併參考的來源。")
        for entry in store.memory_images(memory_id, include_content=True):
            if entry["id"] not in seen:
                seen.add(entry["id"])
                images.append({**entry, "memory_id": memory_id})
    if not validate_source_snapshot(store, snapshot):
        raise ValueError("圖片來源已變更，請以最新內容重新提問。")
    return images


def _metadata(metadata, snapshot):
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("對話來源資訊格式無效。")
    result = {}
    for key in ("provider", "model"):
        value = metadata.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", value) and not value.startswith("sk-"):
            result[key] = value
    if isinstance(metadata.get("usage"), dict):
        result["usage"] = {key: value for key, value in metadata["usage"].items()
                           if key in ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens")
                           and type(value) is int and value >= 0}
    valid = {item["id"] for item in snapshot["memories"]}
    if isinstance(metadata.get("memory_ids"), list):
        result["memory_ids"] = sorted({x for x in metadata["memory_ids"] if type(x) is int and x in valid})
    from .evidence_receipts import safe_receipts
    result.update(safe_receipts(metadata, snapshot))
    return result


def save_book_chat_message(store, snapshot, content, *, role="assistant", metadata=None):
    """Commit only if all selected source versions still match the request."""
    if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip() or len(content) > 100000:
        raise ValueError("書籍對話內容格式無效或過長。")
    with closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not _valid_snapshot(db, snapshot):
            raise ValueError("書籍或理解已更新，這次舊對話回應不會保存；請重新提問。")
        body = {"version": VERSION, "role": role, "content": content, "snapshot": deepcopy(snapshot),
                "source_ids": [item["id"] for item in snapshot["sources"]], "metadata": _metadata(metadata, snapshot)}
        run_id = memory.log(db, "book_chat", body)
        return {"run_id": run_id, "snapshot": deepcopy(snapshot)}


def load_book_chat_message(store, run_id):
    """Hydrate only current content; scrub changed learning versions on access."""
    if type(run_id) is not int or run_id <= 0:
        return {"status": "missing", "content": "", "role": "", "metadata": {}}
    with closing(store._open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT kind,body FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None or row["kind"] != "book_chat":
            return {"status": "missing", "content": "", "role": "", "metadata": {}}
        try:
            body = json.loads(row["body"])
        except (ValueError, TypeError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        if body.get("source_deleted"):
            return {"status": "deleted", "content": "", "role": "", "metadata": {}}
        if body.get("memory_changed"):
            return {"status": "stale", "content": "", "role": "", "metadata": {}}
        if (not _valid_snapshot(db, body.get("snapshot")) or body.get("role") not in ("user", "assistant")
                or not isinstance(body.get("content"), str)):
            db.execute("UPDATE runs SET body=? WHERE id=?", (memory.dump({"memory_changed": True,
                        "reason": "book_chat_snapshot_changed", "changed_at": memory.utc_now()}), run_id))
            return {"status": "stale", "content": "", "role": "", "metadata": {}}
        return {"status": "ready", "content": body["content"], "role": body["role"],
                "metadata": body.get("metadata", {}), "snapshot": body["snapshot"]}


def is_book_learning_request(prompt):
    """Narrow explicit bulk-learning intent, not a command extracted from quotes."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12000:
        return False
    text = re.sub(r"```[\s\S]*?```|`[^`]*`|「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"|(?<!\w)'[^']*'(?!\w)", " ", prompt)
    text = _normalize(text).strip()
    if re.search(r"不要|不需要|不用|先別|別再|(?:不|別|别)(?:學|学|理解|蒸|讀|读)|停止|取消|暫停|暂停|無須|无需|禁止|\bdon'?t\b|\bnot\b|\bnever\b|\bstop\b|\bcancel\b", text):
        return False
    if re.search(r"如何|怎麼|怎么|為什麼|为什么|是什麼|是什么|比較|比较|對比|对比|差別|区别|進度|进度|狀態|状态|已經|已经|學了多少|理解了多少|需要多少|需要多久|要多久|有沒有|有没有|告訴我|告诉我|是否完成|是否學|是否学|提示詞|提示词|範例|范例|\bstatus\b|\bcompare\b|\balready\b|\bhow\b|\bexplain\b|\bwhat\b|\bwhy\b|\btell me\b|\bwhether\b|\bexample\b", text):
        return False
    scope = bool(re.search(r"整本|全本|全部|所有|剩餘|剩余|\b(?:whole|entire|all|remaining)\b", text))
    action = bool(re.search(r"學習|学习|理解|蒸餾|蒸馏|學完|学完|讀完|读完|\b(?:learn|understand|distill|read)\b", text))
    if not scope or not action:
        return False
    request = bool(re.search(r"請|请|幫我|帮我|可以|能否|能不能|麻煩|麻烦|開始|开始|繼續|继续|\bplease\b|\bcan you\b|\bcould you\b|\bstart\b", text))
    if re.search(r"(?:學完|学完|讀完|读完|理解|完成)了[嗎吗?？]|\bhave you\b|\bdid you\b", text) and not request:
        return False
    # Short imperative forms such as '學習整本書' need no polite prefix.
    imperative = bool(re.match(r"(?:把.{0,30})?(?:學習|学习|理解|蒸餾|蒸馏|學完|学完|讀完|读完)|(?:learn|understand|distill|read)\b", text))
    return request or imperative
