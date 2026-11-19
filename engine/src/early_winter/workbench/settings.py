"""Shared, session-local research connection and preferences."""
import streamlit as st

from .conversation import connection_fingerprint
from .providers import PROVIDERS, provider_environment_key, validate_provider_model


def _clear_key():
    st.session_state["ai_api_key"] = ""
    st.session_state.pop("ai_verified_connection", None)


def _change_provider():
    _clear_key()
    st.session_state["ai_model"] = PROVIDERS[st.session_state["ai_provider"]].models[0]
    st.session_state["ai_custom_model"] = ""


def connection_values():
    provider_id = st.session_state["ai_provider"]
    provider = PROVIDERS[provider_id]
    choice = st.session_state.get("ai_model", provider.models[0])
    model = st.session_state.get("ai_custom_model", "").strip() if choice == "自訂模型 ID" else choice
    key = st.session_state.get("ai_api_key", "").strip() or provider_environment_key(provider_id)
    try:
        validate_provider_model(provider_id, model)
        valid = True
    except ValueError:
        valid = False
    verified = bool(key) and st.session_state.get("ai_verified_connection") == connection_fingerprint(provider_id, model, key)
    return provider_id, model, key, valid, verified


def render_research_settings():
    from ..investment_skills import skill_catalog

    with st.container(border=True):
        st.subheader("AI 連線", anchor=False)
        provider_id = st.selectbox("AI 服務商", list(PROVIDERS), format_func=lambda value: PROVIDERS[value].label,
                                   key="ai_provider", on_change=_change_provider, persist_state="session")
        provider = PROVIDERS[provider_id]
        models = [*provider.models, "自訂模型 ID"]
        if st.session_state.get("ai_model") not in models:
            st.session_state["ai_model"] = provider.models[0]
        choice = st.selectbox("AI 模型", models, key="ai_model", persist_state="session")
        if choice == "自訂模型 ID":
            st.text_input("自訂模型 ID", key="ai_custom_model", persist_state="session", placeholder="完整模型 ID")
        entered = st.text_input("API Key", type="password", key="ai_api_key", persist_state="session",
                                placeholder=f"貼上 {provider.label} Key", help="只保留於本次工作階段。切換服務商會清除輸入。")
        st.button("清除輸入的 Key", on_click=_clear_key, disabled=not entered)
        _, _, key, valid, verified = connection_values()
        if not valid:
            st.info("請輸入所選服務商的有效模型 ID。")
        elif verified:
            st.caption("此 Key 與模型最近請求成功。")
        elif entered:
            st.caption("已套用本次工作階段的 Key。")
        elif key:
            st.caption("使用本機環境設定的 Key。")
        else:
            st.caption("尚未設定 Key。已保存的資料可直接閱讀。")
        if provider_id == "openrouter":
            st.link_button("OpenRouter 模型列表", "https://openrouter.ai/models")
    with st.container(border=True):
        st.subheader("研究方法與知識檢索", anchor=False)
        labels = {"auto": "沿用本機配置", "bm25": "關鍵詞（BM25）", "hybrid": "語意＋關鍵詞"}
        st.selectbox("本次工作階段的預設檢索方式", list(labels), format_func=labels.get,
                     key="ew_retrieval_default", persist_state="session")
        with st.expander("可用研究 Skills"):
            st.caption("投資研究 Agent 按當前問題載入方法。")
            for entry in skill_catalog():
                st.write(entry["label"])


def show_data_connections():
    from ..yahoo_mcp import get_yahoo_mcp_status

    status = get_yahoo_mcp_status()
    with st.expander("Yahoo Finance MCP · 唯讀行情工具"):
        st.write("本機工具已配置" if status["available"] else "本機工具尚待配置")
        st.caption("研究可按需查詢行情、盈利預估與新聞。此處顯示本機安裝狀態。")
        if not status["available"]:
            st.code(status["setup_command"])
