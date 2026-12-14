"""CEO dashboard links. Only the current page, selection and URL may change."""
import streamlit as st

from early_winter.workbench.navigation import MAIN_VIEWS, navigate_main


_AUTOMATION = {"automation": "status", "cloud": "cloud", "strategy_review": "strategy", "ledger": "ledger"}


def _open(view, **selection):
    navigate_main(MAIN_VIEWS[view])
    st.session_state.update(selection)


def _execution(section=None, account=None):
    # A stale start/delete prompt must not follow the user to another account.
    for key in ("sim_start_request", "sim_agent_action", "sim_delete_revision",
                "vp_target_candidate", "auto-section"):
        st.session_state.pop(key, None)
    _open("department-execution", sim_venue="realtime", sim_unattended_control=section is not None)
    if section:
        st.session_state["auto-section"] = section
    if account:
        st.session_state["vp_target_candidate"] = account


def _identifier(item, key="id"):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing_dashboard_identifier")
    return value


def _result(item):
    kind = item.get("kind")
    if kind == "job":
        cid = _identifier(item, "conversation_id")
        job_id = _identifier(item, "job_id") if item.get("job_id") else _identifier(item)
        if item.get("status") in ("queued", "running", "stalled", "failed"):
            # These tasks may not have any artifact yet. Open their existing thread.
            _open("assistant")
            st.query_params["conversation"] = cid
            st.session_state.pop("winter_followup_result", None)
            st.session_state.pop("winter_followup_archive", None)
        else:
            # A completed task may have several stages. Show all stages for this job.
            st.session_state.pop("winter_result_dept", None)
            st.session_state.pop("winter_results_mode", None)
            _open("results", winter_topic_search="",
                  winter_result_topic=cid, winter_result_job=job_id)
    elif kind == "daily":
        brief = _identifier(item)
        st.session_state.pop("vd_requested_source", None)
        _open("department-news", news_department_section="briefs", vd_news_view="read",
              vibe_daily_requested_id=brief)
    elif kind == "weekly":
        edition = _identifier(item)
        navigate_main("每週市場研報")
        st.query_params["view"] = "weekly"
        st.query_params["edition"] = edition
        st.session_state["weekly_next_edition"] = edition
    elif kind == "macro":
        account = _identifier(item, "account_id")
        _execution(account=account)
        st.session_state["macro_view_" + account] = "research"
    else:
        raise ValueError("unknown_dashboard_result")


def go(target, item=None):
    """Select the existing destination without rerunning, submitting or authorizing."""
    if target in _AUTOMATION:
        _execution(_AUTOMATION[target])
    elif target == "execution":
        _execution()
    elif target == "account":
        account = _identifier(item or {})
        if item.get("kind") in ("macro", "ndxbots", "vibe_factor"):
            _execution(account=account)
            if item["kind"] == "macro":
                st.session_state["macro_view_" + account] = "ledger"
        elif item.get("kind") in ("news", "strategy"):
            _execution("ledger")
        else:
            raise ValueError("unknown_dashboard_account")
    elif target == "news":
        _open("department-news", news_department_section="events")
    elif target == "research":
        _open("department-research", **{"market-section": "results"})
    elif target == "strategy":
        st.session_state.pop("dept-requested-strategy", None)
        _open("department-strategy", **{"department-strategy-section": "strategies",
                                       "strategydept-scope-strategy": "active", "dept-strategy-search": ""})
    elif target == "risk":
        _open("department-risk", risk_department_section="limits")
    elif target == "reviews":
        st.session_state.pop("vp_target_candidate", None)
        _open("department-risk", risk_department_section="reviews", vp_review_group="pending")
    elif target == "auto-run":
        _open("auto-run")
    elif target == "results":
        st.session_state.pop("winter_results_mode", None)
        _open("results", winter_topic_search="")
    elif target == "settings":
        _open("settings", winter_settings_category="model")
    elif target == "result":
        _result(item or {})
    else:
        raise ValueError("unknown_dashboard_target")
