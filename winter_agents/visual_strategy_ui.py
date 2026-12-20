"""Composer actions for saved visual strategy reviews, including already open desktops."""
from importlib import reload
import sqlite3
import sys
from uuid import uuid4

import streamlit as st
from early_winter.workbench.i18n import output_language, tr

from . import visual_strategy, visual_upgrade
from .visual_strategy_intent import is_strategy_request


def refresh():
    # The old Streamlit process may still have the previous reader in memory.
    with visual_upgrade._lock:
        if visual_upgrade._active:
            return
        for name, marker in (("lab_cloud", "WORKFLOW_PREFIX"), ("visual_cloud", "_STRATEGY_DRAFT"),
                             ("visual_research", "STRATEGY_PROMPTS"), ("visual_chat", "STRATEGY_EDITS"),
                             ("visual_upgrade", "STRATEGY_EDITS"), ("visual_ui", "STRATEGY_EDITS"),
                             ("chat_ui", "STRATEGY_EDITS")):
            module = sys.modules.get("winter_agents." + name)
            if module is not None and not hasattr(module, marker):
                reload(module)


def send(api, submit, store, cid, draft, key=None):
    try:
        if not visual_upgrade.legacy_gateway(api, strategy=True):
            st.session_state["winter_pending"] = draft
            submit(cid, draft, key)
            return
        from . import visual_revision_bridge
        with st.spinner(tr("正在整理策略草稿", "Preparing strategy draft")):
            visual_revision_bridge.run(store, cid, draft, key=key)
        for name in ("winter_pending", "winter_followup_result", "winter_followup_archive"):
            st.session_state.pop(name, None)
        st.rerun()
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(str(exc) if isinstance(exc, ValueError) else tr(
            "無法保存本版策略，請核對對話與任務紀錄。", "Check the conversation and task log before saving this draft."))


def actions(api, submit, cid, jobs, store):
    """Preview the missed correction without rewriting old messages or incurring a charge."""
    question = tr(*visual_strategy._SAVE)
    scope = visual_strategy.selection(jobs, question)
    if not scope:
        return
    origin = jobs.get(scope["visual_source_job_id"])
    if not origin:
        return
    if scope.get("previous_draft_id"):
        st.caption(tr("正在接續圖文策略。可直接改標的、進出場或風控。付費改稿只傳原雲端摘要及這份策略的修改指示。",
                      "Continue this strategy by changing the symbol, rules or risk limits. Paid revisions use the saved cloud summary and this draft’s instructions."))
        return
    if not is_strategy_request(origin["question"]):
        return
    reading = origin["result"]["chat"]
    options = dict(output_language=output_language(), allow_paid=False, autonomous_research=True)
    recovered = jobs.get(scope.get("recovered_edit_id"))
    if recovered or reading.get("mode") != "cloud":
        from .visual_draft import build
        revision = 1 + max((int((j.get("routing") or {}).get("revision") or 0)
                            for j in jobs.values() if j.get("route") == "strategy_draft"), default=0)
        temp = dict(id=None, question=question, options=options, routing=dict(scope, revision=revision))
        turns = [origin["question"], recovered["question"] if recovered else question]
        preview = build(temp, reading, turns)
        with st.container(border=True):
            st.caption(tr("依上次的市場要求補回草稿預覽 · 未改動原紀錄" if recovered else "本機草稿預覽 · 請核對辨識文字",
                          "Draft preview with your market correction · original records unchanged" if recovered else "Local draft preview · verify the source text"))
            st.markdown(preview["markdown"])
    st.caption(tr("可以直接回覆要用的市場、標的和條件。預設沿用已有分析。勾選本題付費後，改稿只傳原雲端摘要及這份策略的修改指示。",
                  "Reply with a market, symbol or rule change. Paid revisions use only the saved cloud summary and your strategy instructions."))
    if st.button(tr("存為可修改的策略草稿", "Save as an editable strategy draft"),
                 key="winter_visual_draft_" + origin["id"], icon=":material/note_add:"):
        send(api, submit, store, cid, dict(question=question, route="auto", request_id=uuid4().hex, options=options))
