"""Owner controls for the assistant, research schedules and department access."""
import streamlit as st

from . import chat_ui
from .chat_ui import tr


def _budget():
    from .research_budget import daily_budget_summary, set_task_limit, task_limit
    daily = daily_budget_summary()
    summary_line = tr(
        f"今日預算（香港時間 {daily['hk_date']}，上限 US${daily['daily_limit_usd']:.2f}）："
        f"已結算 US${daily['settled_usd']:.2f} · 已預留 US${daily['reserved_usd']:.2f} · 可用餘額 US${daily['available_usd']:.2f}",
        f"Daily budget (HK {daily['hk_date']}, limit US${daily['daily_limit_usd']:.2f}): "
        f"Settled US${daily['settled_usd']:.2f} · Reserved US${daily['reserved_usd']:.2f} · Available US${daily['available_usd']:.2f}",
    )
    if daily["conservative_estimated_usd"] > 0:
        summary_line += tr(
            f"（含保守估算 US${daily['conservative_estimated_usd']:.2f}）",
            f" (includes conservative estimate US${daily['conservative_estimated_usd']:.2f})",
        )
    st.caption(summary_line)
    with st.form("winter_research_budget"):
        limit = st.number_input(tr("每項研究的部門共用上限（美元）", "Shared spending limit per task (USD)"),
                                min_value=0.0, max_value=15.0, step=0.05, value=float(task_limit()))
        save = st.form_submit_button(tr("儲存研究預算", "Save research budget"))
    if save:
        set_task_limit(limit)
        st.success(tr("新任務將使用這個共用上限。", "New tasks will use this shared limit."))


def _access(path):
    from early_winter.department_access import get_access, set_access
    from memory_training.knowledge_store import KnowledgeStore
    st.caption(tr("各部門依題目自行讀取可用資料。你可以在此限制個別文件。成果會列出引用來源。",
                  "Departments retrieve relevant material automatically. You can restrict individual documents here. Results identify their sources."))
    if not path.exists():
        st.info(tr("目前沒有已保存的知識來源。", "There are no saved knowledge sources yet."))
        return
    sources = {s["id"]:s for s in KnowledgeStore(path).list_sources(include_deleted=False)}
    if not sources:
        st.info(tr("目前沒有已保存的知識來源。", "There are no saved knowledge sources yet."))
        return
    src = st.selectbox(tr("文件", "Document"), list(sources),
                       format_func=lambda k:f"{sources[k]['title']} · {k}", key="winter_access_source")
    rules = {"departments":tr("各部門依需要讀取", "Available to departments as needed"),
             "private":tr("僅自己可見", "Owner only"), "conversation":tr("限指定研究對話", "Only one research conversation")}
    current = get_access(path, src)
    scope = st.radio(tr("讀取範圍", "Access"), list(rules), format_func=rules.get,
                     index=list(rules).index(current["scope"]), key="winter_access_scope_" + str(src))
    cid = ""
    if scope == "conversation":
        choices = chat_ui._conversation_labels(chat_ui._api("/api/v1/conversations"))
        if not choices:
            st.info(tr("建立研究對話後即可指定。", "Create a research conversation before choosing it here."))
            return
        current_id = current.get("conversation_id")
        cid = st.selectbox(tr("可使用此文件的研究", "Research allowed to use this document"),
                           list(choices), index=list(choices).index(current_id) if current_id in choices else 0,
                           format_func=choices.get, key="winter_access_conversation_" + str(src))
    if st.button(tr("儲存文件範圍", "Save document access"), key="winter_save_access"):
        set_access(path, src, scope, conversation_id=cid)
        st.success(tr("文件讀取範圍已更新。", "Document access updated."))


def _save_macro_consent():
    st.session_state["macro_paid_allowed"] = st.session_state["winter_enable_macro_paid"]


def show_settings(root, knowledge_path, provider_id, model, api_key, ready):
    choices = {
        "model":tr("模型與預算", "Models and budget"), "sources":tr("資料來源", "Data sources"),
        "market_hub":tr("金融數據中心", "Market data"),
        "access":tr("部門資料權限", "Department access"), "schedule":tr("排程與監測", "Schedules and monitoring"),
        "accounts":tr("模擬帳戶連線", "Paper account connections"),
    }
    page = st.selectbox(tr("設定類別", "Settings category"), list(choices),
                        format_func=choices.get, key="winter_settings_category")
    if page == "model":
        from early_winter.workbench.settings import render_research_settings
        from .macro_agent_ui import show_settings_connection
        _budget()
        st.checkbox(tr("允許此分頁為已啟動的宏觀研究排程使用付費模型",
                       "Allow paid model calls for active macro schedules in this tab"),
                    value=st.session_state.get("macro_paid_allowed", False),
                    key="winter_enable_macro_paid", on_change=_save_macro_consent)
        render_research_settings(connection_status=show_settings_connection)
    elif page == "market_hub":
        from .market_hub.ui import render
        render(tr)
    elif page == "access":
        _access(knowledge_path)
    elif page == "sources":
        from early_winter.workbench.settings import show_data_connections
        from early_winter.workbench.news import render_news
        show_data_connections()
        render_news("新聞來源", provider_id, model, api_key, ready)
    elif page == "schedule":
        from early_winter.workbench.weekly_ui import render_weekly_schedule
        from . import vibe_daily
        from .vibe_daily_ui import _settings
        from .vibe_decay_watch_ui import show_watch
        modes = {"daily":tr("每日簡報與 RSS", "Daily briefs and RSS"), "weekly":tr("每週報告", "Weekly reports"),
                 "factors":tr("因子監測", "Factor monitoring")}
        mode = st.segmented_control(tr("排程", "Schedule"), list(modes), required=True, default="daily",
                                    format_func=modes.get, key="winter_schedule_category")
        if mode == "daily":
            _settings(vibe_daily, vibe_daily.status())
        elif mode == "weekly":
            render_weekly_schedule()
        else:
            show_watch()
    else:
        from early_winter.workbench.broker import render_broker
        st.caption(tr("開立模擬盤與送出每一筆委託，分別由本人確認。", "Opening a paper account and submitting each order require separate confirmations."))
        render_broker("行情與執行", root, settings_only=True)
