"""Index assistant results by the departments that produced or were referenced by them."""
import json


STAGE_DEPARTMENT = {"news": "news", "a1": "research", "a3": "strategy", "strategy_draft": "strategy",
                    "risk": "risk", "execution": "execution", "chat": "assistant", "clarification": "assistant"}
_CHAT_RESULTS = {
    "research_followup": "research", "qlib_comparison": "strategy", "qlib_comparison_pair": "strategy",
    "vibe_factor": "strategy", "blend_idea_draft": "strategy", "blend_pool_input": "strategy",
    "vibe_paper_navigation": "execution", "vibe_news_brief": "news",
}


def _chat_departments(row, origins):
    routing = json.loads(row["routing"] or "{}")
    intent = routing.get("intent")
    categories = set()
    if view := routing.get("comparison_view"):
        return {"draft": {"strategy"}, "report": {"research"}, "sources": {"news", "research"}}.get(view, set())
    if intent in ("sources", "result"):
        categories.update(origins.get((row["conversation_id"], routing.get("reference_job_id")), ()))
    if kind := _CHAT_RESULTS.get(row["chat_type"]):
        categories.add(kind)
    if routing.get("gs_quant"):
        categories.update(("strategy", "risk"))
    if intent == "backtest_metrics" or (intent == "scenario_lookup" and
            any(routing.get(k) for k in ("comparison_id", "comparison_ids", "vibe_factor", "blend_idea"))):
        categories.add("strategy")
    if intent == "archive_lookup" and row["archive_id"]:
        from .research_archives import archive_department
        categories.add(archive_department(row["archive_id"]))
    return categories


def list_department_results(db, department):
    if department not in {"news", "research", "strategy", "risk", "execution"}:
        raise ValueError("未知的部門。 / Unknown department.")
    # Only the selected result is subsequently loaded with Coordinator.get_job(),
    # which rechecks the visibility of the original evidence and attachments.
    rows = db.execute("""SELECT j.id, j.question, j.status, j.conversation_id, j.created_at, j.finished_at,
               c.title topic, j.routing, json_extract(j.result, '$.chat.type') chat_type,
               CASE
                 WHEN json_extract(j.result,'$.strategy_draft.type') = 'strategy_draft'
                   AND json_extract(j.result,'$.strategy_draft.draft_job_id') = j.id THEN j.id
                 WHEN json_extract(j.result,'$.strategy_draft.type') = 'blend_idea_draft'
                   THEN json_extract(j.result,'$.strategy_draft.draft_id')
                 WHEN json_extract(j.result,'$.chat.type') = 'blend_idea_draft'
                   THEN json_extract(j.result,'$.chat.draft_id')
               END AS draft_id,
               json_extract(j.result,'$.strategy_draft.status') AS draft_status,
               json_extract(j.result,'$.strategy_draft.revision') AS draft_revision,
               (json_extract(j.result,'$.strategy_draft.status') = 'ready' AND
                 ((json_type(j.result,'$.strategy_draft.spec.symbol') = 'text'
                   AND json_type(j.result,'$.strategy_draft.spec.entry') = 'object'
                   AND json_type(j.result,'$.strategy_draft.spec.exit') = 'object')
                  OR json_extract(j.result,'$.strategy_draft.spec.kind') = 'qlib_sector_rotation_v1')
               ) AS draft_configurable,
               json_extract(j.options, '$.continue_archive_id') archive_id,
               (SELECT group_concat(key) FROM json_each(j.result)
                WHERE type IN ('object','text')) stages
        FROM jobs j JOIN conversations c ON c.id = j.conversation_id
        WHERE j.result <> '{}' ORDER BY j.rowid""")
    origins, matches = {}, []
    for row in rows:
        stages = (row["stages"] or "").split(",")
        direct = {STAGE_DEPARTMENT[s] for s in stages if s in STAGE_DEPARTMENT} - {"assistant"}
        selected = [s for s in stages if STAGE_DEPARTMENT.get(s) == department]
        chat = _chat_departments(row, origins) if "chat" in stages else set()
        if department in chat:
            selected.append("chat")
        # Lookups can explicitly pin another answer in the same conversation.
        # Only earlier, already-classified rows are eligible for inheritance.
        origins[(row["conversation_id"], row["id"])] = direct | chat
        if selected:
            item = {key: row[key] for key in ("id", "conversation_id", "topic", "question", "status", "created_at", "finished_at")}
            if department == "strategy":
                item["library_draft_id"] = row["draft_id"]
                if row["draft_id"] == row["id"]:
                    item.update(draft_status=row["draft_status"], draft_revision=row["draft_revision"],
                                draft_configurable=bool(row["draft_configurable"]))
            matches.append(dict(item, stages=selected))
    return list(reversed(matches))
