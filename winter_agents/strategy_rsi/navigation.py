"""UI handoff only. A prompt cannot authorize a download, API call or experiment."""
from __future__ import annotations

from uuid import uuid4
from . import scout


def route(text,jobs):
    mode = scout.intent(text)
    if not mode:
        return None
    drafts = []
    for job in jobs.values():
        draft = ((job.get("result") or {}).get("strategy_draft") or {})
        if (job.get("status")=="completed" and draft.get("type")=="strategy_draft"
                and draft.get("visual_source_job_id") and draft.get("draft_job_id")==job.get("id")):
            drafts.append((job.get("created_at",""),draft))
    current = max(drafts,key=lambda d:d[0])[1] if drafts and mode!="C" else None
    return dict(mode=mode,prompt=text,draft=current)


def stage(*,mode="B",prompt="",draft=None,rid=None,main=True):
    import streamlit as st
    if main:
        from early_winter.workbench.navigation import navigate_main
        navigate_main("策略開發部")
        st.session_state["department-strategy-section"]="strategy_rsi"
        st.query_params["research"]="rsi"
    st.session_state["sr_seed"] = dict(mode=mode,prompt=prompt,draft=draft,nonce=uuid4().hex[:10])
    st.session_state["sr_page"] = "records" if rid else "new"
    st.session_state.pop("sr_selected",None)
    if rid:
        st.session_state["sr_selected"] = rid


def draft_button(draft,key):
    import streamlit as st
    from early_winter.workbench.i18n import tr
    if draft.get("type")!="strategy_draft":
        return
    st.button(tr("用這份草稿做自主研究", "Research this draft autonomously"),
              icon=":material/science:",key="sr-seed-"+str(key),on_click=stage,kwargs={"draft":draft})


def restore():
    import streamlit as st
    if st.query_params.get("research")!="rsi":
        st.session_state.pop("sr_opened",None)
        return
    rid = st.query_params.get("study","")
    token = (rid,st.query_params.get("mode","B"))
    if st.session_state.get("sr_opened")==token:
        return
    st.session_state["sr_opened"] = token
    st.session_state["department-strategy-section"]="strategy_rsi"
    if rid and len(rid)==35 and rid.startswith("sr-"):
        st.session_state["sr_selected"] = rid
        st.session_state["sr_page"]="records"
    elif "sr_seed" not in st.session_state and token[1] in ("A","B","C"):
        st.session_state["sr_seed"]=dict(mode=token[1],prompt="",draft=None,nonce=uuid4().hex[:10])
