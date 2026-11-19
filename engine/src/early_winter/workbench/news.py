"""News modules embedded in the Early winter workspace.

The copied application has its own import namespace and data directory. Session
credentials are passed as arguments; this adapter never changes os.environ or
writes credentials to a file, cache key, database, subprocess argument or URL.
"""
from __future__ import annotations

from pathlib import Path
import os
import sys
from types import SimpleNamespace

import streamlit as st

NEWS_ROOT = Path(__file__).resolve().parents[3] / "modules" / "news"
if str(NEWS_ROOT) not in sys.path:
    sys.path.insert(0, str(NEWS_ROOT))

NEWS_PAGES = [
    "實時新聞", "新聞查詢", "每週市場研報", "板塊機會", "跨新聞研究", "新聞來源", "研究閱讀", "圖表庫", "研究報告", "報告展示",
]


def consume_news_navigation():
    """Call before the shell's navigation widget to apply news cross-links."""
    # Tabs have no persist_state parameter. Interrupt widget cleanup when a
    # different workspace renders, retaining the report editor/generator view.
    if "research_report_view" in st.session_state:
        st.session_state["research_report_view"] = st.session_state["research_report_view"]
    pending = st.session_state.pop("pending_report_display", None)
    if pending:
        from early_winter_news.report_gallery_ui import show_report
        show_report(pending)
    target = st.session_state.pop("main_navigation", None)
    return target if target in [*NEWS_PAGES, "知識庫"] else None


def _clear_connections():
    for key in ("ew_news_investat_token", "ew_news_telegram_token",
                "ew_news_telegram_chat", "ew_news_sec_contact",
                "ew_news_sender_token", "ew_news_sender_chat"):
        st.session_state[key] = ""
    st.session_state["ew_news_receiving"] = False
    st.session_state.pop("ew_news_receiver_config", None)
    st.session_state.pop("investat_filter_labels", None)


def _stop_receiving():
    st.session_state["ew_news_receiving"] = False
    st.session_state.pop("ew_news_receiver_config", None)


def _start_receiving():
    from early_winter_news.telegram_source import TelegramConfig
    try:
        config = TelegramConfig(
            str(st.session_state.get("ew_news_telegram_token", "")).strip(),
            int(st.session_state.get("ew_news_telegram_chat", "")),
        )
    except (TypeError, ValueError):
        st.session_state["ew_news_connection_error"] = "請填入有效的接收 Bot token 與頻道數字 ID。"
        return
    st.session_state["ew_news_receiver_config"] = config
    st.session_state["ew_news_receiving"] = True
    st.session_state.pop("ew_news_connection_error", None)


def _connection_inputs(page):
    with st.expander("新聞連線設定", icon=":material/settings:"):
        st.caption("需要連線時再填寫。以下資料只保留於目前工作階段，不會寫入程式或設定檔。")
        if page in {"新聞來源", "研究閱讀", "研究報告"}:
            st.text_input("Investat MCP token", type="password",
                          key="ew_news_investat_token", persist_state="session",
                          on_change=lambda: st.session_state.pop("investat_filter_labels", None))
        if page == "新聞來源":
            st.text_input("SEC 應用名稱與聯絡電郵", key="ew_news_sec_contact",
                          persist_state="session", placeholder="你的應用名稱 contact 你的電郵",
                          help="僅在按下 SEC 抓取或名單更新時送往 SEC，不保存到 Git。")
        if page == "實時新聞":
            st.text_input("Telegram 接收 Bot token", type="password",
                          key="ew_news_telegram_token", persist_state="session",
                          on_change=_stop_receiving)
            st.text_input("Telegram 來源頻道 ID", key="ew_news_telegram_chat",
                          persist_state="session", placeholder="-100…", on_change=_stop_receiving)
            st.caption("開啟接收後，本頁每 30 秒取得新訊息；離開本頁即暫停輪詢。關閉網頁後如需持續運行，請使用新聞服務。")
            with st.container(horizontal=True):
                st.button("開始接收新聞", key="ew_news_start_receiver", type="primary",
                          on_click=_start_receiving)
                st.button("停止接收", key="ew_news_stop_receiver", on_click=_stop_receiving,
                          disabled=not st.session_state.get("ew_news_receiving", False))
        st.button("清除新聞連線資料", key="ew_news_clear_connections",
                  on_click=_clear_connections)
    error = st.session_state.pop("ew_news_connection_error", None)
    if error:
        st.warning(error)
    return str(st.session_state.get("ew_news_investat_token", "")).strip()


