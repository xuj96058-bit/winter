"""News modules embedded in the Early winter workspace.

The copied application has its own import namespace and data directory.
Credentials are passed directly to news operations.
"""
from __future__ import annotations

from early_winter.workbench.i18n import tr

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
        st.session_state["ew_news_connection_error"] = tr('請填入有效的接收 Bot token 與頻道數字 ID。', 'Enter a valid receiving bot token and numeric channel ID.')
        return
    st.session_state["ew_news_receiver_config"] = config
    st.session_state["ew_news_receiving"] = True
    st.session_state.pop("ew_news_connection_error", None)


def _connection_inputs(page):
    token = ""
    with st.expander(tr('新聞連線設定', 'News connections'), icon=":material/settings:"):
        if page in {"新聞來源", "研究閱讀", "研究報告"}:
            from early_winter_news.investat_connection_ui import render_investat_connection
            token = render_investat_connection("ew_news_investat_token")
        if page == "新聞來源":
            st.text_input(tr('SEC 應用名稱與聯絡電郵', 'SEC application name and contact email'), key="ew_news_sec_contact",
                          persist_state="session", placeholder=tr('你的應用名稱 contact 你的電郵', 'Your application name and contact email'),
                          help=tr('僅在按下 SEC 抓取或名單更新時送往 SEC，不保存到 Git。', 'Sent to the SEC when you fetch filings or update the watchlist.'))
        if page == "實時新聞":
            st.text_input(tr('Telegram 接收 Bot token', 'Telegram receiving bot token'), type="password",
                          key="ew_news_telegram_token", persist_state="session",
                          on_change=_stop_receiving)
            st.text_input(tr('Telegram 來源頻道 ID', 'Telegram source channel ID'), key="ew_news_telegram_chat",
                          persist_state="session", placeholder="-100…", on_change=_stop_receiving)
            st.caption(tr('開啟接收後，本頁每 30 秒取得新訊息；離開本頁即暫停輪詢。關閉網頁後如需持續運行，請使用新聞服務。', 'While this page is open, new messages are fetched every 30 seconds. Use the news service to keep collecting after you close the page.'))
            with st.container(horizontal=True):
                st.button(tr('開始接收新聞', 'Start receiving news'), key="ew_news_start_receiver", type="primary",
                          on_click=_start_receiving)
                st.button(tr('停止接收', 'Stop receiving'), key="ew_news_stop_receiver", on_click=_stop_receiving,
                          disabled=not st.session_state.get("ew_news_receiving", False))
        st.button(tr('清除本次工作階段的新聞連線資料', 'Clear news connection details for this session'), key="ew_news_clear_connections",
                  on_click=_clear_connections)
    error = st.session_state.pop("ew_news_connection_error", None)
    if error:
        st.warning(error)
    return token


@st.fragment(run_every="30s")
def _live_news():
    from early_winter_news.telegram_source import DEFAULT_DB_PATH, TelegramStore, sync_once
    from early_winter_news.telegram_ui import render_telegram_feed
    config = st.session_state.get("ew_news_receiver_config")
    if st.session_state.get("ew_news_receiving", False) and config:
        try:
            result = sync_once(config, db_path=DEFAULT_DB_PATH)
            if result.get("status") == "error":
                st.caption(tr('新聞接收暫時中斷，已保存的內容仍可閱讀。', 'News reception is temporarily interrupted. Saved items are still available.'))
            else:
                st.caption(tr('正在接收 · 每 30 秒更新 · 香港時間', 'Receiving news · Updates every 30 seconds · Hong Kong time'))
        except Exception:
            st.caption(tr('新聞接收暫時中斷，請確認連線設定。', 'News reception is temporarily interrupted. Check your connection settings.'))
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
            st.info(tr('先在「新聞連線設定」連接 Telegram，或到「新聞來源」收集公開新聞。', 'Connect Telegram under News connections, or collect public news under News sources.'))
            return
        config = SimpleNamespace(chat_id=chat_id)
    render_telegram_feed(DEFAULT_DB_PATH, config=config, auto_start=False)


def _service_controls():
    """Expose retained workers without starting a service while rendering."""
    with st.expander(tr('持續收集與 Telegram 推送', 'Continuous collection and Telegram delivery'), icon=":material/sync:"):
        st.caption(tr('新聞服務支援來源排程、Investat 每五分鐘增量收集及 Telegram 推送。以同一 Windows 使用者執行的服務可使用已儲存的 Investat token。', "The news service supports scheduled sources, five-minute incremental Investat updates and Telegram delivery. Services running under the same Windows account can use the saved Investat token."))
        st.code("python scripts/run_news.py news_service --worker", language="shell")
        st.caption(tr('查看狀態或停止服務：', 'Check status or stop the service:'))
        st.code("python scripts/run_news.py news_service --status\npython scripts/run_news.py news_service --stop", language="shell")
        st.caption(tr('新聞與推送內容保存在本機資料庫；接收與發送頻道必須不同。', 'News and sent messages are saved locally. Use separate receiving and sending channels.'))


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
        from early_winter_news.workbench_ui import render_latest_articles
        render_latest_articles(**arguments)
        with st.expander(tr("Telegram 即時快訊", "Telegram live feed")):
            _live_news()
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
        render_report_gallery(render_origin=render_chat_draft_origin, render_tools=_report_tools)
        _report_knowledge_bridge()


