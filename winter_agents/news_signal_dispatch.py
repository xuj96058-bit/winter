"""Bounded local-model tools for the news desk. Every strategy candidate retains its source version."""
from collections import Counter
from datetime import timedelta

from . import vibe_local_model as model
from . import news_model_context
from .news_signal_replay import _stamp


def dispatch(events, context, now, progress):
    backend = news_model_context.current()
    local = backend is model
    stats = dict(model=backend.MODEL_NAME, policy=model.WORKFLOW_POLICY, reviewed=0, failed=0, expired=0,
                 eligible=0, routes={})
    pending = []
    for event in events:
        event.update(candidate_direction=event["direction"], analysis_method="offline_qwen_dispatch_and_evidence_rules" if local else "model_dispatch_and_evidence_rules",
                     model=backend.MODEL_NAME, model_sha256=backend.MODEL_SHA, workflow_policy=model.WORKFLOW_POLICY)
        if now - _stamp(event["published_at"]) >= timedelta(hours=72):
            event.update(workflow_status="expired", workflow_action="monitor", model_status="skipped",
                         workflow_reason="outside_72h", direction="hold", reason="stale_when_observed")
            stats["expired"] += 1
        else:
            pending.append(event)
    pending.sort(key=lambda event: (event["candidate_direction"] == "hold", event["available_at"], event["evidence_id"]))
    stats["eligible"] = len(pending)
    routes = Counter()
    failure = None
    for start in range(0, len(pending), model.MAX_ITEMS):
        progress(dict(stats))
        batch = pending[start:start + model.MAX_ITEMS]
        evidence = [dict(id=e["evidence_id"], title=e["title"], publisher=e["publisher"], excerpt=e["excerpt"]) for e in batch]
        outcome = backend.route(evidence) if failure is None else {}
        labels = {i["evidence_id"]: i["route"] for i in outcome.get("labels", [])}
        if outcome.get("status") != "completed" or set(labels) != {e["id"] for e in evidence}:
            failure = failure or outcome.get("reason") or "invalid_model_response"
        for event in batch:
            if failure:
                event.update(workflow_status="pending_retry", workflow_action="request_evidence", model_status="failed",
                             workflow_reason=failure, direction="hold", reason="local_model_unavailable")
                stats["failed"] += 1
                continue
            tool = labels[event["evidence_id"]]
            action = "monitor" if tool.startswith("monitor_") else tool
            if not local:
                event["provider_receipt"] = outcome["provider_receipt"]
            event.update(topic=model.ROUTES[tool], topic_origin="qwen_tool_selection" if local else "provider_tool_selection", model_status="completed",
                         workflow_status="completed", workflow_action=action, workflow_reason=tool)
            routes[action] += 1
            stats["reviewed"] += 1
            if action == "request_evidence":
                # Local cross-references are leads, not automatic confirmation of the same fact.
                symbol = event.get("symbol")
                related = [r["evidence_id"] for r in context if symbol and r.get("symbol") == symbol
                           and r["url"] != event["url"] and _stamp(r["available_at"]) <= now]
                event["related_evidence_ids"] = list(dict.fromkeys(reversed(related)))[:3]
            expected = {"verify_increase": "buy", "verify_decrease": "sell"}.get(action)
            if event["candidate_direction"] != "hold" and expected != event["candidate_direction"]:
                event.update(direction="hold", reason="model_requested_observation_or_conflicting_direction")
        stats["routes"] = dict(routes)
    progress(stats)
    return stats