@st.fragment(run_every="30s")
def _live_news():
    from early_winter_news.telegram_source import DEFAULT_DB_PATH, TelegramStore, sync_once
    from early_winter_news.telegram_ui import render_telegram_feed
    config = st.session_state.get("ew_news_receiver_config")
    if st.session_state.get("ew_news_receiving", False) and config:
        try:
            result = sync_once(config, db_path=DEFAULT_DB_PATH)
            if result.get("status") == "error":
                st.caption("新聞接收暫時中斷，已保存的內容仍可閱讀。")
            else:
                st.caption("正在接收 · 每 30 秒更新 · 香港時間")
        except Exception:
            st.caption("新聞接收暫時中斷，請確認連線設定。")
    if config is None:
        # Reading saved channel content never needs a token or a network request.
        chat = str(st.session_state.get("ew_news_telegram_chat", "")).strip()
        try:
            chat_id = int(chat)
        except ValueError:
            chat_id = None
        if chat_id is None and DEFAULT_DB_PATH.exists():
            with TelegramStore(DEFAULT_DB_PATH) as store:
                row = store.connection.execute("SELECT chat_id FROM telegram_state WHERE id=1").fetchone()
                chat_id = row[0] if row else None
        if chat_id is None:
            st.info("先在「新聞連線設定」連接 Telegram，或到「新聞來源」收集公開新聞。")
            return
        config = SimpleNamespace(chat_id=chat_id)
    render_telegram_feed(DEFAULT_DB_PATH, config=config, auto_start=False)


def _service_controls():
    """Expose retained workers without starting a service while rendering."""
    with st.expander("持續收集與 Telegram 推送", icon=":material/sync:"):
        st.caption("原有新聞服務、Investat 每五分鐘增量收集、來源排程及 Telegram 推送完整保留。常駐服務使用伺服器私有環境設定；不會讀取瀏覽器工作階段的密鑰。")
        st.code("python scripts/run_news.py news_service --worker", language="shell")
        st.caption("查看狀態或停止服務：")
        st.code("python scripts/run_news.py news_service --status\npython scripts/run_news.py news_service --stop", language="shell")
        st.caption("新聞與推送內容保存在本機資料庫；接收與發送頻道必須不同。")


def render_news(page, provider_id, model, api_key, ready):
    """Render exactly one news workflow using the shell's AI connection."""
    if page not in NEWS_PAGES:
        raise ValueError("Unknown news workspace")
    if page == "每週市場研報":
        from .weekly_ui import render_weekly
        render_weekly(provider_id, model, api_key, ready)
        return
    if page == "板塊機會":
        from .sector_ui import render_sector_opportunities
        render_sector_opportunities(provider_id, model, api_key, ready)
        return
    if page == "跨新聞研究":
        from .cross_research import render_cross_research
        render_cross_research()
        return
    token = _connection_inputs(page)
    arguments = dict(provider=provider_id, model=model, api_key=api_key,
                     analysis_available=bool(ready))
    if page == "實時新聞":
        _live_news()
        _service_controls()
    elif page == "新聞查詢":
        from early_winter_news.event_ui import render_news_analysis_tab
        render_news_analysis_tab(**arguments, knowledge_bridge=_news_method_bridge())
    elif page == "新聞來源":
        from early_winter_news.integrated_pages import render_sources
        render_sources(provider_id=provider_id, selected_model=model,
                       effective_api_key=api_key, analysis_available=bool(ready),
                       effective_investat_token=token,
                       sec_contact=str(st.session_state.get("ew_news_sec_contact", "")).strip())
        _service_controls()
    elif page == "研究閱讀":
        from early_winter_news.workbench_ui import render_reader_tab
        render_reader_tab(**arguments)
    elif page == "圖表庫":
        from early_winter_news.chartbook_ui import render_chartbook_tab
        render_chartbook_tab()
    elif page == "研究報告":
        from early_winter_news.integrated_pages import render_reports
        render_reports(provider_id=provider_id, selected_model=model,
                       effective_api_key=api_key, analysis_available=bool(ready),
                       effective_investat_token=token)
    elif page == "報告展示":
        from early_winter_news.report_gallery_ui import render_report_gallery
        from .chat_market_drafts import render_chat_draft_origin
        render_report_gallery(render_origin=render_chat_draft_origin)
        _report_knowledge_bridge()


def _news_method_bridge():
    from memory_training.knowledge_store import KnowledgeStore
    from .news_knowledge import NewsKnowledgeBridge
    path = Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB",
                str(NEWS_ROOT.parents[1] / "memory_training" / "private" / "knowledge.db")))
    if not path.exists():
        st.caption("知識庫尚無資料；匯入書籍或分析師材料後，可在此選取分析方法。")
        return None
    knowledge = KnowledgeStore(path)
    sources = {s["id"]: s for s in knowledge.list_sources(include_deleted=False)}
    selected = []
    with st.expander("參考分析師方法", expanded=True):
        enabled = st.checkbox("分析時參考知識庫", value=True, key="ew_news_use_methods", persist_state="session")
        options = list(sources)
        key = "ew_news_method_sources"
        if key in st.session_state:
            st.session_state[key] = [s for s in st.session_state[key] if s in sources][:8]
        chosen = st.multiselect("方法來源", options, default=options[:8],
            format_func=lambda s: sources[s]["title"], key=key, max_selections=8,
            disabled=not enabled, persist_state="session")
        if enabled:
            selected = [s for s in chosen if s in sources][:8]
        st.caption("按「分析」時，會把所選來源中相關的原文、適用條件與限制交給目前模型。方法只用於分析框架；本次事實仍須引用新聞證據。")
        if enabled and not selected:
            st.info("請選擇方法來源；未選取時只分析新聞。")
    from .rag_controls import retrieval_choice
    retrieval_mode = retrieval_choice("ew_news_retrieval_mode")
    return NewsKnowledgeBridge(knowledge, selected, retrieval_mode=retrieval_mode)


