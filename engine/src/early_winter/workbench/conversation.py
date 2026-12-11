"""Book-aware conversation glue; source-dependent text stays in managed storage."""
from __future__ import annotations

import hashlib
import json
import re

from .i18n import tr
from .chat import ChatError, MAX_CONTEXT_CHARS
from .knowledge_chat import load_book_chat_message, save_book_chat_message


def _dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def context_metadata(message):
    try:
        value = json.loads(message.get("context") or "{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def pack_context(experiment_context, knowledge_context=None):
    if knowledge_context is None:
        return experiment_context or None
    value = {"book_knowledge": knowledge_context}
    if experiment_context:
        value["experiment_context"] = json.loads(experiment_context)
    encoded = _dump(value)
    if len(encoded) > MAX_CONTEXT_CHARS:
        raise ChatError(tr("本次書籍與實驗資料過多，請減少附上的方案後再送出。", "Too much book and experiment material is attached. Remove some cases and submit again."))
    return encoded


def source_ids_from_reference(reference):
    snapshot = reference.get("snapshot") or {}
    return {s["id"] for s in snapshot.get("sources", []) if isinstance(s, dict) and isinstance(s.get("id"), str)}


def save_book_message(workbench, knowledge, chat_id, role, content, snapshot,
                      *, provider="", model="", experiment_id="", memory_ids=(), retrieval_diagnostics=None,
                      evidence_assessment=None, answer_validation=None, generation_mode=None):
    diagnostics = {key: value for key, value in (retrieval_diagnostics or {}).items()
                   if key in {"algorithm", "requested_mode", "effective_mode", "fallback_reason", "model_name", "embedding_model", "retrieval_profile"}
                   and isinstance(value, str)}
    metadata = {"memory_ids": list(memory_ids), "provider": provider, "model": model,
                "retrieval_diagnostics": diagnostics}
    # These receipts share the cited content's revocation lifecycle. They never
    # enter the independent workbench's message text or metadata.
    if isinstance(evidence_assessment, dict):
        metadata["evidence_assessment"] = {key: evidence_assessment[key] for key in (
            "version", "status", "label", "candidate_state", "query_sha256", "context_sha256",
            "requirements_sha256", "fingerprint", "eligible_memory_ids", "supporting_memory_ids", "original_memory_ids",
            "claims", "gaps", "answer_constraints", "limitations") if key in evidence_assessment}
    if isinstance(answer_validation, dict):
        metadata["answer_validation"] = {key: answer_validation[key] for key in (
            "version", "valid", "citation_memory_ids", "issues", "answer_sha256", "context_sha256",
            "entailment_checked", "notice", "generated_claims") if key in answer_validation}
    if generation_mode in {"local_insufficient_evidence", "model_with_evidence_checks"}:
        metadata["generation_mode"] = generation_mode
    reference = save_book_chat_message(knowledge, snapshot, content, role=role, metadata=metadata)
    # No book title, question, extracted text or model prose is copied to the
    # separate conversation database, whose deletion lifecycle differs.
    return workbench.add_message(chat_id, role, "[書籍對話內容由來源管理]", provider, model,
        _dump({"book_chat": reference, "experiment_id": experiment_id}))


def resolve_messages(knowledge, messages, *, source_ids=None):
    """source_ids=None is local display; a list is the explicitly selected API scope."""
    resolved = []
    selected = set(source_ids) if source_ids is not None else None
    for message in messages:
        item = dict(message)
        reference = context_metadata(item).get("book_chat")
        if not isinstance(reference, dict):
            # Local task receipts contain no model evidence and are never sent
            # back to the model as if they were generated research conclusions.
            if selected is not None and context_metadata(item).get("book_learning_job"):
                continue
            resolved.append(item)
            continue
        managed = load_book_chat_message(knowledge, reference.get("run_id"))
        matching = reference.get("snapshot") == managed.get("snapshot")
        authoritative_sources = source_ids_from_reference(managed)
        if selected is not None and (not matching or not authoritative_sources or
                                     not authoritative_sources.issubset(selected)):
            continue
        item["book_message"] = True
        item["managed_status"] = managed.get("status", "stale") if matching else "stale"
        item["book_metadata"] = managed.get("metadata") or {}
        if managed.get("status") == "ready" and matching:
            item["content"] = managed["content"]
        elif selected is not None:
            continue
        else:
            item["content"] = tr("這則書籍對話的來源或理解已更新／移除，舊內容已失效。請依目前記憶重新提問。", "The source or interpretation for this message has changed or was removed. Ask again using the current memories.")
        resolved.append(item)
    return resolved


def validate_book_citations(content, context):
    allowed = {m["memory_id"] for m in context.get("memories", [])}
    for book in context.get("books", []):
        summary = book.get("summary") or {}
        if isinstance(summary, dict):
            for theme in summary.get("themes", []):
                allowed.update(theme.get("memory_ids", []))
    cited = {int(value) for value in re.findall(r"\[(?:記憶|记忆|memory)\s*#(\d+)\]", content, re.I)}
    if not cited.issubset(allowed):
        raise ChatError(tr("AI 引用了本次未提供的記憶，未將這次回答保存；請重新提問。", "The AI cited a memory outside the supplied material. The reply was not saved. Please ask again."))


def connection_fingerprint(provider, model, key):
    """Ephemeral comparison only; callers keep this outside persistent stores."""
    return hashlib.sha256(_dump([provider, model, key]).encode()).hexdigest()
