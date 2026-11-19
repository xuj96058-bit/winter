"""Content-free, bounded receipts stored with the cited knowledge's lifecycle."""
from __future__ import annotations

import re
import hashlib
import json


def _text(value, limit=500):
    if not isinstance(value, str) or "sk-" in value or len(value) > limit:
        return None
    return value


def _list(value):
    return value if isinstance(value, (list, tuple)) else []


def safe_receipts(metadata, snapshot):
    result = {}
    ids = {row["id"] for row in snapshot.get("memories", []) if isinstance(row, dict) and type(row.get("id")) is int}
    sources = {row["id"] for row in snapshot.get("sources", []) if isinstance(row, dict) and isinstance(row.get("id"), str)}
    diagnostics = metadata.get("retrieval_diagnostics")
    if isinstance(diagnostics, dict):
        result["retrieval_diagnostics"] = {key: value for key, value in diagnostics.items()
            if key in {"algorithm", "requested_mode", "effective_mode", "fallback_reason", "model_name", "embedding_model", "retrieval_profile"}
            and _text(value, 160) is not None}
    assessment = metadata.get("evidence_assessment")
    if isinstance(assessment, dict) and assessment.get("status") in {"supported", "partial", "insufficient", "uncertain"}:
        saved = {"status": assessment["status"], "receipt_kind": "assessment_summary_v1"}
        for name in ("version", "candidate_state"):
            value = assessment.get(name)
            if type(value) is int or (_text(value, 100) is not None and re.fullmatch(r"[A-Za-z0-9_.-]+", value)):
                saved[name] = value
        for name in ("query_sha256", "context_sha256", "requirements_sha256"):
            value = assessment.get(name)
            if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value):
                saved[name] = value
        value = assessment.get("fingerprint")
        if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value):
            saved["assessment_fingerprint"] = value
        for name in ("eligible_memory_ids", "supporting_memory_ids", "original_memory_ids"):
            saved[name] = [value for value in _list(assessment.get(name))[:50] if type(value) is int and value in ids]
        saved["claims"] = []
        for claim in _list(assessment.get("claims"))[:30]:
            if not isinstance(claim, dict) or claim.get("state") not in {"matched", "missing"}:
                continue
            if claim.get("requirement") not in {"entities", "periods", "topics"}:
                continue
            saved["claims"].append({"requirement": claim["requirement"], "state": claim["state"],
                "requirement_sha256": hashlib.sha256(str(claim.get("value", "")).encode()).hexdigest(),
                "memory_ids": [value for value in _list(claim.get("memory_ids"))[:50] if type(value) is int and value in ids],
                "source_ids": [value for value in _list(claim.get("source_ids"))[:8] if isinstance(value, str) and value in sources]})
        saved["gaps"] = [{"code": row["code"], "message": row["message"]}
            for row in _list(assessment.get("gaps"))[:8] if isinstance(row, dict)
            and _text(row.get("code"), 100) is not None and _text(row.get("message"), 500) is not None]
        saved["entailment_checked"] = False
        saved["receipt_sha256"] = hashlib.sha256(json.dumps(saved, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        result["evidence_assessment"] = saved
    validation = metadata.get("answer_validation")
    if isinstance(validation, dict):
        saved = {"entailment_checked": False}
        for name in ("valid", "generated_claims"):
            if type(validation.get(name)) is bool:
                saved[name] = validation[name]
        for name in ("answer_sha256", "context_sha256"):
            value = validation.get(name)
            if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value):
                saved[name] = value
        saved["citation_memory_ids"] = [value for value in _list(validation.get("citation_memory_ids"))[:50]
                                         if type(value) is int and value in ids]
        saved["issues"] = []
        for issue in _list(validation.get("issues"))[:20]:
            if not isinstance(issue, dict) or _text(issue.get("code"), 100) is None:
                continue
            row = {"code": issue["code"]}
            if type(issue.get("memory_id")) is int:
                row["memory_id"] = issue["memory_id"]
            if _text(issue.get("reason"), 100) is not None:
                row["reason"] = issue["reason"]
            saved["issues"].append(row)
        result["answer_validation"] = saved
    mode = metadata.get("generation_mode")
    if mode in {"local_insufficient_evidence", "model_with_evidence_checks"}:
        result["generation_mode"] = mode
    return result