def export_report_to_knowledge(report_id, expected_version, knowledge_db):
    """Import an exact saved report revision as a deduplicated knowledge source."""
    import json
    from early_winter_news.research_export import export_markdown
    from early_winter_news.research_store import ResearchConflictError, ResearchStore
    from memory_training.knowledge_store import KnowledgeStore

    with ResearchStore() as reports:
        report = reports.get_report(report_id)
    if report is None:
        raise ValueError("報告已刪除，請重新選擇。")
    if isinstance(expected_version, bool) or report["version"] != expected_version:
        raise ResearchConflictError("報告已更新，請重新檢視後匯入。")
    text = (
        "# 研究報告快照\n\n"
        "來源：Early winter 新聞研究報告庫。此內容可能包含 AI 判斷或人工研究，"
        "不是原始新聞，也不代表已經獨立核實。引用時須回到下方原始來源。\n\n"
        f"報告識別：{report['id']}\n\n"
        f"保存版本：v{report['version']}\n\n"
        f"資料截至：{report.get('as_of') or '未設定'}\n\n"
        f"保存時間：{report.get('updated_at') or report.get('created_at') or '未提供'}\n\n"
        + export_markdown(report).decode("utf-8")
        + "\n\n## 保存時的引用來源快照\n\n"
        + json.dumps(report.get("sources", []), ensure_ascii=False, indent=2)
    )
    knowledge = KnowledgeStore(knowledge_db)
    return knowledge.import_source(
        f"news-report-{report['id']}-v{report['version']}.md",
        text.encode("utf-8"), title=str(report["title"])[:200], kind="experience",
    )


def _open_imported_source(source_id):
    st.session_state["ew_source_id"] = source_id
    st.session_state["main_navigation"] = "知識庫"


def _report_knowledge_bridge():
    import os
    from early_winter_news.research_store import ResearchConflictError, ResearchStore
    with st.expander("將研究報告加入知識庫", icon=":material/library_add:",
                     on_change="rerun") as panel:
        if not panel.open:
            return
        st.caption("保存已選報告的目前版本與引用來源，之後可在知識庫學習、對話及研究。這一步不呼叫 AI。修改或刪除原報告不會改寫這份快照；需要移除時，可在知識庫另行刪除。")
        query = st.text_input("搜尋要匯入的報告", key="ew_news_bridge_query")
        with ResearchStore() as reports:
            result = reports.search_reports(query, limit=50)
        records = result["items"]
        if not records:
            st.info("尚無可匯入的報告。請先生成、匯入或保存一份報告。")
            return
        by_id = {row["id"]: row for row in records}
        selected = st.session_state.get("report_gallery_selected")
        choices = list(by_id)
        default = choices.index(selected) if selected in by_id else 0
        report_id = st.selectbox("選擇報告快照", choices, index=default,
                                format_func=lambda value: f"{by_id[value]['title']} · v{by_id[value]['version']}",
                                key="ew_news_bridge_report")
        if result["total"] > len(records):
            st.caption("目前顯示最近 50 份符合結果；可用搜尋找到更早報告。")
        report = by_id[report_id]
        if st.button("加入知識庫", key="ew_news_bridge_import", type="primary"):
            knowledge_db = Path(os.environ.get(
                "EARLY_WINTER_KNOWLEDGE_DB",
                str(NEWS_ROOT.parents[1] / "memory_training/private/knowledge.db"),
            ))
            try:
                source = export_report_to_knowledge(report_id, report["version"], knowledge_db)
                st.session_state["ew_news_bridge_source"] = source["id"]
                st.success("這個版本已在知識庫。" if source["duplicate"] else "已將報告快照與來源加入知識庫。")
            except (ResearchConflictError, ValueError, OSError):
                st.error("未完成匯入。報告可能已變更，請重新檢視；亦請確認知識庫可寫入。")
        if source_id := st.session_state.get("ew_news_bridge_source"):
            st.button("前往知識庫", key="ew_news_bridge_open", on_click=_open_imported_source,
                      args=(source_id,), icon=":material/arrow_forward:")
