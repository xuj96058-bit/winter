"""Local analyst-method retrieval and revocable storage for news judgements.

Book text and book-dependent model prose remain in the knowledge database.
The independent news database keeps only source-version references. No network
requests are made by this module.
"""
from __future__ import annotations

from copy import deepcopy
from contextlib import closing
import json

from .knowledge_chat import (
    build_knowledge_context, load_book_chat_message, save_book_chat_message,
    validate_source_snapshot,
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class NewsKnowledgeBridge:
    def __init__(self, knowledge, source_ids=(), *, retrieval_mode=None, automatic=False):
        self.knowledge = knowledge
        self._selected = list(dict.fromkeys(source_ids))
        self.retrieval_mode = retrieval_mode
        self.automatic = automatic
        if not automatic and len(self._selected) > 8:
            raise ValueError("一次最多參考八個方法來源。")

    @property
    def source_ids(self):
        if not self.automatic:
            return self._selected
        from ..department_access import allowed_source_ids
        ids = [s["id"] for s in self.knowledge.list_sources(include_deleted=False)]
        allowed = allowed_source_ids(self.knowledge.path, ids)
        return [i for i in ids if i in allowed]

    def retrieve(self, query, *, as_of=None):
        source_ids = self.source_ids
        if self.automatic and source_ids:
            from .knowledge_retrieval import normalize, query_terms
            from memory_training.memory_agent import timestamp
            # Rank the whole allowed catalog, then bind only relevant books to the
            # event snapshot. Changes to an unrelated book need not revoke an event.
            allowed, terms, scores = set(source_ids), query_terms(query), {}
            cutoff = timestamp(as_of).isoformat() if as_of else None
            with closing(self.knowledge._open()) as db:
                rows = db.execute("""SELECT s.id,s.title,o.text FROM knowledge_sources s
                    JOIN knowledge_sections k ON k.source_id=s.id
                    JOIN knowledge_original_sections o ON o.note_id=k.note_id
                    JOIN notes n ON n.id=k.note_id
                    WHERE s.status='ready' AND n.deleted_at IS NULL AND
                    (? IS NULL OR julianday(s.created_at)<=julianday(?))""", (cutoff,cutoff))
                for sid, title, excerpt in rows:
                    if sid not in allowed:
                        continue
                    body = normalize(title + " " + excerpt)
                    weight = sum(min(7, len(term)) for term in terms if term in body)
                    if weight:
                        scores[sid] = max(weight, scores.get(sid, 0))
            source_ids = sorted(scores, key=lambda sid:(-scores[sid], str(sid)))[:8]
        if not source_ids:
            return None
        context = build_knowledge_context(
            self.knowledge, source_ids, query[:12000], max_chars=18000,
            max_memories=8, include_relations=True, as_of=as_of, retrieval_mode=self.retrieval_mode,
            retrieval_profile="research",
        )
        titles = {book["source_id"]: book["title"] for book in context["books"]}
        from ..research_knowledge import split_knowledge_roles, ROLE_NOTICE, TIME_NOTICE
        roles = {"methods": [], "cases": [], "counterexamples": []}
        for role, items in split_knowledge_roles(context).items():
            for item in items:
                # Preserve the original teaching filter. Other types remain
                # historical context and cannot acquire method authority.
                destination = "cases" if role == "methods" and item["kind"] not in {"source_excerpt", "user_added", "summary"} else role
                roles[destination].append({
                "id": f"K{item['memory_id']}", "memory_id": item["memory_id"], "kind": item["kind"],
                "title": item["title"][:200], "source_ids": item["source_ids"],
                "source_titles": [titles[s][:160] for s in item["source_ids"] if s in titles],
                "source_excerpt": item["text"][:1900],
                "understanding": {k: v[:380] for k, v in item["understanding"].items()
                                  if isinstance(v, str) and k in {
                                      "summary", "conditions", "limitations", "research_use", "source_quote"}},
                "retrieval_match": item.get("retrieval_match", {}),
                "role": destination,
                })
        result = {"snapshot": context["snapshot"], **roles,
                  "retrieval_diagnostics": context.get("retrieval_diagnostics", {}),
                  "coverage": context["coverage"], "role_notice": ROLE_NOTICE}
        if as_of is not None:
            result.update(as_of=context["as_of"], time_scope=TIME_NOTICE)
        while len(_json(result)) > 18000 and any(result[key] for key in roles):
            destination = max(roles, key=lambda key: len(_json(result[key])))
            result[destination].pop()
        delivered = [m["memory_id"] for role in roles for m in result[role]]
        result["retrieval_diagnostics"] = {**result["retrieval_diagnostics"], "memory_ids": delivered}
        result["coverage"] = {**result["coverage"], "retrieved_count": len(delivered),
                              "partial": result["coverage"].get("partial", False) or len(delivered) < len(context["memories"])}
        return result

    def wrap_store(self, store, context=None, *, for_analysis=False):
        return KnowledgeEventStore(store, self.knowledge, context, allowed_source_ids=self.source_ids,
                                   for_analysis=for_analysis, restricted_view=self.automatic)


class KnowledgeEventStore:
    """EventStore adapter; source deletion/editing revokes derived news text too."""
    def __init__(self, store, knowledge, context=None, *, allowed_source_ids=(), for_analysis=False, restricted_view=False):
        self.store, self.knowledge = store, knowledge
        self.context = deepcopy(context)
        self.allowed_source_ids = set(allowed_source_ids)
        self.for_analysis = for_analysis
        self.restricted_view = restricted_view

    def create_event(self, title):
        return self.store.create_event(title)

    def get_event(self, event_id):
        return self.store.get_event(event_id)

    def list_events(self, limit=50):
        return self.store.list_events(limit)

    def _load(self, reference):
        if not isinstance(reference, dict):
            return None
        loaded = load_book_chat_message(self.knowledge, reference.get("run_id"))
        if loaded.get("status") != "ready" or loaded.get("snapshot") != reference.get("snapshot"):
            return None
        if self.for_analysis or self.restricted_view:
            needed = {s["id"] for s in loaded["snapshot"]["sources"]}
            if not needed.issubset(self.allowed_source_ids):
                return None
        try:
            payload = json.loads(loaded["content"])
            if not isinstance(payload, dict) or not {"brief", "metadata", "method_context"} <= payload.keys():
                return None
            return payload
        except (ValueError, TypeError):
            return None

    def _hydrate(self, revision):
        if revision is None:
            return None
        result = deepcopy(revision)
        reference = result.get("metadata", {}).get("knowledge_managed")
        if reference is None:
            return result
        loaded = self._load(reference)
        if loaded is None:
            result["brief"] = {}
            result["original_brief"] = {}
            result["original_metadata"] = {}
            result["metadata"] = {"knowledge_managed": reference, "knowledge_status": "unavailable"}
            return result
        result["brief"] = loaded["brief"]
        result["metadata"] = {**loaded["metadata"], "knowledge_managed": reference, "knowledge_status": "ready"}
        result["knowledge_context"] = loaded["method_context"]
        original = self._load(result.get("original_metadata", {}).get("knowledge_managed"))
        result["original_brief"] = original["brief"] if original else {}
        result["original_metadata"] = original["metadata"] if original else {}
        return result

    def get_revision(self, revision_id):
        row = self.store.connection.execute(
            "SELECT * FROM event_revisions WHERE id=?", (revision_id,)).fetchone()
        return self._hydrate(self.store._revision(row)) if row else None

    def list_revisions(self, event_id, limit=5):
        rows = [self._hydrate(r) for r in self.store.list_revisions(event_id, limit)]
        if self.for_analysis:
            rows = [r for r in rows if r["metadata"].get("knowledge_status") != "unavailable"]
        return rows

    def find_revision(self, event_id, input_hash):
        result = self._hydrate(self.store.find_revision(event_id, input_hash))
        if result and result["metadata"].get("knowledge_status") == "unavailable":
            return None
        return result

    def _archive(self, brief, metadata):
        if not self.context or not validate_source_snapshot(self.knowledge, self.context["snapshot"]):
            raise ValueError("方法來源已更新或移除，請重新檢索後再分析。")
        payload = {"brief": brief, "metadata": metadata, "method_context": self.context}
        reference = save_book_chat_message(self.knowledge, self.context["snapshot"], _json(payload))
        # Neither source titles nor model prose belong in the independent DB.
        placeholder = {"headline": "知識方法研判", "summary": {"text": "研判由知識來源管理", "source_ids": []}}
        receipt = {"knowledge_managed": reference, "run_id": metadata.get("run_id", ""),
                   "review_status": metadata.get("review_status", "pending")}
        return placeholder, receipt

    def create_revision(self, event_id, *, brief, metadata, **kwargs):
        if self.context:
            brief, metadata = self._archive(brief, metadata)
        return self._hydrate(self.store.create_revision(event_id, brief=brief, metadata=metadata, **kwargs))

    def update_revision(self, revision_id, *, brief, metadata):
        existing = self.get_revision(revision_id)
        if existing and existing["metadata"].get("knowledge_managed") and not self.context:
            raise ValueError("更新知識研判需要相同的方法來源。")
        if self.context:
            brief, metadata = self._archive(brief, metadata)
        return self._hydrate(self.store.update_revision(revision_id, brief=brief, metadata=metadata))
