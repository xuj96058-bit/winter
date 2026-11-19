"""Early Winter local research workbench. Run with Start-Early-Winter.cmd."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, time, timedelta, timezone

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "modules" / "news"))

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from early_winter.workbench import data
from early_winter.workbench.charts import comparison_figure, exposure_figure, monthly_figure, window_curve
from early_winter.workbench.chat import ChatError, complete_chat
from early_winter.workbench.providers import PROVIDERS
from early_winter.workbench.store import ANNOTATION_STATUSES, WorkbenchStore
from memory_training.experiment_catalog import ExperimentCatalog
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.news import NEWS_PAGES, render_news, consume_news_navigation
from early_winter.workbench.broker import BROKER_PAGES, render_broker
from early_winter.workbench.presentation import (
    apply_style, sidebar_brand, page_header, research_hub,
)

from early_winter.workbench.navigation import (
    LOCATIONS, render_section_navigation, render_settings_link, render_sidebar_navigation,
)
from early_winter.workbench.settings import connection_values, render_research_settings, show_data_connections

load_dotenv(ROOT / ".env", override=False)
st.set_page_config(page_title="Winter · 研究工作台", page_icon=":material/ac_unit:",
                   layout="wide", initial_sidebar_state="expanded")
apply_style()
DB_PATH = Path(os.environ.get("EARLY_WINTER_WORKBENCH_DB", str(ROOT / ".local/workbench.sqlite3")))
KNOWLEDGE_DB_PATH = Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB", str(ROOT / "memory_training/private/knowledge.db")))
RESEARCH_PAGES = ["總覽與圖表", "實驗整理", "Agent 對話", "知識庫", "記憶追溯", "識海星圖", "回撤反查"]
PAGES = [*RESEARCH_PAGES, *NEWS_PAGES, *BROKER_PAGES]
PAGE_NOTES = {
    "總覽與圖表": ("研究總覽", "讓資訊沉澱，讓研究生長。", "從市場消息到書籍知識，再到可追溯的策略驗證。"),
    "實驗整理": ("策略研究", "把每一次嘗試，留成下一步的依據。", "整理實驗、比較策略、保存研究筆記。"),
    "Agent 對話": ("研究對話", "AI 對話", "追問週報、書籍與實驗，也可以從對話啟動深度研究。"),
    "知識庫": ("知識生長", "讀過的內容，成為可用的知識。", "匯入書籍與經驗，學習、修訂，並連接策略研究。"),
    "記憶追溯": ("研究脈絡", "每一個理解，都找得到來處。", "查看原文、知識卡與實驗證據之間的關係。"),
    "識海星圖": ("知識宇宙", "讓不同的知識，在這裡相遇。", "探索記憶之間的語義連結、證據與反例，從一顆星回到它的來源。"),
    "回撤反查": ("回到現場", "沿著曲線，理解當時的決定。", "從回撤區間查看持倉、成交、策略與研究依據。"),
    "實時新聞": ("市場脈動", "讀懂今天，從一則消息開始。", "按時間閱讀已收集的新聞，保留來源與上下文。"),
    "新聞查詢": ("事件研判", "把消息放回脈絡。", "分析影響、補充證據，追蹤同一事件的判斷變化。"),
    "每週市場研報": ("跨市場研究", "每週市場研報", "比較本週資產表現，閱讀主題研判，並追蹤可驗證的投資線索。"),
    "板塊機會": ("主動研究", "從變化中提出問題。", "分析師方法引導機會發現，串接補證、定價、反證與追蹤覆盤。"),
    "跨新聞研究": ("研究與驗證", "把不同消息連成可驗證的判斷。", "AI 基礎設施與消費零售：證據、財務情境、事前版本與到期覆盤。"),
    "新聞來源": ("資訊源頭", "讓研究有穩定的來源。", "收集公開新聞、機構研究與公司申報，查看來源健康與更新排程。"),
    "研究閱讀": ("深度閱讀", "讓不同的觀點，彼此對照。", "搜尋完整新聞庫、保存關注清單、比較機構觀點。"),
    "圖表庫": ("數據與證據", "給每一張圖，留下完整出處。", "保存來源圖表與數據，把證據帶入研究報告。"),
    "研究報告": ("形成觀點", "從材料出發，寫下有根據的判斷。", "選材、補證、撰寫與審稿，保留每一次修訂。"),
    "報告展示": ("研究收藏", "讓完成的研究，值得再次閱讀。", "閱讀、搜尋、編輯與匯出已保存的報告。"),
    "行情與執行": ("模擬盤與行情", "行情與執行", "查看模擬帳戶、持倉與成交，或切換到行情、回測與訂單預覽。"),
}
METRIC_COLUMNS = {"label": "方案", "total_return": "累計收益 %", "sharpe": "Sharpe",
                  "max_drawdown": "最大回撤 %", "max_underwater_sessions": "最長低於前高（日）",
                  "sessions": "交易日", "eligible": "達採用門檻"}


@st.cache_data(ttl=60, max_entries=8, show_spinner=False)
def catalog(root):
    return data.list_experiments(root)


@st.cache_data(ttl=60, max_entries=32, show_spinner=False)
def experiment_data(root, identifier):
    return data.load_experiment(root, identifier)


@st.cache_data(ttl=60, max_entries=60, show_spinner=False)
def curve_data(root, identifier, case):
    return data.load_curve(root, identifier, case)


@st.cache_data(ttl=60, max_entries=40, show_spinner=False)
def table_data(root, identifier, case, table):
    return data.load_table(root, identifier, case, table)


@st.cache_resource(ttl=60, max_entries=8, show_spinner=False)
def trace_catalog(root):
    # Only immutable historical artifacts are cached; knowledge is read fresh.
    return ExperimentCatalog(Path(root))


def navigate_knowledge(page, **state):
    if page not in PAGES:
        return
    for key in ("ew_source_id", "ew_memory_id", "ew_trace_id", "ew_memory_book_id", "library_view", "ew_strategy_id", "chat_book_id", "ew_star_selected", "ew_star_local"):
        if key in state:
            st.session_state[key] = state[key]
    st.session_state["workspace"] = page


def fmt(value, percentage=False, decimals=2):
    if value is None or isinstance(value, bool):
        return "—"
    try:
        if not math.isfinite(float(value)):
            return "—"
        return f"{float(value):.{decimals}%}" if percentage else f"{float(value):,.{decimals}f}"
    except (ValueError, TypeError):
        return "—"


def go_to(page, experiment_id=None):
    st.session_state["workspace"] = page
    if experiment_id:
        st.session_state["experiment"] = experiment_id
        if page == "實驗整理":
            st.session_state["library_editing"] = experiment_id
            st.session_state["library_view"] = "實驗筆記"


def new_chat():
    st.session_state["chat_selection"] = "new"
    st.session_state.pop("weekly_chat_report", None)
    st.session_state.pop("ew_doc_submission", None)


def comparison_table(cases):
    table = pd.DataFrame(cases)
    if table.empty:
        return table
    for name in ("total_return", "max_drawdown"):
        if name in table:
            table[name] = pd.to_numeric(table[name], errors="coerce") * 100
    keep = [name for name in METRIC_COLUMNS if name in table and not table[name].isna().all()]
    return table[keep].rename(columns=METRIC_COLUMNS)


def show_table(table, key, height="auto"):
    st.dataframe(table, hide_index=True, width="stretch", height=height, key=key,
        column_config={
            "累計收益 %": st.column_config.NumberColumn(format="%.2f"),
            "最大回撤 %": st.column_config.NumberColumn(format="%.2f"),
            "Sharpe": st.column_config.NumberColumn(format="%.4f"),
        }, alt="所選實驗各方案的原始績效比較")


def plot(fig, key, alt):
    st.plotly_chart(fig, key=key, width="stretch", theme=None, alt=alt,
                    config={"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]})


def annotation_form(store, experiment_id, prefix="annotation"):
    saved = store.get_annotation(experiment_id)
    with st.form(f"{prefix}-{experiment_id}"):
        a, b = st.columns([1, 2], vertical_alignment="bottom")
        favorite = a.checkbox("加入收藏", value=saved["favorite"])
        status = b.selectbox("研究狀態", ANNOTATION_STATUSES,
                             index=ANNOTATION_STATUSES.index(saved["status"]))
        tags = st.text_input("標籤", value=", ".join(saved["tags"]),
                             placeholder="例如：風控, 因子, 下次驗證", max_chars=800)
        note = st.text_area("研究筆記", value=saved["note"], height=180, max_chars=40000,
                            placeholder="記下觀察、疑問與下一步要驗證的假設。")
        if st.form_submit_button("儲存整理", icon=":material/save:", type="primary"):
            try:
                store.save_annotation(experiment_id, favorite, tags, status, note)
                st.success("收藏、標籤與筆記已儲存在本機。")
            except ValueError as error:
                st.error(str(error))


def show_overview(experiment, store, **workspace_state):
    cases = experiment["cases"]
    case_map = {c["id"]: c for c in cases}
    if not cases:
        research_hub(go_to, **workspace_state)
        st.info("這份紀錄是工程或記憶事件驗收，沒有可比較的策略績效。")
        st.json(experiment.get("acceptance", {}), expanded=True)
        annotation_form(store, experiment["id"], "overview")
        return
    preferred = "primary" if "primary" in case_map else "initial-h006" if "initial-h006" in case_map else cases[0]["id"]
    with st.container(border=True, key="ew-summary", gap="small"):
        label_col, focus_col = st.columns([1.4, 1], vertical_alignment="center")
        with label_col:
            st.subheader("研究概況", anchor=False, icon=":material/query_stats:")
            st.caption(f"{experiment['label']}  /  {experiment.get('start') or '未提供起日'} → {experiment.get('end') or '未提供迄日'}")
        with focus_col:
            selected_case = st.selectbox("焦點方案", list(case_map), index=list(case_map).index(preferred),
                                          format_func=lambda x: case_map[x]["label"], key=f"focus-{experiment['id']}")
        focus = case_map[selected_case]
        with st.container(horizontal=True, key="ew-metrics", horizontal_alignment="distribute"):
            st.metric("累計收益", fmt(focus.get("total_return"), True))
            st.metric("Sharpe", fmt(focus.get("sharpe"), decimals=4))
            st.metric("最大回撤", fmt(focus.get("max_drawdown"), True))
            st.metric("最長低於前高", fmt(focus.get("max_underwater_sessions"), decimals=0) + " 日")
        st.caption("已保存的完整驗證區間 · 下方日期篩選僅調整圖表，逐筆明細保留完整區間。")
    research_hub(go_to, **workspace_state)
    for warning in experiment.get("warnings", []):
        st.warning(warning)
    trace_id = f"{experiment['id']}/{selected_case}"
    if trace_id in {entry['id'] for entry in trace_catalog(str(ROOT)).list_experiments()}:
        st.button("反查這個方案的回撤", icon=":material/travel_explore:",
                  on_click=navigate_knowledge, args=("回撤反查",), kwargs={"ew_trace_id": trace_id})
    available = [c["id"] for c in cases if c.get("curve_available")]
    if available:
        with st.container(border=True, key="ew-chart"):
            st.subheader("淨值走勢", anchor=False)
            defaults = [x for x in [selected_case, "fixed_half", "baseline"] if x in available]
            if not defaults:
                defaults = available[:2]
            chosen = st.multiselect("比較方案", available, default=list(dict.fromkeys(defaults)),
                                      format_func=lambda x: case_map[x]["label"], max_selections=6,
                                      key=f"curves-{experiment['id']}-{selected_case}")
            raw = {c: curve_data(str(ROOT), experiment["id"], c) for c in chosen}
            if raw:
                minimum = min(frame.date.min() for frame in raw.values()).date()
                maximum = max(frame.date.max() for frame in raw.values()).date()
                a, b = st.columns([1, 2], vertical_alignment="bottom")
                mode = a.segmented_control("圖表區間", ["驗證區間", "全部歷史", "自訂"], default="驗證區間",
                                           key=f"range-mode-{experiment['id']}")
                start = pd.Timestamp(experiment.get("start") or minimum).date() if mode == "驗證區間" else minimum
                end = pd.Timestamp(experiment.get("end") or maximum).date() if mode == "驗證區間" else maximum
                if mode == "自訂":
                    interval = b.date_input("起迄日期", value=(minimum, maximum), min_value=minimum, max_value=maximum,
                                             key=f"date-range-{experiment['id']}")
                    if len(interval) != 2:
                        st.info("請選擇完整的起日與迄日。")
                        return
                    start, end = interval
                else:
                    b.caption(f"{start} — {end} · 拖曳圖表可放大，雙擊恢復")
                curves = {case_map[c]["label"]: window_curve(frame, start, end) for c, frame in raw.items()}
                nonempty = {k: v for k, v in curves.items() if not v.empty}
                if nonempty:
                    plot(comparison_figure(nonempty), "nav-chart", "所選策略在篩選日期內的淨值指數比較")
                    st.caption("以所選區間前一交易日淨值為 100；沒有前日紀錄時以首日為 100。圖表不重新選參或模擬交易。")
                    ranges = {(str(f.date.min()), str(f.date.max()), len(f)) for f in nonempty.values()}
                    if len(ranges) > 1:
                        st.warning("部分方案的日期覆蓋不同；請先確認共同區間再比較。")
                    with st.expander("查看區間收益與下載曲線"):
                        window_rows = [{"方案": label, "區間收益 %": (f.normalized.iloc[-1] / 100 - 1) * 100,
                                        "區間最大回撤 %": f.drawdown.min(), "交易日": len(f)} for label, f in nonempty.items()]
                        st.dataframe(pd.DataFrame(window_rows), hide_index=True, alt="圖表區間重新計算的收益與回撤")
                        combined = pd.concat([f.assign(case=label) for label, f in nonempty.items()], ignore_index=True)
                        st.download_button("下載所選曲線 CSV", combined.to_csv(index=False).encode("utf-8-sig"),
                                           "early-winter-curves.csv", "text/csv", icon=":material/download:")
                else:
                    st.info("此日期區間沒有曲線資料。")
            else:
                st.info("選擇至少一個方案以顯示圖表。")
        if raw and nonempty:
            with st.container(border=True, key="ew-drawdown"):
                st.subheader("回撤比較", anchor=False)
                plot(comparison_figure(nonempty, "drawdown", 250), "dd-chart", "所選策略自區間起點計算的回撤百分比")
            detail_id = selected_case if selected_case in raw else next(iter(raw))
            detail = window_curve(raw[detail_id], start, end)
            with st.container(border=True, key="ew-monthly"):
                st.subheader("月度收益", anchor=False)
                st.caption(case_map[detail_id]["label"] + " · 首尾月份可能是不完整月份")
                if not detail.empty:
                    plot(monthly_figure(detail), "monthly-chart", "所選方案每個月的複利收益熱圖")
            with st.expander("曝險變化", expanded=False, on_change="rerun", key="exposure-panel") as panel:
                if panel.open and not detail.empty:
                    st.caption("倍率乘在原策略的目標曝險上，與帳戶實際持倉比例不同。")
                    plot(exposure_figure(detail), "exposure-chart", "實際總曝險與原策略倍率隨時間變化")
    else:
        st.info("這份歷史匯出只保存績效摘要，沒有逐日曲線；下方仍可比較方案及查看研究過程。")
    with st.container(border=True, key="ew-comparison"):
        st.subheader("方案比較", anchor=False)
        table = comparison_table(cases)
        show_table(table, "case-comparison")
        st.download_button("下載績效表 CSV", table.to_csv(index=False).encode("utf-8-sig"),
                           "early-winter-comparison.csv", "text/csv", icon=":material/download:")
    if experiment.get("rounds"):
        st.subheader("研究過程", anchor=False)
        for record in experiment["rounds"]:
            title = f"第 {record.get('round', '—')} 輪 · {record.get('candidate_id', '')}"
            with st.expander(title):
                st.json(record, expanded=False)
    with st.expander("逐筆資料", on_change="rerun", key="detail-panel") as panel:
        if panel.open:
            table_name = st.segmented_control("資料類型", ["fills", "decisions", "holdings", "completion"],
                default="fills", format_func=lambda x: {"fills": "成交", "decisions": "決策", "holdings": "持倉", "completion": "執行狀態"}[x])
            frame = table_data(str(ROOT), experiment["id"], selected_case, table_name or "fills")
            if frame.empty:
                st.info("此方案沒有保存這類明細。")
            else:
                st.caption(f"{focus['label']} · 完整保存區間 · {len(frame):,} 筆，預覽前 1,000 筆")
                st.dataframe(frame.head(1000), hide_index=True, alt="焦點方案的歷史明細資料")
                st.download_button("下載完整明細 CSV", frame.to_csv(index=False).encode("utf-8-sig"),
                                   f"{selected_case}-{table_name}.csv", "text/csv")
    with st.expander("資料來源與解讀限制"):
        st.code(experiment["source"], language=None)
        for limitation in experiment.get("limitations", []):
            st.markdown(f"- {limitation}")
    st.button("整理這份實驗", icon=":material/edit_note:", on_click=go_to,
              args=("實驗整理", experiment["id"]))


def show_library(entries, store, selected):
    st.caption("把結果、觀察與下一步放在一起。收藏與筆記自動與原始實驗分開保存。")
    annotations = store.get_annotations()
    a, b, c = st.columns([3, 2, 1], vertical_alignment="bottom")
    query = a.text_input("搜尋實驗、標籤或筆記", placeholder="搜尋 v0.4、因子、風控…", key="library_search").strip().casefold()
    status = b.selectbox("篩選狀態", ["全部", *ANNOTATION_STATUSES], key="library_status")
    only_favorites = c.checkbox("只看收藏", key="library_favorite")
    filtered = []
    for entry in entries:
        annotation = annotations.get(entry["id"], {})
        searchable = " ".join([entry["id"], entry["label"], annotation.get("note", ""), *annotation.get("tags", [])]).casefold()
        if query and query not in searchable:
            continue
        if only_favorites and not annotation.get("favorite"):
            continue
        if status != "全部" and annotation.get("status", "未整理") != status:
            continue
        filtered.append(entry)
    st.caption(f"顯示 {len(filtered)} / {len(entries)} 份實驗")
    if filtered:
        rows = [{"收藏": annotations.get(e["id"], {}).get("favorite", False), "實驗": e["label"],
                 "類型": e["kind"], "方案數": e["case_count"],
                 "狀態": annotations.get(e["id"], {}).get("status", "未整理"),
                 "標籤": ", ".join(annotations.get(e["id"], {}).get("tags", [])),
                 "資料結束": e.get("end") or "—"} for e in filtered]
        st.dataframe(pd.DataFrame(rows), hide_index=True, alt="實驗收藏、標籤與整理狀態清單")
        ids = [e["id"] for e in filtered]
        labels = {e["id"]: e["label"] for e in filtered}
        editing = st.selectbox("選擇要整理的實驗", ids, index=ids.index(selected) if selected in ids else 0,
                               format_func=lambda x: labels[x], key="library_editing")
        with st.container(border=True):
            st.subheader(labels[editing], anchor=False)
            annotation_form(store, editing)
        a, b = st.columns(2)
        a.button("開啟圖表", icon=":material/monitoring:", on_click=go_to, args=("總覽與圖表", editing))
        b.button("與 Agent 討論", icon=":material/chat_bubble:", on_click=go_to, args=("Agent 對話", editing))
    else:
        st.info("沒有符合條件的實驗，試試移除篩選條件。")
    st.download_button("匯出全部研究筆記", json.dumps(store.get_annotations(), ensure_ascii=False, indent=2),
                       "early-winter-notes.json", "application/json", icon=":material/download:")


def save_reply(store, message):
    try:
        target = json.loads(message.get("context") or "{}").get("experiment_id")
    except (ValueError, TypeError):
        target = None
    if not target:
        st.info("這則回覆未附實驗，請使用匯出對話保存。")
        return
    saved = store.get_annotation(target)
    note = saved["note"] + "\n\n---\nAgent 研究筆記（待驗證）\n" + message["content"]
    try:
        store.save_annotation(target, saved["favorite"], saved["tags"], saved["status"], note.strip())
        st.success("已加入當時附上的實驗筆記。")
    except ValueError as error:
        st.error(str(error))


def show_chat(experiment, store, provider_id, model, api_key, ready):
    from early_winter.workbench import book_learning
    from early_winter.workbench.chat_upload_ui import document_input, upload_controls
    from early_winter.workbench.book_learning_ui import show_learning_panel
    from early_winter.workbench.conversation import (
        connection_fingerprint, context_metadata, pack_context, resolve_messages,
        save_book_message, validate_book_citations,
    )
    from early_winter.workbench.knowledge_chat import (
        MAX_SOURCES, build_knowledge_context, is_book_learning_request, load_knowledge_images,
    )
    knowledge = KnowledgeStore(KNOWLEDGE_DB_PATH)
    chats = store.list_chats()
    chat_map = {c["id"]: c for c in chats}
    if st.session_state.get("chat_selection", "new") not in ["new", *chat_map]:
        st.session_state["chat_selection"] = "new"
    history = st.sidebar.expander("對話紀錄", expanded=True, icon=":material/forum:")
    chat_id = history.selectbox("選擇對話", ["new", *chat_map], key="chat_selection", persist_state="session",
                                format_func=lambda x: "新對話" if x == "new" else chat_map[x]["title"],
                                label_visibility="collapsed")
    history.button("新對話", icon=":material/add:", on_click=new_chat, width="stretch")
    if error_message := st.session_state.pop("chat_error", None):
        st.error(error_message)
    if tracking_receipt := st.session_state.pop("chat_tracking_receipt", None):
        st.info(tracking_receipt)
    saved_messages = store.get_messages(chat_id) if chat_id != "new" else []
    messages = resolve_messages(knowledge, saved_messages)
    if chat_id != "new":
        with history.popover("名稱與匯出", icon=":material/more_horiz:", width="stretch"):
            with st.form("rename-chat"):
                title = st.text_input("對話名稱", chat_map[chat_id]["title"], max_chars=200)
                if st.form_submit_button("更新名稱") and title.strip():
                    store.rename_chat(chat_id, title.strip())
                    st.rerun()
            transcript = "\n\n".join(f"## {'你' if m['role'] == 'user' else 'Agent'}\n\n{m['content']}" for m in messages)
            st.download_button("匯出對話 Markdown", transcript, "early-winter-chat.md", "text/markdown")
    composer_tools = st.bottom.container(horizontal=True, vertical_alignment="center",
                                         gap="small", key="ew-chat-tools")
    attachments = composer_tools.popover("附加資料", icon=":material/library_books:")
    from early_winter.workbench.chat_task_bridge import remember_scope, render_task_links
    remember_scope(chat_id, saved_messages, weekly_report_id=st.session_state.get("weekly_chat_report") if chat_id == "new" else None)
    render_task_links(knowledge, chat_id, composer_tools)
    from early_winter.workbench.weekly_bridge import render_weekly_chat
    if render_weekly_chat(store, chat_id, provider_id, model, api_key, ready, attachments=attachments):
        return
    research_options = composer_tools.popover("研究選項", icon=":material/tune:")
    with research_options:
        news_enabled = st.toggle("需要時查詢金融新聞", value=True, key="chat_financial_news_enabled",
            help="當問題需要近期金融事實時，由目前模型決定是否查詢 Yahoo Finance、已保存新聞與已配置搜尋。每輪最多一次查詢；一般對話不查詢。")
        investment_tracking = st.toggle("投資建議自動建立追蹤", value=True, key="chat_investment_tracking",
            help="投資問題會查詢適用的行情、盈利預期、持倉與估值，保存可觀測的入場、催化及失效條件。涵蓋個股、ETF、期貨與指數；條件觸發後重新研究，不會下單。")
        from early_winter.workbench.news_controls import render_news_search_credential
        with st.expander("新聞搜尋連線（選填）", expanded=False):
            news_search_key = render_news_search_credential(provider_id, api_key, widget_key="chat_news_search_key")
    if chat_id != "new":
        from early_winter.workbench.tracking_ui import render_chat_tracking
        render_chat_tracking(chat_id)
    sources = {source["id"]: source for source in knowledge.list_sources(include_deleted=False)}
    uploaded_ids = ([sid for sid in store.get_chat_uploads(chat_id) if sid in sources]
                    if chat_id != "new" else [])
    book_key = f"ew_upload_book_{chat_id}" if uploaded_ids else "chat_book_id"
    picker_ids = [sid for sid in sources if sid not in uploaded_ids] if len(uploaded_ids) < MAX_SOURCES else []
    if next_book := st.session_state.pop("ew_chat_next_book", None):
        st.session_state[book_key] = next_book
    if st.session_state.get(book_key, "") not in ["", *picker_ids]:
        st.session_state[book_key] = ""
    with attachments:
        upload_controls(store, chat_id, uploaded_ids, sources)
        render_experiment_picker()
        picked_book = st.selectbox("對話書籍", ["", *picker_ids], key=book_key, persist_state="session",
                              format_func=lambda value: sources[value]["title"] if value else "選擇要討論或學習的書籍")
        book_id = picked_book or next(iter(uploaded_ids), "")
        selected_sources = list(dict.fromkeys(([picked_book] if picked_book else []) + uploaded_ids))
        include_relations, as_of = True, None
        if book_id:
            with st.expander("跨書籍關聯與知識時間"):
                additional_options = [value for value in sources if value not in selected_sources]
                extra_key = f"ew_upload_related_{chat_id}_{book_id}" if uploaded_ids else f"chat_related_sources_{book_id}"
                available_slots = max(0, MAX_SOURCES - len(selected_sources))
                if extra_key in st.session_state:
                    st.session_state[extra_key] = [value for value in st.session_state[extra_key]
                                                    if value in additional_options][:available_slots]
                if available_slots:
                    additional = st.multiselect("一併參考的書籍或經驗", additional_options,
                                               format_func=lambda value: sources[value]["title"],
                                               max_selections=available_slots, key=extra_key,
                                               help="本次只引用所選來源；可加入其他書籍，讓 Agent 沿知識關係找到補充與反證。")
                    selected_sources.extend(additional)
                include_relations = st.toggle("沿知識關係補充相關記憶", value=True, key="chat_include_relations")
                if st.toggle("限制知識可見時間", key="chat_limit_knowledge_time"):
                    now_local = datetime.now(timezone(timedelta(hours=8)))
                    with st.container(horizontal=True, vertical_alignment="bottom"):
                        cutoff_date = st.date_input("截止日期（UTC+8）", value=now_local.date(),
                                                    min_value=datetime(1970, 1, 1).date(), key="chat_knowledge_date")
                        cutoff_time = st.time_input("截止時間（UTC+8）", value=time(23, 59, 59),
                                                    step=1, key="chat_knowledge_time")
                    if cutoff_date is None or cutoff_time is None:
                        st.info("請填寫完整的知識截止日期與時間。")
                        return
                    as_of = datetime.combine(cutoff_date, cutoff_time,
                                             tzinfo=timezone(timedelta(hours=8))).isoformat()
                    st.caption("只使用截止時間前已可見的目前版本；不還原修改前的內容。"
                               "為避免混入後來的資料，本次只傳送新問題，不附上舊對話或實驗摘要。")
                st.caption("相似候選不代表相互支持；已確認的關係是使用者判斷，仍須核對來源與證據。")
        book_busy = False
        if book_id:
            st.caption(f"本次範圍：{len(selected_sources)} 個來源。會將相關書籍摘要、最多 8 條有效記憶與知識關係傳送至 {PROVIDERS[provider_id].label}。")
            with st.expander("整本學習與進度"):
                learning_job = show_learning_panel(
                    knowledge, book_id, (provider_id, model, api_key, ready), key_prefix="chat-learning",
                    blocked_reason="請先關閉知識時間限制，再開始或繼續學習；仍可查看進度與停止既有任務。" if as_of else None)
                book_busy = bool(learning_job and learning_job.get("status") == "running")
            if book_busy:
                st.info("本書正在更新理解，可在「整本學習與進度」查看或停止任務。")
            st.caption("直接輸入「幫我學習整本書」也會啟動此任務；已完成的最新理解會跳過。")
            st.button("查看本書記憶", key="chat-open-book", icon=":material/menu_book:",
                      on_click=navigate_knowledge, args=("記憶追溯",),
                      kwargs={"ew_memory_book_id": book_id, "ew_memory_id": None})
        else:
            st.info("選擇一本書後，對話就能引用它的記憶與 Agent 理解。整本學習會逐條保存結果，並在最後更新摘要。")
        from early_winter.workbench.retrieval_preview import render_retrieval_preview
        from early_winter.workbench.rag_controls import retrieval_choice
        retrieval_mode = retrieval_choice("chat_retrieval_mode")
        render_retrieval_preview(knowledge, selected_sources, include_relations=include_relations, as_of=as_of,
                                 retrieval_mode=retrieval_mode)
        attach = st.toggle("附上目前實驗資料", value=bool(experiment) and not uploaded_ids,
                           key=f"ew_file_experiment_{chat_id}" if uploaded_ids else "attach_context",
                           disabled=experiment is None or as_of is not None) and as_of is None
        context = ""
        if attach and experiment:
            cases = {c["id"]: c for c in experiment["cases"]}
            default_cases = [c for c in ("primary", "initial-h006", "fixed_half", "baseline") if c in cases]
            if not default_cases:
                default_cases = list(cases)[:3]
            selected = st.multiselect("附上的方案", list(cases), default=default_cases,
                                      format_func=lambda x: cases[x]["label"], key=f"context-cases-{experiment['id']}")
            context = data.build_context(ROOT, experiment["id"], selected, max_chars=11000 if book_id else 18000)
            st.caption(f"實驗來源：{experiment['label']} · 送出時會一併傳送以下摘要至 {PROVIDERS[provider_id].label}。")
            with st.expander("預覽將傳送的實驗摘要"):
                st.json(json.loads(context), expanded=False)
        elif not book_id:
            st.caption(f"送出時僅傳送近期非書籍對話至 {PROVIDERS[provider_id].label}；尚未附上書籍或新的實驗摘要。")
    if chat_id != "new":
        st.subheader(chat_map[chat_id]["title"], anchor=False)
    experiment_selection = ({"id": experiment["id"], "case_ids": selected, "label": experiment["label"]}
                            if attach and experiment else None)
    remember_scope(chat_id, saved_messages, source_ids=selected_sources, as_of=as_of,
                   experiment=experiment_selection, retrieval_mode=retrieval_mode, include_relations=include_relations)
    scope = []
    if uploaded_ids:
        scope.extend(sources[sid]["title"] for sid in selected_sources)
    elif book_id:
        scope.append(sources[book_id]["title"] + (f" 等 {len(selected_sources)} 份來源" if len(selected_sources) > 1 else ""))
    if attach and experiment:
        scope.append(experiment["label"])
    if as_of:
        scope.append(f"截至 {as_of}")
    if scope:
        st.caption("已附上　" + " · ".join(scope))
    if book_busy:
        st.info("書籍學習進行中，可在「附加資料 → 整本學習與進度」查看或停止。")
    if not ready:
        st.info("請在「設定 → AI 與研究」選擇模型並填入 API Key。")
    composer_tools.caption(f"{PROVIDERS[provider_id].label} · {model}")
    for message in messages:
        with st.chat_message(message["role"], avatar=":material/ac_unit:" if message["role"] == "assistant" else None):
            st.markdown(message["content"])
            if message["role"] == "assistant":
                st.caption(("本機證據檢查" if message.get("book_metadata", {}).get("generation_mode") == "local_insufficient_evidence"
                            else "本機任務通知") if message["provider"] == "local" else f"{message['provider']} · {message['model']}")
                if message.get("book_message"):
                    if message.get("managed_status") == "ready":
                        from early_winter.workbench.rag_controls import retrieval_receipt
                        with st.popover("查看引用與研究資料", icon=":material/library_books:"):
                            retrieval_receipt(message.get("book_metadata", {}))
                            from early_winter.workbench.rag_controls import evidence_receipt
                            evidence_receipt(message.get("book_metadata", {}).get("evidence_assessment"),
                                             message.get("book_metadata", {}).get("answer_validation"))
                            ids = message.get("book_metadata", {}).get("memory_ids", [])
                            if ids:
                                with st.expander("本次回答收到的記憶來源"):
                                    for memory_id in ids:
                                        st.button(f"查看記憶 #{memory_id}", key=f"chat-source-{message['id']}-{memory_id}",
                                                  on_click=navigate_knowledge, args=("記憶追溯",),
                                                  kwargs={"ew_memory_id": memory_id})
                            st.caption("回答連結到當時的書籍版本；來源修改或移除後，舊內容不再用於後續對話。")
                elif message["provider"] != "local":
                    from early_winter.workbench.chat_market_drafts import render_save_chat_draft
                    with st.container(horizontal=True, vertical_alignment="center"):
                        receipt = context_metadata(message)
                        if receipt.get("experiment_id") or receipt.get("chat_news_sources"):
                            with st.popover("本次回答的資料", icon=":material/source:"):
                                if receipt.get("experiment_id"):
                                    st.text(str(receipt.get("label") or receipt["experiment_id"]))
                                    st.caption("、".join(str(case.get("label") or case["id"]) for case in receipt.get("cases", [])))
                                for source in receipt.get("chat_news_sources", []):
                                    st.text(str(source.get("title") or source.get("source_id") or "新聞來源"))
                                    st.caption("原文發布 " + str(source.get("original_published_at") or source.get("published_at") or "未確認")
                                               + " · 取得 " + str(source.get("retrieved_at") or source.get("available_at") or "未確認"))
                                    if source.get("url"):
                                        st.text(source["url"])
                        render_save_chat_draft(chat_id, message, store=store)
                        if st.button("存為研究筆記", key=f"save-reply-{message['id']}", icon=":material/note_add:"):
                            save_reply(store, message)
    suggestion = None
    if not messages:
        st.subheader("從一個問題開始", anchor=False)
        with st.container(horizontal=True):
            suggestions = ([("解釋本書的觀點", "請依本書提供的記憶與已保存理解，整理核心觀點、限制，並引用記憶編號。"),
                            ("學習整本書", "請幫我學習整本書的所有待更新記憶。")]
                           if book_id else [("比較策略取捨", "請比較附上各方案的收益、回撤與 Sharpe，指出取捨及不能推論的部分。"),
                                             ("找出驗證缺口", "根據這份實驗，哪些結論已被支持，哪些仍缺乏獨立驗證？"),
                                             ("整理下一步", "把這份實驗整理成觀察、待驗證假設與三個具體的下一步研究。")])
            if not book_id and not (attach and experiment):
                suggestions = [("研究一則市場消息", "如何判斷一則市場消息是否改變原有的投資假設？"),
                               ("規劃研究問題", "幫我把一個投資想法整理為研究問題、比較基準與待核查證據。")]
            for label, question in suggestions:
                if st.button(label, disabled=not ready or book_busy):
                    suggestion = question
    prompt = document_input(store, knowledge, chat_id, selected_sources, uploaded_ids=uploaded_ids, ready=ready,
                            busy=book_busy, as_of=as_of)
    prompt = prompt or suggestion
    retry = False
    if messages and messages[-1]["role"] == "user" and messages[-1].get("managed_status", "ready") == "ready":
        st.caption("上一則問題尚未取得回覆。重新送出會產生新的 API 請求。")
        retry = st.button("重新送出上一則問題", disabled=not ready or book_busy, key="retry_chat")
    if not (prompt or retry) or not ready or book_busy:
        return
    question = prompt or messages[-1]["content"]
    if is_book_learning_request(question):
        if as_of is not None:
            st.warning("學習會產生目前的新理解。請先關閉知識時間限制，再啟動整本學習。")
            return
        target = book_id or (next(iter(sources)) if len(sources) == 1 else None)
        if not target:
            st.warning("請先在「對話書籍」選擇要學習的書，再送出整本學習要求。")
            return
        try:
            current = book_learning.get_learning(knowledge, target)
            if current and current["status"] == "running":
                job = current
            elif current and current["status"] in {"paused", "failed", "interrupted", "cancelled"}:
                job = book_learning.resume_learning(knowledge, current["job_id"], provider_id, model, api_key)
            else:
                include_derived = bool(st.session_state.get(f"chat-learning-{target}-include-derived", False))
                job = book_learning.start_learning(knowledge, target, provider_id, model, api_key,
                                                   include_derived=include_derived)
            if chat_id == "new":
                chat_id = store.create_chat("書籍學習", "")
            event = json.dumps({"book_learning_job": job["job_id"], "source_ids": [target]})
            scope = "原文、使用者補充與衍生研究記憶" if job.get("include_derived") else "原文與使用者補充記憶"
            store.add_message(chat_id, "user", f"請學習所選書籍的全部待更新{scope}。", context=event)
            receipt = ("整本學習任務已完成，請查看上方進度與書籍摘要。" if job["status"] == "complete" else
                       f"已建立或接續整本學習任務，範圍是本書的{scope}。系統會逐條保存理解，跳過已完成項目，再更新書籍摘要。上方可以查看進度、停止與繼續；這則通知不代表已學完。")
            store.add_message(chat_id, "assistant", receipt, "local", "", event)
            st.session_state["next_chat"] = chat_id
            st.session_state["ew_chat_next_book"] = target
            st.rerun()
        except (ChatError, ValueError, OSError, sqlite3.Error):
            st.error("整本學習尚未啟動或繼續，請查看上方任務狀態、剩餘請求額度與 AI 連線設定。")
            return
    try:
        evidence = build_knowledge_context(knowledge, selected_sources, question,
                                           include_relations=include_relations, as_of=as_of,
                                           retrieval_mode=retrieval_mode,
                                           cover_sources=bool(uploaded_ids)) if selected_sources else None
        try:
            images = load_knowledge_images(knowledge, evidence) if evidence else []
        except ValueError as error:
            raise ChatError(str(error)) from None
        packed = pack_context(context, evidence)
        if chat_id == "new":
            chat_id = store.create_chat("書籍對話" if book_id else question[:70], experiment["id"] if attach and experiment else "")
        eligible_history = resolve_messages(knowledge, saved_messages, source_ids=selected_sources)
        request_messages = [] if as_of is not None else [
            {"role": m["role"], "content": m["content"]} for m in eligible_history]
        if prompt:
            if evidence:
                save_book_message(store, knowledge, chat_id, "user", question, evidence["snapshot"])
            else:
                store.add_message(chat_id, "user", question)
            request_messages.append({"role": "user", "content": question})
        elif not eligible_history or eligible_history[-1]["role"] != "user":
            raise ChatError("上一則問題的書籍來源已變更或尚未選取，請重新選書並提問。")
        elif as_of is not None:
            request_messages.append({"role": "user", "content": question})
        with st.spinner(f"{PROVIDERS[provider_id].label} 正在閱讀所選資料並回覆…"):
            from early_winter.workbench.chat_news import complete_chat_with_news, needs_financial_news
            from early_winter.workbench.investment_tracking import investment_question
            track_current = investment_tracking and as_of is None and investment_question(question)
            if (news_enabled and needs_financial_news(question)) or track_current:
                from early_winter_news import news_store
                response = complete_chat_with_news(provider_id, model, api_key, request_messages, packed,
                    images=images, as_of=as_of, news_db_path=news_store.DEFAULT_DB_PATH,
                    search_api_key=news_search_key, finalizer=complete_chat,
                    enabled=news_enabled, investment_tracking=track_current)
            else:
                response = complete_chat(provider_id, model, api_key, request_messages, packed,
                                         **({"images": images} if images else {}))
        if response.get("provider") != "local":
            st.session_state["ai_verified_connection"] = connection_fingerprint(provider_id, model, api_key)
        if evidence:
            validate_book_citations(response["text"], evidence)
            assistant_message_id = save_book_message(store, knowledge, chat_id, "assistant", response["text"], evidence["snapshot"],
                              provider=response["provider"], model=response["model"],
                              experiment_id=experiment["id"] if attach and experiment else "",
                              memory_ids=[m["memory_id"] for m in evidence["memories"]],
                              retrieval_diagnostics=evidence.get("retrieval_diagnostics"),
                              evidence_assessment=response.get("evidence_assessment"),
                              answer_validation=response.get("answer_validation"),
                              generation_mode=response.get("generation_mode"))
        else:
            from early_winter.workbench.chat_market_drafts import draft_message_context
            assistant_message_id = store.add_message(chat_id, "assistant", response["text"],
                response["provider"], response["model"], draft_message_context(context, response))
        if response.get("tracking_payload"):
            from early_winter.workbench.investment_tracking import register_chat_investment, registration_text
            from early_winter.workbench.tracking_ui import tracking_database
            try:
                registered = register_chat_investment(tracking_database(), response,
                    chat_id=chat_id, message_id=assistant_message_id)
                st.session_state["chat_tracking_receipt"] = registration_text(registered)
            except (ValueError, OSError, sqlite3.Error):
                st.session_state["chat_tracking_receipt"] = "回答已保存，但追蹤入帳未完成；本次不會顯示為已啟動追蹤。"
        st.session_state["next_chat"] = chat_id
        st.rerun()
    except (ChatError, ValueError) as error:
        if isinstance(error, ChatError):
            st.session_state.pop("ai_verified_connection", None)
        st.session_state["next_chat"] = chat_id
        st.session_state["chat_error"] = (str(error) if isinstance(error, ChatError) else
                                           "書籍或理解已更新，這次回答未保存。請以最新記憶重新提問。")
        st.rerun()


def render_experiment_picker():
    if not by_id:
        st.info("目前沒有已保存的實驗。")
        return
    selected = st.selectbox("目前實驗", list(by_id), format_func=lambda value: by_id[value]["label"],
                            key="experiment", persist_state="session")
    st.caption(f"{len(entries)} 份實驗 · {by_id[selected]['case_count']} 個方案")
    if st.button("重新整理資料", icon=":material/refresh:"):
        for cached in (catalog, experiment_data, curve_data, table_data, trace_catalog):
            cached.clear()
        st.rerun()


def open_backtest():
    st.session_state.update(workspace="行情與執行", ndx_view="研究流程", ndx_operation="backtest")


st.session_state.setdefault("workspace", "Agent 對話")
linked_view = st.query_params.get("view")
if linked_view in ("memory", "weekly") and st.session_state.get("winter_open_view") != linked_view:
    st.session_state.update(workspace={"memory":"知識庫", "weekly":"每週市場研報"}[linked_view], winter_open_view=linked_view)
if linked_view == "chat" and not st.session_state.get("ew_opened_chat_link"):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="對話", ew_opened_chat_link=True)
elif linked_view != "chat":
    st.session_state.pop("ew_opened_chat_link", None)
linked_edition = st.query_params.get("edition") if linked_view == "weekly" else None
if linked_edition != st.session_state.get("weekly_opened_link"):
    st.session_state["weekly_opened_link"] = linked_edition
    if linked_edition:
        st.session_state.update(workspace="每週市場研報", weekly_next_edition=linked_edition)
if destination := consume_news_navigation():
    st.session_state["workspace"] = destination
if st.session_state.get("workspace") not in LOCATIONS:
    st.session_state["workspace"] = "每週市場研報"
if st.session_state.get("library_view") not in ("實驗筆記", "策略"):
    st.session_state["library_view"] = "實驗筆記"
st.session_state.setdefault("chat_book_id", "")
st.session_state.setdefault("ai_provider", os.environ.get("LLM_PROVIDER", "deepseek").strip().lower())
if st.session_state["ai_provider"] not in PROVIDERS:
    st.session_state["ai_provider"] = "deepseek"
if next_chat := st.session_state.pop("next_chat", None):
    st.session_state["chat_selection"] = next_chat

page = st.session_state["workspace"]
section_name, _ = LOCATIONS[page]
with st.sidebar:
    st.html('<div class="ew-brand"><span class="ew-brand-mark"><span class="ew-snow">ac_unit</span></span><div><strong>Winter</strong><span>研究工作台</span></div></div>')
    render_sidebar_navigation(page)

section, _, description = PAGE_NOTES.get(page, ("工作台設定", page, "設定研究使用的連線、資料與排程。"))
page_header(section_name, section, description)
render_section_navigation(page)
entries = catalog(str(ROOT)) if section_name in ("策略與回測", "AI 對話") else []
by_id = {entry["id"]: entry for entry in entries}
identifier = st.session_state.get("experiment") if by_id else None
if by_id and identifier not in by_id:
    identifier = next(iter(by_id))
    st.session_state["experiment"] = identifier
if section_name == "策略與回測":
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.popover("目前研究", icon=":material/query_stats:"):
            render_experiment_picker()
        st.button("執行回測", on_click=open_backtest, icon=":material/play_arrow:")

provider_id, model, effective_key, model_valid, verified = connection_values()
workspace_state = dict(experiment_count=len(entries), has_key=bool(effective_key),
                       verified=verified, model_valid=model_valid)
try:
    if page == "AI 與研究":
        render_research_settings()
    elif page == "每週排程":
        from early_winter.workbench.weekly_ui import render_weekly_schedule
        render_weekly_schedule()
    elif page in NEWS_PAGES:
        gateway = os.environ.get("WINTER_COMMANDER_URL", "http://127.0.0.1:8766")
        if page == "實時新聞":
            st.link_button("新聞事件與研究交接", gateway + "/news", icon=":material/news:")
        if page == "報告展示":
            st.link_button("開啟已遷移的研報與原文", gateway + "/archive", icon=":material/library_books:")
        if page == "新聞來源":
            show_data_connections()
        render_news(page, provider_id, model, effective_key, bool(effective_key) and model_valid)
    elif page in BROKER_PAGES:
        render_broker(page, ROOT)
    elif page in ("知識庫", "記憶追溯", "識海星圖", "回撤反查"):
        knowledge = KnowledgeStore(KNOWLEDGE_DB_PATH)
        evidence_catalog = trace_catalog(str(ROOT))
        if page == "知識庫":
            from early_winter.workbench.knowledge import show_sources
            show_sources(knowledge, evidence_catalog, navigate_knowledge)
        elif page == "記憶追溯":
            from early_winter.workbench.knowledge import show_memories
            show_memories(knowledge, evidence_catalog, navigate_knowledge,
                          provider_id=provider_id, model=model, api_key=effective_key,
                          ready=bool(effective_key) and model_valid)
        elif page == "識海星圖":
            from early_winter.workbench.constellation_ui import show_constellation
            show_constellation(knowledge, navigate_knowledge)
        else:
            from early_winter.workbench.trace import show_trace
            show_trace(evidence_catalog, knowledge, navigate_knowledge, selected_experiment=identifier)
    elif page == "Agent 對話":
        experiment = None
        if identifier is not None and not by_id[identifier].get("errors"):
            try:
                experiment = experiment_data(str(ROOT), identifier)
            except data.ArtifactError:
                pass
        st.session_state.setdefault("agent_conversation_mode", "A5")
        conversation_mode = st.segmented_control("使用方式", ["A5", "對話", "研究任務"],
            key="agent_conversation_mode", required=True, persist_state="session",
            format_func={"A5":"A5 協作對話", "對話": "文件與快速對話", "研究任務": "深度研究"}.get)
        if conversation_mode == "A5":
            from winter_agents import chat_ui
            # Existing sessions can still hold the older chat module outside Streamlit's watch root.
            if not hasattr(chat_ui, "INTENT_LABELS"):
                from importlib import reload
                reload(chat_ui)
            from early_winter.workbench.providers import provider_environment_key
            openai_key = effective_key if provider_id == "openai" else provider_environment_key("openai")
            chat_ui.show_commander(openai_key=openai_key)
        elif conversation_mode == "研究任務":
            st.session_state.setdefault("ew_deep_kind", "研究任務")
            kind = st.segmented_control("研究類型", ["研究任務", "投資研判"],
                                        required=True, key="ew_deep_kind", persist_state="session")
            if kind == "投資研判":
                from early_winter.workbench.sector_ui import render_sector_opportunities
                render_sector_opportunities(provider_id, model, effective_key, bool(effective_key) and model_valid)
            else:
                from early_winter.workbench.task_ui import render_research_tasks
                from early_winter_news import news_store
                render_research_tasks(KnowledgeStore(KNOWLEDGE_DB_PATH), provider_id=provider_id,
                    model=model, api_key=effective_key, ready=bool(effective_key) and model_valid,
                    news_db_path=news_store.DEFAULT_DB_PATH, chat_store=WorkbenchStore(DB_PATH))
        else:
            show_chat(experiment, WorkbenchStore(DB_PATH), provider_id, model, effective_key,
                      bool(effective_key) and model_valid)
    elif page == "實驗整理":
        view = st.segmented_control("整理內容", ["實驗筆記", "策略"], key="library_view")
        if view == "策略":
            from early_winter.workbench.strategies import show_strategies
            show_strategies(ROOT, entries, KnowledgeStore(KNOWLEDGE_DB_PATH), navigate_knowledge, go_to)
        else:
            show_library(entries, WorkbenchStore(DB_PATH), identifier)
    else:
        if identifier is None:
            research_hub(go_to, **workspace_state)
            st.info("請將工作台放在包含 runs/ 的 Early-winter 專案根目錄，即可查看原有實驗與討論功能。")
            st.stop()
        if by_id[identifier].get("errors"):
            st.error("這份實驗資料不完整：" + "；".join(by_id[identifier]["errors"]))
            st.stop()
        experiment = experiment_data(str(ROOT), identifier)
        store = WorkbenchStore(DB_PATH)
        if page == "總覽與圖表":
            show_overview(experiment, store, **workspace_state)
except (data.ArtifactError, OSError, sqlite3.Error, ValueError) as error:
    st.error("無法讀取所選資料或本機研究庫，請確認檔案完整且資料夾可寫入。")
    if isinstance(error, data.ArtifactError):
        st.caption(str(error))

finally:
    with st.sidebar:
        render_settings_link()
