"""Navigate between a conversation and its separately stored research jobs using stable IDs."""
from datetime import date, datetime, time, timedelta, timezone

import streamlit as st

from .i18n import tr

from .conversation import context_metadata
from .task_store import TaskLedger


def report_cutoff(report):
    saturday = date.fromisoformat(report["week_end"]) + timedelta(days=1)
    return datetime.combine(saturday, time.min, timezone.utc).isoformat()


def remember_scope(chat_id, messages, *, weekly_report_id=None, source_ids=(), as_of=None,
                   experiment=None, retrieval_mode=None, include_relations=True):
    # Keep revocable book text in its owner. A handoff carries IDs and time only.
    edition = next((context_metadata(item)["weekly_report_id"] for item in reversed(messages)
                    if context_metadata(item).get("weekly_report_id")), None)
    st.session_state["chat_research_scope"] = dict(chat_id=chat_id, weekly_report_id=edition or weekly_report_id,
                                                  source_ids=list(source_ids), as_of=as_of,
                                                  experiment=experiment, retrieval_mode=retrieval_mode,
                                                  include_relations=include_relations)


def open_task(identifier):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="研究任務",
                            ew_deep_kind="研究任務", research_task_next=identifier)


def return_to_chat(identifier):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="對話", next_chat=identifier)


def render_task_links(knowledge, chat_id, target):
    if chat_id == "new":
        return
    tasks = TaskLedger(knowledge).chat_tasks(chat_id)
    if not tasks:
        return
    with target.popover(tr("本對話的研究任務", "Research tasks in this conversation"), icon=":material/science:"):
        from .task_ui import _STATUS, _label
        for task in tasks:
            label = _label(_STATUS, task["status"], tr("研究任務", "Research task"))
            st.button(f"{task['created_at'][:10]} · {label} · {task['id'][-6:]}",
                      key="chat-related-" + task["id"], on_click=open_task, args=(task["id"],))
