"""Session-only xAI news credentials shared across research and chat pages.

These helpers only read local configuration/render controls. They never test a
key remotely or write it to a ledger, cache, environment file, or disk.
"""
from __future__ import annotations

from early_winter.workbench.i18n import tr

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
    st.text_input(tr('新聞搜尋用 xAI API Key（選填）', 'xAI API key for news search (optional)'), type="password", max_chars=4096,
        key=widget_key, on_change=_remember_credential, args=(widget_key,),
        placeholder=tr('留空沿用目前 xAI 連線或已配置的 XAI_API_KEY', 'Leave blank to use the current xAI connection or XAI_API_KEY'),
        help=tr('「發現機會」、對話與研究任務共用此工作階段的搜尋設定。切換頁面仍會保留。搜尋使用 xAI Key。', 'Discover opportunities, chat and research tasks share this session-only setting across pages. Search uses an xAI key.'))
    effective = effective_news_search_key(provider_id, api_key, environment_key=environment_key)
    st.caption(tr('新聞搜尋：已配置；實際查詢時才使用。', 'News search is configured. The connection is used when you search.') if effective else
        tr('未配置 xAI 搜尋；仍可使用 Yahoo 財經與已保存新聞。', 'xAI search is unconfigured. Yahoo Finance and saved news are available.'))
    return effective