def _report_tools(report):
    identity = (report["id"], report["version"])
    selection = st.session_state.get("report_detail_tool")
    with st.container(horizontal=True):
        for action, label in (("audit", tr("核對這版數字", "Audit this revision")),
                              ("chart", tr("插入圖表", "Insert chart"))):
            st.button(label, key=f"report_detail_{action}", on_click=st.session_state.update,
                      kwargs={"report_detail_tool": (*identity, action)})
    if not selection or selection[:2] != identity:
        return False
    st.button(tr("返回這份研報", "Return to this report"), key="report_detail_back",
              on_click=st.session_state.pop, args=("report_detail_tool", None))
    if selection[2] == "audit":
        from winter_agents.vibe_research_hub_ui import show_audit
        show_audit(saved_report=report)
    else:
        from early_winter_news.chartbook_ui import render_chartbook_tab
        render_chartbook_tab(target_report=report)
    return True


def _news_method_bridge():
    from memory_training.knowledge_store import KnowledgeStore
    from .news_knowledge import NewsKnowledgeBridge
    path = Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB",
                str(NEWS_ROOT.parents[1] / "memory_training" / "private" / "knowledge.db")))
    if not path.exists():
        st.caption(tr('尚無可供這項事件研究引用的知識資料。', 'There is no saved knowledge available for this event study yet.'))
        return None
    knowledge = KnowledgeStore(path)
    mode = st.session_state.get("ew_retrieval_default", "auto")
    return NewsKnowledgeBridge(knowledge, automatic=True, retrieval_mode=None if mode == "auto" else mode)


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
    with st.expander(tr('將研究報告加入知識庫', 'Add a research report to the knowledge base'), icon=":material/library_add:",
                     on_change="rerun") as panel:
        if not panel.open:
            return
        st.caption(tr('保存已選報告的目前版本與引用來源，之後可在知識庫學習、對話及研究。這一步不呼叫 AI。修改或刪除原報告不會改寫這份快照；需要移除時，可在知識庫另行刪除。', 'Save this version and its sources for study, chat and research. This takes no AI calls. The snapshot survives edits to the original and can be removed separately in the knowledge base.'))
        selected = st.session_state.get("report_gallery_selected")
        with ResearchStore() as reports:
            if selected:
                report = reports.get_report(selected)
                if not report:
                    return
                st.caption(f"{report['title']} · v{report['version']}")
            else:
                query = st.text_input(tr('搜尋要匯入的報告', 'Find a report to import'), key="ew_news_bridge_query")
                result = reports.search_reports(query, limit=50)
                by_id = {row["id"]: row for row in result["items"]}
                if not by_id:
                    st.info(tr('尚無符合的研報。', 'No matching reports.'))
                    return
                choice = st.selectbox(tr('選擇報告快照', 'Select a report snapshot'), list(by_id),
                                      format_func=lambda value: f"{by_id[value]['title']} · v{by_id[value]['version']}",
                                      key="ew_news_bridge_report")
                report = by_id[choice]
        report_id = report["id"]
        if st.button(tr('加入知識庫', 'Add to knowledge base'), key="ew_news_bridge_import", type="primary"):
            knowledge_db = Path(os.environ.get(
                "EARLY_WINTER_KNOWLEDGE_DB",
                str(NEWS_ROOT.parents[1] / "memory_training/private/knowledge.db"),
            ))
            try:
                source = export_report_to_knowledge(report_id, report["version"], knowledge_db)
                st.session_state["ew_news_bridge_source"] = (report_id, report["version"], source["id"])
                st.success(tr('這個版本已在知識庫。', 'This version is already in the knowledge base.') if source["duplicate"] else tr('已將報告快照與來源加入知識庫。', 'Added the report snapshot and its sources to the knowledge base.'))
            except (ResearchConflictError, ValueError, OSError):
                st.error(tr('未完成匯入。報告可能已變更，請重新檢視；亦請確認知識庫可寫入。', 'Import failed. Review the latest report version and check that the knowledge base is writable.'))
        linked = st.session_state.get("ew_news_bridge_source")
        if isinstance(linked, tuple) and linked[:2] == (report_id, report["version"]):
            st.button(tr('前往知識庫', 'Open knowledge base'), key="ew_news_bridge_open", on_click=_open_imported_source,
                      args=(linked[2],), icon=":material/arrow_forward:")
