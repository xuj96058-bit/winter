"""Read-only, scoped knowledge inputs for executable research.

Knowledge prose is transient. Research ledgers receive only source-version
receipts, ranks and fixed review actions; no book excerpt or generated book
prose is copied into the independent research database.
"""
from __future__ import annotations

from copy import deepcopy
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from memory_training.knowledge_store import KnowledgeStore
from .research_engine import _source_map, _time
from .workbench.knowledge_chat import (build_knowledge_context, validate_source_snapshot,
                                       _valid_snapshot, _learning_version, _eligible_at)


TIME_NOTICE = "僅檢索截止時間前已知且目前仍有效的版本；不重建被覆寫的舊內容、舊模型或舊檢索政策。"
ROLE_NOTICE = "方法是研究指引；歷史案例與反例只供類比及質疑，不能充當本次事件的事實、財務輸入或已證實因果。"
DIAGNOSTIC_KEYS = {"algorithm", "requested_mode", "effective_mode", "fallback_reason", "embedding_model",
                   "model_fingerprint", "index_version", "min_similarity", "vector_backend", "rrf_k"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class ReadOnlyKnowledgeStore(KnowledgeStore):
    """Use existing schemas without the managed store's adoption/migrations."""
    def __init__(self, path):
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise ValueError("找不到指定的既有知識庫。")

    def _open(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db


def research_knowledge_store(knowledge_store=None, knowledge_db_path=None):
    if knowledge_store is not None and knowledge_db_path is not None:
        if Path(knowledge_store.path).resolve() != Path(knowledge_db_path).resolve():
            raise ValueError("知識庫物件與指定路徑不一致。")
    path = knowledge_db_path or (knowledge_store.path if knowledge_store is not None else None)
    return ReadOnlyKnowledgeStore(path) if path is not None else None


def research_query(draft, sources):
    """Keep the query independent of prior model outputs and retrieval results."""
    available = _source_map(sources, draft["as_of"])
    parts = [str(draft.get(key, "")) for key in ("title", "hypothesis", "counterargument", "sector")]
    for sid in sorted(available):
        source = available[sid]
        parts.extend([str(source.get("title", "")), str(source.get("text", ""))[:2500],
                      " ".join(map(str, source.get("drivers", [])))])
    return "\n".join(parts)[:12000]


def split_knowledge_roles(context):
    """Preserve the teaching filter; derived hypotheses never become methods."""
    roles = {"methods": [], "cases": [], "counterexamples": []}
    counter_ids = {edge[side] for edge in context.get("relations", [])
                   if edge.get("kind") in {"contradicts", "qualifies"}
                   for side in ("from_id", "to_id")}
    for item in context.get("memories", []):
        if item["memory_id"] in counter_ids:
            role = "counterexamples"
        elif item.get("hierarchy_role") == "case" or item.get("kind") in {"hypothesis", "observation"}:
            role = "cases"
        elif item.get("kind") in {"source_excerpt", "user_added", "summary"}:
            role = "methods"
        elif item.get("hierarchy_role") == "method" and item.get("kind") not in {"hypothesis", "observation"}:
            role = "methods"
        else:
            # Unclassified material is contextual, never financial evidence.
            role = "cases"
        roles[role].append(deepcopy(item))
    return roles


def _scope_versions(db, snapshot, relation_ids):
    """Version only the retrieved material, allowing unrelated same-book appends."""
    from memory_training.knowledge_graph import scoped_relations
    source_ids = sorted(row["id"] for row in snapshot["sources"])
    sources = []
    for source_id in source_ids:
        row = db.execute("SELECT id,status,content_hash,created_at FROM knowledge_sources WHERE id=?", (source_id,)).fetchone()
        if row is None or row["status"] != "ready":
            raise ValueError("知識來源已移除。")
        sources.append(dict(row))
    cutoff = _time(snapshot["as_of"])
    hierarchy_exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_hierarchy'").fetchone()
    memories = []
    for stamp in snapshot["memories"]:
        item = KnowledgeStore._memory(db, stamp["id"])
        if (item["status"] != "active" or item["revision"] != stamp["revision"]
                or _learning_version(item) != stamp["learning_version"]
                or not set(item["source_ids"]).issubset(source_ids) or not _eligible_at(db, item, cutoff)):
            raise ValueError("知識記憶已更新或不屬於截止時間前的選定來源。")
        hierarchy = db.execute("SELECT * FROM knowledge_hierarchy WHERE note_id=?", (item["id"],)).fetchone() if hierarchy_exists else None
        memories.append({"id": item["id"], "revision": item["revision"], "source_ids": sorted(item["source_ids"]),
            "content_sha256": _hash({key: item[key] for key in ("text", "title", "kind", "source_ids")}),
            "learning_version": _learning_version(item),
            "hierarchy_sha256": _hash(dict(hierarchy) if hierarchy else None)})
    current_relations = {edge["id"]: edge for edge in scoped_relations(
        db, source_ids, as_of=snapshot["as_of"], relation_ids=relation_ids)}
    relations = []
    for identifier in sorted(relation_ids, key=str):
        if identifier not in current_relations:
            raise ValueError("使用過的知識關係已更新或移除。")
        relations.append({"id": identifier, "fingerprint": _hash(current_relations[identifier])})
    return {"sources": sources, "memories": memories, "relations": relations}


def build_research_context(query, *, as_of, knowledge_store=None, knowledge_db_path=None,
                           knowledge_source_ids=(), retrieval_mode=None, knowledge_context=None):
    """Re-read supplied contexts under the current source/time scope.

    A cached context is only a revocation receipt, never authority to supply
    arbitrary text bearing another memory's identity.
    """
    store = research_knowledge_store(knowledge_store, knowledge_db_path)
    selected = list(dict.fromkeys(knowledge_source_ids))
    supplied = knowledge_context
    if supplied is not None:
        if store is None or not validate_source_snapshot(store, supplied.get("snapshot")):
            raise ValueError("知識來源已更新、移除或無法驗證，請重新檢索。")
        snapshot_ids = sorted(row["id"] for row in supplied["snapshot"]["sources"])
        if selected and sorted(selected) != snapshot_ids:
            raise ValueError("知識上下文不屬於本次選定的來源。")
        selected = selected or snapshot_ids
        snapshot_time = supplied["snapshot"].get("as_of")
        if snapshot_time is None or _time(snapshot_time) != _time(as_of):
            raise ValueError("知識上下文的截止時間與研究不一致。")
        if supplied.get("query_sha256") and supplied["query_sha256"] != _hash(query):
            raise ValueError("知識檢索收據不屬於目前的研究問題。")
    if not selected:
        return None
    if store is None:
        raise ValueError("已選擇知識來源，請明確傳入既有知識庫物件或路徑。")
    raw = build_knowledge_context(store, selected, query, as_of=as_of, max_chars=24000,
                                  max_memories=12, include_relations=True,
                                  retrieval_mode=retrieval_mode, retrieval_profile="research")
    with closing(store._open()) as db:
        db.execute("BEGIN")
        if not _valid_snapshot(db, raw["snapshot"]):
            raise ValueError("知識來源在檢索期間變更，請重試。")
        versions = _scope_versions(db, raw["snapshot"], [edge["id"] for edge in raw.get("relations", [])])
    return {"kind": "research_knowledge", "snapshot": raw["snapshot"],
            "scope_versions": versions,
            "query_sha256": _hash(query), "as_of": _time(as_of).isoformat(),
            "retrieval_diagnostics": raw.get("retrieval_diagnostics", {}),
            "coverage": raw.get("coverage", {}), "relations": raw.get("relations", []),
            "time_scope": TIME_NOTICE, "role_notice": ROLE_NOTICE,
            **split_knowledge_roles(raw)}


def knowledge_receipt(context):
    """An allowlisted, content-free receipt safe for independent ledgers."""
    if context is None:
        return None
    stamps = {row["id"]: row for row in context["snapshot"]["memories"]}
    refs = []
    for role in ("methods", "cases", "counterexamples"):
        for rank, item in enumerate(context.get(role, []), 1):
            stamp = stamps[item["memory_id"]]
            match = item.get("retrieval_match", {})
            scores = {key: value for key, value in match.items()
                      if key in {"score", "bm25_score", "lexical_score", "vector_score", "semantic_score", "bm25_rank", "vector_rank", "lexical_rank", "semantic_rank", "rrf_score"}
                      and type(value) in (int, float)}
            refs.append({"memory_id": item["memory_id"], "revision": stamp["revision"],
                         "learning_version": stamp["learning_version"],
                         "source_ids": sorted(item["source_ids"]), "role": role, "rank": rank,
                         "scores": scores})
    diagnostics = context.get("retrieval_diagnostics", {})
    safe_diagnostics = {key: deepcopy(value) for key, value in diagnostics.items()
                        if key in DIAGNOSTIC_KEYS | {"candidate_count", "memory_ids"}}
    # Some callers expose the shared ranker's diagnostics as a nested object.
    if isinstance(diagnostics.get("retrieval"), dict):
        safe_diagnostics["retrieval"] = {key: deepcopy(value) for key, value in diagnostics["retrieval"].items()
            if key in DIAGNOSTIC_KEYS}
    receipt = {"version": 1, "snapshot": deepcopy(context["snapshot"]),
               "scope_versions": deepcopy(context["scope_versions"]),
               "query_sha256": context["query_sha256"], "as_of": context["as_of"],
               "refs": refs, "retrieval_diagnostics": safe_diagnostics,
               "time_scope": TIME_NOTICE, "role_notice": ROLE_NOTICE}
    receipt["fingerprint"] = _hash(receipt)
    return receipt


def validate_research_receipt(receipt, *, knowledge_store=None, knowledge_db_path=None):
    try:
        store = research_knowledge_store(knowledge_store, knowledge_db_path)
    except (ValueError, OSError):
        return False
    if store is None or not isinstance(receipt, dict):
        return False
    body = {key: value for key, value in receipt.items() if key != "fingerprint"}
    try:
        if receipt.get("fingerprint") != _hash(body):
            return False
        if "scope_versions" not in receipt:
            return validate_source_snapshot(store, receipt.get("snapshot"))
        snapshot = receipt["snapshot"]
        if (_time(receipt["as_of"]) != _time(snapshot["as_of"])
                or snapshot["fingerprint"] != _hash({key: value for key, value in snapshot.items() if key != "fingerprint"})):
            return False
        with closing(store._open()) as db:
            db.execute("BEGIN")
            current = _scope_versions(db, receipt["snapshot"],
                                      [edge["id"] for edge in receipt["scope_versions"]["relations"]])
            if current != receipt["scope_versions"]:
                return False
            refs = receipt["refs"]
            by_id = {item["id"]: item for item in current["memories"]}
            if len(refs) != len(by_id) or {ref["memory_id"] for ref in refs} != set(by_id):
                return False
            return all(ref["revision"] == by_id[ref["memory_id"]]["revision"]
                       and ref["learning_version"] == by_id[ref["memory_id"]]["learning_version"]
                       and ref["source_ids"] == by_id[ref["memory_id"]]["source_ids"] for ref in refs)
    except (ValueError, KeyError, TypeError, sqlite3.Error):
        return False


def method_plan_fingerprint(plan):
    return _hash({key: value for key, value in plan.items() if key != "knowledge_retrieval"})


def bind_method_plan_receipt(receipt, plan):
    """Freeze selection metadata so replay never depends on a new encoder."""
    result = deepcopy(receipt)
    result["method_plan_sha256"] = method_plan_fingerprint(plan)
    result["fingerprint"] = _hash({key: value for key, value in result.items() if key != "fingerprint"})
    return result


def replay_method_plan(draft, sources, receipt):
    """Validate immutable selection inputs; numerical outputs are recomputed."""
    from .research_methods import _hash as method_hash
    plan = deepcopy(draft.get("analyst_methods", {}).get("plan"))
    if (not isinstance(plan, dict) or plan.get("knowledge_retrieval") != receipt
            or receipt.get("method_plan_sha256") != method_plan_fingerprint(plan)):
        raise ValueError("保存的知識方法計畫與檢索收據不一致。")
    if (receipt.get("query_sha256") != _hash(research_query(draft, sources))
            or _time(receipt["as_of"]) != _time(draft["as_of"])
            or _time(receipt["snapshot"]["as_of"]) != _time(draft["as_of"])
            or plan.get("requested_method_ids") != draft.get("analyst_method_ids")):
        raise ValueError("研究問題、指定方法或截止時間已改變，請明確選取知識來源重新分析。")
    smap = _source_map(sources, draft["as_of"])
    if plan.get("research_source_sha256") != method_hash([smap[sid] for sid in sorted(smap)]):
        raise ValueError("研究事件來源已改變，不能沿用舊的知識方法計畫。")
    return plan


def knowledge_review_actions(receipt):
    if not receipt:
        return []
    labels = {"methods": "核對所檢索方法的適用條件、限制與本次證據缺口。",
              "cases": "比較歷史案例與本次事件的情境差異；歷史假說及結果不可當作本次事件證據。",
              "counterexamples": "逐項檢查反證與限制是否適用；取得本次事件原始來源後才能改變結論。"}
    return [{"action": "review_knowledge_" + role, "label": label,
             "memory_refs": [deepcopy(ref) for ref in receipt["refs"] if ref["role"] == role],
             "status": "requires_review"} for role, label in labels.items()
            if any(ref["role"] == role for ref in receipt["refs"])]
