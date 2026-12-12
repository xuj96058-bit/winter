"""Shared, session-local research connection and preferences."""
import streamlit as st

from .i18n import tr

from .conversation import connection_fingerprint
from .providers import PROVIDERS, provider_environment_key, validate_provider_model


_SKILL_NAMES = {
    "market-news-analyst": "Market news analysis",
    "scenario-analyzer": "Scenario comparison",
    "idea-generation": "Thematic investment ideas",
    "industry-map": "Industry value chains and profit shifts",
    "estimate-analysis": "Earnings estimate revisions",
    "compare": "Candidate comparison and recommendations",
    "etf-analysis": "Investment vehicle selection",
    "catalyst-calendar": "Catalysts and conditions",
    "thesis-tracker": "Investment thesis tracking",
    "trade-postmortem": "Review of investment and wait decisions",
    "earnings-call-analysis": "Earnings call analysis",
    "company-valuation": "Company valuation checks",
    "stock-correlation": "Shared risks and correlations",
    "stock-liquidity": "Liquidity and cost checks",
}


def _clear_key():
    st.session_state["ai_api_key"] = ""
    st.session_state.pop("ai_verified_connection", None)


def _change_provider():
    _clear_key()
    st.session_state["ai_model"] = PROVIDERS[st.session_state["ai_provider"]].models[0]
    st.session_state["ai_custom_model"] = ""


def connection_values():
    provider_id = st.session_state.get("ai_provider")
    provider = PROVIDERS.get(provider_id) if isinstance(provider_id, str) else None
    if provider is None:
        # A fragment can run before the settings widget has initialized.
        return "", "", "", False, False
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


def render_research_settings(*, connection_status=None):
    from ..investment_skills import skill_catalog

    with st.container(border=True):
        st.subheader(tr("AI 連線", "AI connection"), anchor=False)
        provider_id = st.selectbox(tr("AI 服務商", "AI provider"), list(PROVIDERS), format_func=lambda value: PROVIDERS[value].label,
                                   key="ai_provider", on_change=_change_provider, persist_state="session")
        provider = PROVIDERS[provider_id]
        models = [*provider.models, "自訂模型 ID"]
        if st.session_state.get("ai_model") not in models:
            st.session_state["ai_model"] = provider.models[0]
        custom_model = tr("自訂模型 ID", "Custom model ID")
        choice = st.selectbox(tr("AI 模型", "AI model"), models, key="ai_model", persist_state="session",
            format_func=lambda value: custom_model if value == "自訂模型 ID" else value)
        if choice == "自訂模型 ID":
            st.text_input(tr("自訂模型 ID", "Custom model ID"), key="ai_custom_model", persist_state="session", placeholder=tr("完整模型 ID", "Full model ID"))
        entered = st.text_input("API Key", type="password", key="ai_api_key", persist_state="session",
                                placeholder=tr(f"貼上 {provider.label} Key", f"Paste your {provider.label} key"), help=tr("只保留於本次工作階段。切換服務商會清除輸入。", "Kept for this session only. Changing provider clears the entered key."))
        st.button(tr("清除輸入的 Key", "Clear entered key"), on_click=_clear_key, disabled=not entered)
        _, model_id, key, valid, verified = connection_values()
        if not valid:
            st.info(tr("請輸入所選服務商的有效模型 ID。", "Enter a valid model ID for the selected provider."))
        elif verified:
            st.caption(tr("此 Key 與模型最近請求成功。", "The most recent request with this key and model succeeded."))
        elif entered:
            st.caption(tr("已套用本次工作階段的 Key。", "Using the key entered for this session."))
        elif key:
            st.caption(tr("使用本機環境設定的 Key。", "Using the key configured in the local environment."))
        else:
            st.caption(tr("尚未設定 Key。已保存的資料可直接閱讀。", "No key configured. You can still read saved material."))
        if connection_status is not None:
            connection_status()
        if provider_id == "openrouter":
            st.link_button(tr("OpenRouter 模型列表", "OpenRouter models"), "https://openrouter.ai/models")
    with st.container(border=True):
        st.subheader(tr("研究方法與知識檢索", "Research methods and knowledge retrieval"), anchor=False)
        labels = {"auto": tr("沿用本機配置", "Use local configuration"), "bm25": tr("關鍵詞（BM25）", "Keyword search (BM25)"), "hybrid": tr("語意＋關鍵詞", "Semantic and keyword search")}
        st.selectbox(tr("本次工作階段的預設檢索方式", "Default retrieval method for this session"), list(labels), format_func=labels.get,
                     key="ew_retrieval_default", persist_state="session")
        with st.expander(tr("可用研究 Skills", "Available research skills")):
            st.caption(tr("投資研究 Agent 按當前問題載入方法。", "The investment research agent selects methods for the current question."))
            for entry in skill_catalog():
                st.write(tr(entry["label"], _SKILL_NAMES.get(entry["id"], entry["label"])))
        from .analyst_acceptance import render_costco_acceptance
        render_costco_acceptance(provider_id, model_id, key, valid)


def show_data_connections():
    from ..yahoo_mcp import get_yahoo_mcp_status

    status = get_yahoo_mcp_status()
    with st.expander(tr("Yahoo Finance MCP · 唯讀行情工具", "Yahoo Finance MCP · Read-only market data")):
        st.write(tr("本機工具已配置", "Local tools configured") if status["available"] else tr("本機工具尚待配置", "Local tools awaiting setup"))
        st.caption(tr("研究可按需查詢行情、盈利預估與新聞。此處顯示本機安裝狀態。", "Research can retrieve quotes, earnings estimates and news as needed. This panel shows the local installation status."))
        if not status["available"]:
            st.code(status["setup_command"])
