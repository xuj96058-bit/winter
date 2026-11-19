"""Session-only xAI news credentials shared across research and chat pages.

These helpers only read local configuration/render controls. They never test a
key remotely or write it to a ledger, cache, environment file, or disk.
"""
from __future__ import annotations

import streamlit as st


SESSION_KEY = "ew_news_search_credential"
LEGACY_WIDGET_KEY = "research_task_search_key"


def _session_credential():
    # Migrate the existing research-task field once, then keep a non-widget
    # value: Streamlit removes widget state when switching to another page.
    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = str(st.session_state.get(LEGACY_WIDGET_KEY, "")).strip()
    return str(st.session_state[SESSION_KEY]).strip()


def effective_news_search_key(provider_id, api_key, *, environment_key=None):
    if explicit := _session_credential():
        return explicit
    if provider_id == "xai" and isinstance(api_key, str) and api_key.strip():
        return api_key.strip()
    if environment_key is None:
        from .providers import provider_environment_key
        environment_key = provider_environment_key
    return str(environment_key("xai") or "").strip()


def _remember_credential(widget_key):
    st.session_state[SESSION_KEY] = str(st.session_state.get(widget_key, "")).strip()


def render_news_search_credential(provider_id, api_key, *, widget_key, environment_key=None):
    """Render inside the caller's expander and return the effective xAI key."""
    stored = _session_credential()
    if st.session_state.get(widget_key) != stored:
        st.session_state[widget_key] = stored
    st.text_input("新聞搜尋用 xAI API Key（選填）", type="password", max_chars=4096,
        key=widget_key, on_change=_remember_credential, args=(widget_key,),
        placeholder="留空沿用目前 xAI 連線或已配置的 XAI_API_KEY",
        help="僅保存在目前工作階段，板塊機會、對話與研究任務共用。切換頁面仍保留；不寫入檔案。使用 xAI Key，其他模型的 Key 不會用於搜尋。")
    effective = effective_news_search_key(provider_id, api_key, environment_key=environment_key)
    st.caption("新聞搜尋：已配置；實際查詢時才使用。" if effective else
        "未配置 xAI 搜尋；仍可使用 Yahoo 財經與已保存新聞。")
    return effective
