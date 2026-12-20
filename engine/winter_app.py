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
WINTER_ROOT = ROOT.parent
if str(WINTER_ROOT) not in sys.path:
    sys.path.insert(0, str(WINTER_ROOT))
import runtime as _winter_runtime

_winter_runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST") == "1")

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from winter_agents.workbench_upgrade import ensure_dashboard_ui
ensure_dashboard_ui()
from winter_agents.visual_ocr_upgrade import ensure_visual_ui
ensure_visual_ui()
from winter_agents.visual_strategy_ui import refresh as refresh_strategy_ui
refresh_strategy_ui()
from winter_agents.intraday_upgrade import ensure_research_ui
ensure_research_ui()

from early_winter.workbench import data
from early_winter.workbench.i18n import language_selector, output_language, tr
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
    DEPARTMENT_LOCATIONS as LOCATIONS, DEPARTMENT_TITLES, MAIN_VIEWS, DASHBOARD, HOME, AUTO_RUN, RESULTS, SETTINGS, navigation_label, navigate_main, render_main_navigation,
    render_section_navigation, render_sidebar_navigation,
)
from early_winter.workbench.settings import connection_values, render_research_settings, show_data_connections

load_dotenv(ROOT / ".env", override=False)
st.set_page_config(page_icon=":material/ac_unit:", layout="wide", initial_sidebar_state="auto")
apply_style()
with st.container(key="winter-titlebar", horizontal=True, vertical_alignment="center", gap="small"):
    page_title_slot = st.container(key="winter-titles", gap=None)
    with st.container(key="winter-title-actions", horizontal=True, width="content", vertical_alignment="center"):
        today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y.%m.%d")
        st.html(f'<div class="winter-date">{today}<span>HKT</span></div>', width="content")
        language_selector()
st.set_page_config(page_title=tr("Winter · 研究工作台", "Winter · Research workbench"))
DB_PATH = Path(os.environ.get("EARLY_WINTER_WORKBENCH_DB", str(ROOT / ".local/workbench.sqlite3")))
KNOWLEDGE_DB_PATH = Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB", str(ROOT / "memory_training/private/knowledge.db")))
RESEARCH_PAGES = ["總覽與圖表", "實驗整理", "Agent 對話", "知識庫", "記憶追溯", "識海星圖", "回撤反查"]
PAGES = [*RESEARCH_PAGES, *NEWS_PAGES, *BROKER_PAGES]
PAGE_NOTES = {
    "策略待辦": (tr("策略待辦", "Research handoffs"), "", tr("沿用新聞簡報的原文和研究問題，交給策略部驗證。", "Continue a research question using the evidence in its original news brief.")),
    "模擬策略提案": (tr("模擬策略提案", "Paper strategy proposals"), "", tr("核對指定因子報告的規則與送審資格。", "Inspect the selected factor report and its eligibility for risk review.")),
    "Vibe 因子研究": (tr("Vibe 因子研究", "Vibe factor research"), "", tr("查看因子、比較已保存的結果，或開啟原生公式目錄。", "Browse factors, compare saved results, or open the native formula catalog.")),
    "Qlib 分段與成本比較": (tr("Qlib 分段與成本比較", "Qlib period and cost comparison"), "", tr("比較不同期間、策略規則和成本假設。", "Compare periods, rules and cost assumptions.")),
    "總覽與圖表": (tr("研究總覽", "Research overview"), "讓資訊沉澱，讓研究生長。", tr("從市場消息到書籍知識，再到可追溯的策略驗證。", "Explore market news, books and the evidence behind strategy tests.")),
    "實驗整理": (tr("策略研究", "Strategy research"), "把每一次嘗試，留成下一步的依據。", tr("整理實驗、比較策略、保存研究筆記。", "Organize experiments, compare strategies, and save research notes.")),
    "Agent 對話": (tr("工作台", "Workbench"), "", tr("查來源、討論投資想法，或請助手安排回測。已有的結果可在同一段對話中追問。", "Find a source, discuss an investment idea, or request a backtest. Follow up on saved results in the same conversation.")),
    "投資分析": (tr("分析師團隊", "Analyst team"), "", tr("投資分析經理按問題邀請人物分析師，彙整研究依據及意見分歧。", "The research manager selects analysts for each question and brings together their evidence and differences of opinion.")),
    "策略版本": (tr("策略版本", "Strategy versions"), "", tr("查看每版策略的規則、研究來源、歷次回測和候選狀態。", "Review a version’s rules, research source, backtests and candidate status.")),
    "策略比較": (tr("策略比較", "Strategy comparison"), "", tr("比較兩個每週選板塊的策略與期初等權持有，核對每次調倉及成本。", "Compare two weekly sector strategies against a buy-and-hold benchmark and inspect their rebalances and costs.")),
    "長期風控複核": (tr("長期風控複核", "Long-term risk review"), "", tr("按六段封存回測檢查回撤，查閱每份新複核與原研究的依據。", "Check drawdowns across six archived periods and trace the evidence for each review.")),
    "長期因子比較": (tr("長期因子比較", "Long-term factor comparison"), "", tr("在相同歷史行情、期間和成本下，將所選因子與兩個固定基準比較。", "Compare a chosen factor with two fixed benchmarks using identical history, windows and costs.")),
    "中文策略草稿": (tr("中文策略草稿", "Strategy ideas"), "", tr("提出想法，檢查因子配比與買賣時間，再決定是否確認並回測。", "Describe an idea, inspect factor weights and execution times, then decide whether to confirm and backtest.")),
    "NDx 本機研究": (tr("NDx 研究工具", "NDx research tools"), "", tr("在本機準備行情、計算因子及執行 NDx 回測。", "Prepare market data, calculate factors, and run NDx backtests locally.")),
    "策略執行": (tr("執行經理", "Execution manager"), "", tr("授權已通過風控的策略，逐日查看虛擬資金、持倉及模擬成交。", "Authorize risk-reviewed strategies and track virtual cash, positions and paper fills.")),
    "知識庫": (tr("知識生長", "Research library"), "讀過的內容，成為可用的知識。", tr("匯入書籍與經驗，學習、修訂，並連接策略研究。", "Import books and notes, review what you have learned, and link it to strategy research.")),
    "記憶追溯": (tr("研究脈絡", "Research sources"), "每一個理解，都找得到來處。", tr("查看原文、知識卡與實驗證據之間的關係。", "Trace connections between source text, knowledge cards, and experimental evidence.")),
    "識海星圖": (tr("知識宇宙", "Knowledge map"), "讓不同的知識，在這裡相遇。", tr("探索記憶之間的語義連結、證據與反例，從一顆星回到它的來源。", "Explore connections, evidence, and counterexamples. Select a star to see its source.")),
    "回撤反查": (tr("回到現場", "Drawdown analysis"), "沿著曲線，理解當時的決定。", tr("從回撤區間查看持倉、成交、策略與研究依據。", "Review positions, fills, strategy decisions, and evidence during a drawdown.")),
    "實時新聞": (tr("新聞收集經理", "News collection manager"), "", tr("一位新聞收集經理整理來源及事件時間線。可直接查找已收錄的新聞原文。", "One news collection manager organizes sources and the event timeline. Look up the original items in the local news archive.")),
    "新聞查詢": (tr("事件研判", "Event analysis"), "把消息放回脈絡。", tr("分析影響、補充證據，追蹤同一事件的判斷變化。", "Assess the impact of an event and track how the evidence changes.")),
    "每週市場研報": (tr("跨市場研究", "Cross-market research"), "每週市場研報", tr("比較本週資產表現，閱讀主題研判，並追蹤可驗證的投資線索。", "Compare this week’s asset performance, read thematic analysis, and track investment ideas.")),
    "板塊機會": (tr("主動研究", "Sector research"), "從變化中提出問題。", tr("分析師方法引導機會發現，串接補證、定價、反證與追蹤覆盤。", "Investigate opportunities through pricing, supporting evidence, counterarguments, and follow-up.")),
    "跨新聞研究": (tr("研究與驗證", "Research and validation"), "把不同消息連成可驗證的判斷。", tr("AI 基礎設施與消費零售：證據、財務情境、事前版本與到期覆盤。", "Review AI infrastructure and retail research, scenarios, dated forecasts, and outcomes.")),
    "新聞來源": (tr("資訊源頭", "Source management"), "讓研究有穩定的來源。", tr("收集公開新聞、機構研究與公司申報，查看來源健康與更新排程。", "Collect public news, institutional research, and filings. Check source health and schedules.")),
    "研究閱讀": (tr("深度閱讀", "Research reading"), "讓不同的觀點，彼此對照。", tr("搜尋完整新聞庫、保存關注清單、比較機構觀點。", "Search the news archive, save watchlists, and compare institutional views.")),
    "圖表庫": (tr("數據與證據", "Charts and evidence"), "給每一張圖，留下完整出處。", tr("保存來源圖表與數據，把證據帶入研究報告。", "Save charts alongside their source data and use them as evidence in reports.")),
    "研究報告": (tr("形成觀點", "Research writing"), "從材料出發，寫下有根據的判斷。", tr("選材、補證、撰寫與審稿，保留每一次修訂。", "Select materials, collect evidence, draft and review reports, and keep the revision history.")),
    "報告展示": (tr("研究收藏", "Research archive"), "讓完成的研究，值得再次閱讀。", tr("閱讀、搜尋、編輯與匯出已保存的報告。", "Read, search, edit, and export saved reports.")),
    "行情與執行": (tr("Futu 模擬帳戶", "Futu paper account"), "", tr("查詢 OpenD 帳戶快照、持倉與委託紀錄。", "Read your OpenD paper account snapshot, positions and order history.")),
}
METRIC_COLUMNS = {"label": tr("方案", "Variant"), "total_return": tr("累計收益 %", "Total return %"), "sharpe": "Sharpe",
                  "max_drawdown": tr("最大回撤 %", "Max drawdown %"), "max_underwater_sessions": tr("最長低於前高（日）", "Longest time below peak (days)"),
                  "sessions": tr("交易日", "Trading days"), "eligible": tr("達採用門檻", "Meets adoption threshold")}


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
            tr("累計收益 %", "Total return %"): st.column_config.NumberColumn(format="%.2f"),
            tr("最大回撤 %", "Max drawdown %"): st.column_config.NumberColumn(format="%.2f"),
            "Sharpe": st.column_config.NumberColumn(format="%.4f"),
        }, alt=tr("所選實驗各方案的原始績效比較", "Performance comparison for all variants in the selected experiment"))


def plot(fig, key, alt):
    st.plotly_chart(fig, key=key, width="stretch", theme=None, alt=alt,
                    config={"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]})


def annotation_form(store, experiment_id, prefix="annotation"):
    saved = store.get_annotation(experiment_id)
    with st.form(f"{prefix}-{experiment_id}"):
        a, b = st.columns([1, 2], vertical_alignment="bottom")
        favorite = a.checkbox(tr("加入收藏", "Favorite"), value=saved["favorite"], key=f"{prefix}-{experiment_id}-favorite")
        status = b.selectbox(tr("研究狀態", "Research status"), ANNOTATION_STATUSES,
                             index=ANNOTATION_STATUSES.index(saved["status"]), format_func=option_label,
                             key=f"{prefix}-{experiment_id}-status")
        tags = st.text_input(tr("標籤", "Tags"), value=", ".join(saved["tags"]),
                             placeholder=tr("例如：風控, 因子, 下次驗證", "e.g. risk, factors, follow-up"), max_chars=800,
                             key=f"{prefix}-{experiment_id}-tags")
        note = st.text_area(tr("研究筆記", "Research notes"), value=saved["note"], height=180, max_chars=40000,
                            placeholder=tr("記下觀察、疑問與下一步要驗證的假設。", "Record observations, questions, and hypotheses to test."),
                            key=f"{prefix}-{experiment_id}-note")
        if st.form_submit_button(tr("儲存整理", "Save notes"), icon=":material/save:", type="primary"):
            try:
                store.save_annotation(experiment_id, favorite, tags, status, note)
                st.success(tr("收藏、標籤與筆記已儲存在本機。", "Favorites, tags, and notes saved locally."))
            except ValueError as error:
                st.error(str(error))


def option_label(value):
    labels = {"驗證區間": "Validation", "全部歷史": "Full history", "自訂": "Custom", "全部": "All",
              "未整理": "Unsorted", "觀察中": "Watching", "待驗證": "To validate", "已封存": "Archived",
              "研究任務": "Research tasks", "投資研判": "Investment analysis",
              "實驗筆記": "Experiment notes", "策略": "Strategies"}
    return tr(value, labels.get(value, value))


def show_overview(experiment, store, **workspace_state):
    cases = experiment["cases"]
    case_map = {c["id"]: c for c in cases}
    if not cases:
        research_hub(go_to, **workspace_state)
        st.info(tr("這份紀錄是工程或記憶事件驗收，沒有可比較的策略績效。", "This record documents an engineering or memory test. It has no comparable strategy performance."))
        st.json(experiment.get("acceptance", {}), expanded=True)
        annotation_form(store, experiment["id"], "overview")
        return
    preferred = "primary" if "primary" in case_map else "initial-h006" if "initial-h006" in case_map else cases[0]["id"]
    with st.container(border=True, key="ew-summary", gap="small"):
        label_col, focus_col = st.columns([1.4, 1], vertical_alignment="center")
        with label_col:
            st.subheader(tr("研究概況", "Research overview"), anchor=False, icon=":material/query_stats:")
            st.caption(tr(f"{experiment['label']}  /  {experiment.get('start') or '未提供起日'} → {experiment.get('end') or '未提供迄日'}", f"{experiment['label']}  /  {experiment.get('start') or 'Start unavailable'} → {experiment.get('end') or 'End unavailable'}"))
        with focus_col:
            selected_case = st.selectbox(tr("焦點方案", "Focus variant"), list(case_map), index=list(case_map).index(preferred),
                                          format_func=lambda x: case_map[x]["label"], key=f"focus-{experiment['id']}")
        focus = case_map[selected_case]
        with st.container(horizontal=True, key="ew-metrics", horizontal_alignment="distribute"):
            st.metric(tr("累計收益", "Total return"), fmt(focus.get("total_return"), True))
            st.metric("Sharpe", fmt(focus.get("sharpe"), decimals=4))
            st.metric(tr("最大回撤", "Maximum drawdown"), fmt(focus.get("max_drawdown"), True))
            st.metric(tr("最長低於前高", "Longest time below peak"), fmt(focus.get("max_underwater_sessions"), decimals=0) + tr(" 日", " days"))
        st.caption(tr("已保存的完整驗證區間 · 下方日期篩選僅調整圖表，逐筆明細保留完整區間。", "Saved validation period. Date filters apply to charts. Trade details cover the full period."))
    research_hub(go_to, **workspace_state)
    for warning in experiment.get("warnings", []):
        st.warning(warning)
    trace_id = f"{experiment['id']}/{selected_case}"
    if trace_id in {entry['id'] for entry in trace_catalog(str(ROOT)).list_experiments()}:
        st.button(tr("反查這個方案的回撤", "Inspect this variant’s drawdowns"), icon=":material/travel_explore:",
                  on_click=navigate_knowledge, args=("回撤反查",), kwargs={"ew_trace_id": trace_id})
    available = [c["id"] for c in cases if c.get("curve_available")]
    if available:
        with st.container(border=True, key="ew-chart"):
            st.subheader(tr("淨值走勢", "Net asset value"), anchor=False)
            defaults = [x for x in [selected_case, "fixed_half", "baseline"] if x in available]
            if not defaults:
                defaults = available[:2]
            chosen = st.multiselect(tr("比較方案", "Compare variants"), available, default=list(dict.fromkeys(defaults)),
                                      format_func=lambda x: case_map[x]["label"], max_selections=6,
                                      key=f"curves-{experiment['id']}-{selected_case}")
            raw = {c: curve_data(str(ROOT), experiment["id"], c) for c in chosen}
            if raw:
                minimum = min(frame.date.min() for frame in raw.values()).date()
                maximum = max(frame.date.max() for frame in raw.values()).date()
                a, b = st.columns([1, 2], vertical_alignment="bottom")
                mode = a.segmented_control(tr("圖表區間", "Chart range"), ["驗證區間", "全部歷史", "自訂"], default="驗證區間",
                                           key=f"range-mode-{experiment['id']}", format_func=option_label)
                start = pd.Timestamp(experiment.get("start") or minimum).date() if mode == "驗證區間" else minimum
                end = pd.Timestamp(experiment.get("end") or maximum).date() if mode == "驗證區間" else maximum
                if mode == "自訂":
                    interval = b.date_input(tr("起迄日期", "Date range"), value=(minimum, maximum), min_value=minimum, max_value=maximum,
                                             key=f"date-range-{experiment['id']}")
                    if len(interval) != 2:
                        st.info(tr("請選擇完整的起日與迄日。", "Select both a start date and an end date."))
                        return
                    start, end = interval
                else:
                    b.caption(tr(f"{start} — {end} · 拖曳圖表可放大，雙擊恢復", f"{start} — {end} · Drag to zoom. Double-click to reset."))
                curves = {case_map[c]["label"]: window_curve(frame, start, end) for c, frame in raw.items()}
                nonempty = {k: v for k, v in curves.items() if not v.empty}
                if nonempty:
                    plot(comparison_figure(nonempty), "nav-chart", tr("所選策略在篩選日期內的淨值指數比較", "Net asset value of selected strategies over the chart period"))
                    st.caption(tr("以所選區間前一交易日淨值為 100；沒有前日紀錄時以首日為 100。圖表不重新選參或模擬交易。", "The index starts at 100 on the trading day before the selected range, or on the first available day. Changing dates does not rerun the backtest."))
                    ranges = {(str(f.date.min()), str(f.date.max()), len(f)) for f in nonempty.values()}
                    if len(ranges) > 1:
                        st.warning(tr("部分方案的日期覆蓋不同；請先確認共同區間再比較。", "The variants cover different dates. Check their common period before comparing them."))
                    with st.expander(tr("查看區間收益與下載曲線", "View returns and download curves")):
                        window_rows = [{tr("方案", "Variant"): label, tr("區間收益 %", "Period return %"): (f.normalized.iloc[-1] / 100 - 1) * 100,
                                        tr("區間最大回撤 %", "Period max drawdown %"): f.drawdown.min(), tr("交易日", "Trading days"): len(f)} for label, f in nonempty.items()]
                        st.dataframe(pd.DataFrame(window_rows), hide_index=True, alt=tr("圖表區間重新計算的收益與回撤", "Returns and drawdowns recalculated for the chart period"))
                        combined = pd.concat([f.assign(case=label) for label, f in nonempty.items()], ignore_index=True)
                        st.download_button(tr("下載所選曲線 CSV", "Download selected curves as CSV"), combined.to_csv(index=False).encode("utf-8-sig"),
                                           "early-winter-curves.csv", "text/csv", icon=":material/download:")
                else:
                    st.info(tr("此日期區間沒有曲線資料。", "No curve data for this date range."))
            else:
                st.info(tr("選擇至少一個方案以顯示圖表。", "Select at least one variant to display the chart."))
        if raw and nonempty:
            with st.container(border=True, key="ew-drawdown"):
                st.subheader(tr("回撤比較", "Drawdown comparison"), anchor=False)
                plot(comparison_figure(nonempty, "drawdown", 250), "dd-chart", tr("所選策略自區間起點計算的回撤百分比", "Drawdown percentages for the selected strategies"))
            detail_id = selected_case if selected_case in raw else next(iter(raw))
            detail = window_curve(raw[detail_id], start, end)
            with st.container(border=True, key="ew-monthly"):
                st.subheader(tr("月度收益", "Monthly returns"), anchor=False)
                st.caption(case_map[detail_id]["label"] + tr(" · 首尾月份可能是不完整月份", " · The first and last months may be incomplete."))
                if not detail.empty:
                    plot(monthly_figure(detail), "monthly-chart", tr("所選方案每個月的複利收益熱圖", "Monthly compounded returns for the selected variant"))
            with st.expander(tr("曝險變化", "Exposure over time"), expanded=False, on_change="rerun", key="exposure-panel") as panel:
                if panel.open and not detail.empty:
                    st.caption(tr("倍率乘在原策略的目標曝險上，與帳戶實際持倉比例不同。", "The multiplier applies to the strategy’s target exposure. Actual portfolio weights may differ."))
                    plot(exposure_figure(detail), "exposure-chart", tr("實際總曝險與原策略倍率隨時間變化", "Actual gross exposure and strategy multiplier over time"))
    else:
        st.info(tr("這份歷史匯出只保存績效摘要，沒有逐日曲線；下方仍可比較方案及查看研究過程。", "This historical export contains performance summaries. Compare the variants and review the research below."))
    with st.container(border=True, key="ew-comparison"):
        st.subheader(tr("方案比較", "Variant comparison"), anchor=False)
        table = comparison_table(cases)
        show_table(table, "case-comparison")
        st.download_button(tr("下載績效表 CSV", "Download performance as CSV"), table.to_csv(index=False).encode("utf-8-sig"),
                           "early-winter-comparison.csv", "text/csv", icon=":material/download:")
    if experiment.get("rounds"):
        st.subheader(tr("研究過程", "Research history"), anchor=False)
        for record in experiment["rounds"]:
            title = tr(f"第 {record.get('round', '—')} 輪 · {record.get('candidate_id', '')}", f"Round {record.get('round', '—')} · {record.get('candidate_id', '')}")
            with st.expander(title):
                st.json(record, expanded=False)
    with st.expander(tr("逐筆資料", "Transaction details"), on_change="rerun", key="detail-panel") as panel:
        if panel.open:
            table_name = st.segmented_control(tr("資料類型", "Data type"), ["fills", "decisions", "holdings", "completion"],
                default="fills", format_func=lambda x: {"fills": tr("成交", "Fills"), "decisions": tr("決策", "Decisions"), "holdings": tr("持倉", "Holdings"), "completion": tr("執行狀態", "Execution status")}[x])
            frame = table_data(str(ROOT), experiment["id"], selected_case, table_name or "fills")
            if frame.empty:
                st.info(tr("此方案沒有保存這類明細。", "No saved records of this type for this variant."))
            else:
                st.caption(tr(f"{focus['label']} · 完整保存區間 · {len(frame):,} 筆，預覽前 1,000 筆", f"{focus['label']} · Full period · {len(frame):,} rows, previewing the first 1,000"))
                st.dataframe(frame.head(1000), hide_index=True, alt=tr("焦點方案的歷史明細資料", "Historical records for the selected variant"))
                st.download_button(tr("下載完整明細 CSV", "Download all records as CSV"), frame.to_csv(index=False).encode("utf-8-sig"),
                                   f"{selected_case}-{table_name}.csv", "text/csv")
    with st.expander(tr("資料來源與解讀限制", "Data sources and limitations")):
        st.code(experiment["source"], language=None)
        for limitation in experiment.get("limitations", []):
            st.markdown(f"- {limitation}")
    st.button(tr("整理這份實驗", "Edit experiment notes"), icon=":material/edit_note:", on_click=go_to,
              args=("實驗整理", experiment["id"]))


def show_library(entries, store, selected):
    st.caption(tr("把結果、觀察與下一步放在一起。收藏與筆記自動與原始實驗分開保存。", "Record results, observations, and next steps. Favorites and notes are saved separately from the original experiment."))
    annotations = store.get_annotations()
    a, b, c = st.columns([3, 2, 1], vertical_alignment="bottom")
    query = a.text_input(tr("搜尋實驗、標籤或筆記", "Search experiments, tags, or notes"), placeholder=tr("搜尋 v0.4、因子、風控…", "Search v0.4, factors, risk…"), key="library_search").strip().casefold()
    status = b.selectbox(tr("篩選狀態", "Filter by status"), ["全部", *ANNOTATION_STATUSES], key="library_status", format_func=option_label)
    only_favorites = c.checkbox(tr("只看收藏", "Favorites only"), key="library_favorite")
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
    st.caption(tr(f"顯示 {len(filtered)} / {len(entries)} 份實驗", f"Showing {len(filtered)} of {len(entries)} experiments"))
    if filtered:
        rows = [{tr("收藏", "Favorite"): annotations.get(e["id"], {}).get("favorite", False), tr("實驗", "Experiment"): e["label"],
                 tr("類型", "Type"): e["kind"], tr("方案數", "Variants"): e["case_count"],
                 tr("狀態", "Status"): option_label(annotations.get(e["id"], {}).get("status", "未整理")),
                 tr("標籤", "Tags"): ", ".join(annotations.get(e["id"], {}).get("tags", [])),
                 tr("資料結束", "Data through"): e.get("end") or "—"} for e in filtered]
        st.dataframe(pd.DataFrame(rows), hide_index=True, alt=tr("實驗收藏、標籤與整理狀態清單", "Experiment favorites, tags, and research status"))
        ids = [e["id"] for e in filtered]
        labels = {e["id"]: e["label"] for e in filtered}
        editing = st.selectbox(tr("選擇要整理的實驗", "Choose an experiment to edit"), ids, index=ids.index(selected) if selected in ids else 0,
                               format_func=lambda x: labels[x], key="library_editing")
        with st.container(border=True):
            st.subheader(labels[editing], anchor=False)
            annotation_form(store, editing)
        a, b = st.columns(2)
        a.button(tr("開啟圖表", "Open charts"), icon=":material/monitoring:", on_click=go_to, args=("總覽與圖表", editing))
        b.button(tr("與 Agent 討論", "Discuss with the agent"), icon=":material/chat_bubble:", on_click=go_to, args=("Agent 對話", editing))
    else:
        st.info(tr("沒有符合條件的實驗，試試移除篩選條件。", "No matching experiments. Try removing a filter."))
    st.download_button(tr("匯出全部研究筆記", "Export all research notes"), json.dumps(store.get_annotations(), ensure_ascii=False, indent=2),
                       "early-winter-notes.json", "application/json", icon=":material/download:")


def save_reply(store, message):
    try:
        target = json.loads(message.get("context") or "{}").get("experiment_id")
    except (ValueError, TypeError):
        target = None
    if not target:
        st.info(tr("這則回覆未附實驗，請使用匯出對話保存。", "This reply has no attached experiment. Export the conversation to save it."))
        return
    saved = store.get_annotation(target)
    note = saved["note"] + "\n\n---\nAgent 研究筆記（待驗證）\n" + message["content"]
    try:
        store.save_annotation(target, saved["favorite"], saved["tags"], saved["status"], note.strip())
        st.success(tr("已加入當時附上的實驗筆記。", "Added to the attached experiment’s notes."))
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
    history = st.sidebar.expander(tr("對話紀錄", "Chat history"), expanded=True, icon=":material/forum:")
    chat_id = history.selectbox(tr("選擇對話", "Choose a conversation"), ["new", *chat_map], key="chat_selection", persist_state="session",
                                format_func=lambda x: tr("新對話", "New chat") if x == "new" else chat_map[x]["title"],
                                label_visibility="collapsed")
    history.button(tr("新對話", "New chat"), icon=":material/add:", on_click=new_chat, width="stretch")
    if error_message := st.session_state.pop("chat_error", None):
        st.error(error_message)
    if tracking_receipt := st.session_state.pop("chat_tracking_receipt", None):
        st.info(tracking_receipt)
    saved_messages = store.get_messages(chat_id) if chat_id != "new" else []
    messages = resolve_messages(knowledge, saved_messages)
    if chat_id != "new":
        with history.popover(tr("名稱與匯出", "Rename or export"), icon=":material/more_horiz:", width="stretch"):
            with st.form("rename-chat"):
                title = st.text_input(tr("對話名稱", "Conversation name"), chat_map[chat_id]["title"], max_chars=200)
                if st.form_submit_button(tr("更新名稱", "Update name")) and title.strip():
                    store.rename_chat(chat_id, title.strip())
                    st.rerun()
            transcript = "\n\n".join(f"## {'你' if m['role'] == 'user' else 'Agent'}\n\n{m['content']}" for m in messages)
            st.download_button(tr("匯出對話 Markdown", "Export conversation as Markdown"), transcript, "early-winter-chat.md", "text/markdown")
    composer_tools = st.bottom.container(horizontal=True, vertical_alignment="center",
                                         gap="small", key="ew-chat-tools")
    attachments = composer_tools.popover(tr("附加資料", "Attachments"), icon=":material/library_books:")
    from early_winter.workbench.chat_task_bridge import remember_scope, render_task_links
    remember_scope(chat_id, saved_messages, weekly_report_id=st.session_state.get("weekly_chat_report") if chat_id == "new" else None)
    render_task_links(knowledge, chat_id, composer_tools)
    from early_winter.workbench.weekly_bridge import render_weekly_chat
    if render_weekly_chat(store, chat_id, provider_id, model, api_key, ready, attachments=attachments):
        return
    research_options = composer_tools.popover(tr("研究選項", "Research options"), icon=":material/tune:")
    with research_options:
        news_enabled = st.toggle(tr("需要時查詢金融新聞", "Look up financial news when needed"), value=True, key="chat_financial_news_enabled",
            help=tr("當問題需要近期金融事實時，由目前模型決定是否查詢 Yahoo Finance、已保存新聞與已配置搜尋。每輪最多一次查詢；一般對話不查詢。", "For questions that need recent financial facts, the model can search Yahoo Finance, saved news, and configured sources once per turn."))
        investment_tracking = st.toggle(tr("投資建議自動建立追蹤", "Track investment suggestions automatically"), value=True, key="chat_investment_tracking",
            help=tr("投資問題會查詢適用的行情、盈利預期、持倉與估值，保存可觀測的入場、催化及失效條件。涵蓋個股、ETF、期貨與指數；條件觸發後重新研究，不會下單。", "Investment questions can use prices, earnings estimates, holdings and valuation. Winter saves entry conditions, catalysts and invalidation criteria, and revisits the research when conditions are met. It does not place orders."))
        from early_winter.workbench.news_controls import render_news_search_credential
        with st.expander(tr("新聞搜尋連線（選填）", "News search connection (optional)"), expanded=False):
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
        picked_book = st.selectbox(tr("對話書籍", "Book for this conversation"), ["", *picker_ids], key=book_key, persist_state="session",
                              format_func=lambda value: sources[value]["title"] if value else tr("選擇要討論或學習的書籍", "Choose a book to discuss or study"))
        book_id = picked_book or next(iter(uploaded_ids), "")
        selected_sources = list(dict.fromkeys(([picked_book] if picked_book else []) + uploaded_ids))
        include_relations, as_of = True, None
        if book_id:
            with st.expander(tr("跨書籍關聯與知識時間", "Related books and knowledge cutoff")):
                additional_options = [value for value in sources if value not in selected_sources]
                extra_key = f"ew_upload_related_{chat_id}_{book_id}" if uploaded_ids else f"chat_related_sources_{book_id}"
                available_slots = max(0, MAX_SOURCES - len(selected_sources))
                if extra_key in st.session_state:
                    st.session_state[extra_key] = [value for value in st.session_state[extra_key]
                                                    if value in additional_options][:available_slots]
                if available_slots:
                    additional = st.multiselect(tr("一併參考的書籍或經驗", "Other books or sources to include"), additional_options,
                                               format_func=lambda value: sources[value]["title"],
                                               max_selections=available_slots, key=extra_key,
                                               help=tr("本次只引用所選來源；可加入其他書籍，讓 Agent 沿知識關係找到補充與反證。", "Only selected sources are cited. Add books to find supporting or conflicting evidence through their connections."))
                    selected_sources.extend(additional)
                include_relations = st.toggle(tr("沿知識關係補充相關記憶", "Include related memories"), value=True, key="chat_include_relations")
                if st.toggle(tr("限制知識可見時間", "Set a knowledge cutoff"), key="chat_limit_knowledge_time"):
                    now_local = datetime.now(timezone(timedelta(hours=8)))
                    with st.container(horizontal=True, vertical_alignment="bottom"):
                        cutoff_date = st.date_input(tr("截止日期（UTC+8）", "Cutoff date (UTC+8)"), value=now_local.date(),
                                                    min_value=datetime(1970, 1, 1).date(), key="chat_knowledge_date")
                        cutoff_time = st.time_input(tr("截止時間（UTC+8）", "Cutoff time (UTC+8)"), value=time(23, 59, 59),
                                                    step=1, key="chat_knowledge_time")
                    if cutoff_date is None or cutoff_time is None:
                        st.info(tr("請填寫完整的知識截止日期與時間。", "Enter both the knowledge cutoff date and time."))
                        return
                    as_of = datetime.combine(cutoff_date, cutoff_time,
                                             tzinfo=timezone(timedelta(hours=8))).isoformat()
                    st.caption(tr("只使用截止時間前已可見的目前版本；不還原修改前的內容。"
                               "為避免混入後來的資料，本次只傳送新問題，不附上舊對話或實驗摘要。", "Only current versions already available by the cutoff are eligible. To avoid later information, only the new question is sent."))
                st.caption(tr("相似候選不代表相互支持；已確認的關係是使用者判斷，仍須核對來源與證據。", "Similar entries may disagree. Check the sources and evidence behind each relationship."))
        book_busy = False
        if book_id:
            st.caption(tr(f"本次範圍：{len(selected_sources)} 個來源。會將相關書籍摘要、最多 8 條有效記憶與知識關係傳送至 {PROVIDERS[provider_id].label}。", f"{len(selected_sources)} sources selected. Book summaries, up to eight eligible memories and their relationships will be sent to {PROVIDERS[provider_id].label}."))
            with st.expander(tr("整本學習與進度", "Whole-book study and progress")):
                learning_job = show_learning_panel(
                    knowledge, book_id, (provider_id, model, api_key, ready), key_prefix="chat-learning",
                    blocked_reason=tr("請先關閉知識時間限制，再開始或繼續學習；仍可查看進度與停止既有任務。", "Turn off the knowledge cutoff to start or resume studying. You can still view progress or stop a running task.") if as_of else None)
                book_busy = bool(learning_job and learning_job.get("status") == "running")
            if book_busy:
                st.info(tr("本書正在更新理解，可在「整本學習與進度」查看或停止任務。", "This book is being updated. See Whole-book study and progress to check or stop the task."))
            st.caption(tr("直接輸入「幫我學習整本書」也會啟動此任務；已完成的最新理解會跳過。", "You can also type “Please study the entire book.” Up-to-date entries will be skipped."))
            st.button(tr("查看本書記憶", "View memories from this book"), key="chat-open-book", icon=":material/menu_book:",
                      on_click=navigate_knowledge, args=("記憶追溯",),
                      kwargs={"ew_memory_book_id": book_id, "ew_memory_id": None})
        else:
            st.info(tr("選擇一本書後，對話就能引用它的記憶與 Agent 理解。整本學習會逐條保存結果，並在最後更新摘要。", "Choose a book to cite its memories and the agent’s notes. Whole-book study saves each result and then updates the summary."))
        from early_winter.workbench.retrieval_preview import render_retrieval_preview
        from early_winter.workbench.rag_controls import retrieval_choice
        retrieval_mode = retrieval_choice("chat_retrieval_mode")
        render_retrieval_preview(knowledge, selected_sources, include_relations=include_relations, as_of=as_of,
                                 retrieval_mode=retrieval_mode)
        attach = st.toggle(tr("附上目前實驗資料", "Attach the current experiment"), value=bool(experiment) and not uploaded_ids,
                           key=f"ew_file_experiment_{chat_id}" if uploaded_ids else "attach_context",
                           disabled=experiment is None or as_of is not None) and as_of is None
        context = ""
        if attach and experiment:
            cases = {c["id"]: c for c in experiment["cases"]}
            default_cases = [c for c in ("primary", "initial-h006", "fixed_half", "baseline") if c in cases]
            if not default_cases:
                default_cases = list(cases)[:3]
            selected = st.multiselect(tr("附上的方案", "Attached variants"), list(cases), default=default_cases,
                                      format_func=lambda x: cases[x]["label"], key=f"context-cases-{experiment['id']}")
            context = data.build_context(ROOT, experiment["id"], selected, max_chars=11000 if book_id else 18000)
            st.caption(tr(f"實驗來源：{experiment['label']} · 送出時會一併傳送以下摘要至 {PROVIDERS[provider_id].label}。", f"Experiment: {experiment['label']} · The summary below will be sent to {PROVIDERS[provider_id].label}."))
            with st.expander(tr("預覽將傳送的實驗摘要", "Preview experiment summary")):
                st.json(json.loads(context), expanded=False)
        elif not book_id:
            st.caption(tr(f"送出時僅傳送近期非書籍對話至 {PROVIDERS[provider_id].label}；尚未附上書籍或新的實驗摘要。", f"Only recent conversation history unrelated to books will be sent to {PROVIDERS[provider_id].label}. No book or new experiment summary is attached."))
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
        scope.append(sources[book_id]["title"] + (tr(f" 等 {len(selected_sources)} 份來源", f" and other sources ({len(selected_sources)} total)") if len(selected_sources) > 1 else ""))
    if attach and experiment:
        scope.append(experiment["label"])
    if as_of:
        scope.append(tr(f"截至 {as_of}", f"As of {as_of}"))
    if scope:
        st.caption(tr("已附上　", "Attached: ") + " · ".join(scope))
    if book_busy:
        st.info(tr("書籍學習進行中，可在「附加資料 → 整本學習與進度」查看或停止。", "Book study in progress. Open Attachments → Whole-book study and progress to view or stop it."))
    if not ready:
        st.info(tr("請在「設定 → AI 與研究」選擇模型並填入 API Key。", "Choose a model and enter an API key in Settings → AI & research."))
    composer_tools.caption(f"{PROVIDERS[provider_id].label} · {model}")
    for message in messages:
        with st.chat_message(message["role"], avatar=":material/ac_unit:" if message["role"] == "assistant" else None):
            st.markdown(message["content"])
            if message["role"] == "assistant":
                st.caption((tr("本機證據檢查", "Local evidence check") if message.get("book_metadata", {}).get("generation_mode") == "local_insufficient_evidence"
                            else tr("本機任務通知", "Local task notification")) if message["provider"] == "local" else f"{message['provider']} · {message['model']}")
                if message.get("book_message"):
                    if message.get("managed_status") == "ready":
                        from early_winter.workbench.rag_controls import retrieval_receipt
                        with st.popover(tr("查看引用與研究資料", "View citations and research data"), icon=":material/library_books:"):
                            retrieval_receipt(message.get("book_metadata", {}))
                            from early_winter.workbench.rag_controls import evidence_receipt
                            evidence_receipt(message.get("book_metadata", {}).get("evidence_assessment"),
                                             message.get("book_metadata", {}).get("answer_validation"))
                            ids = message.get("book_metadata", {}).get("memory_ids", [])
                            if ids:
                                with st.expander(tr("本次回答收到的記憶來源", "Memories used for this answer")):
                                    for memory_id in ids:
                                        st.button(tr(f"查看記憶 #{memory_id}", f"View memory #{memory_id}"), key=f"chat-source-{message['id']}-{memory_id}",
                                                  on_click=navigate_knowledge, args=("記憶追溯",),
                                                  kwargs={"ew_memory_id": memory_id})
                            st.caption(tr("回答連結到當時的書籍版本；來源修改或移除後，舊內容不再用於後續對話。", "This reply links to the book version available at the time. Later conversations use the current sources."))
                elif message["provider"] != "local":
                    from early_winter.workbench.chat_market_drafts import render_save_chat_draft
                    with st.container(horizontal=True, vertical_alignment="center"):
                        receipt = context_metadata(message)
                        if receipt.get("experiment_id") or receipt.get("chat_news_sources"):
                            with st.popover(tr("本次回答的資料", "Data for this reply"), icon=":material/source:"):
                                if receipt.get("experiment_id"):
                                    st.text(str(receipt.get("label") or receipt["experiment_id"]))
                                    st.caption("、".join(str(case.get("label") or case["id"]) for case in receipt.get("cases", [])))
                                for source in receipt.get("chat_news_sources", []):
                                    st.text(str(source.get("title") or source.get("source_id") or tr("新聞來源", "News source")))
                                    st.caption(tr("原文發布 ", "Published ") + str(source.get("original_published_at") or source.get("published_at") or tr("未確認", "Unconfirmed"))
                                               + tr(" · 取得 ", " · Retrieved ") + str(source.get("retrieved_at") or source.get("available_at") or tr("未確認", "Unconfirmed")))
                                    if source.get("url"):
                                        st.text(source["url"])
                        render_save_chat_draft(chat_id, message, store=store)
                        if st.button(tr("存為研究筆記", "Save as a research note"), key=f"save-reply-{message['id']}", icon=":material/note_add:"):
                            save_reply(store, message)
    suggestion = None
    consent_epoch = st.session_state.get("winter_chat_consent_epoch", 0)
    if ready and not book_busy:
        ready = st.checkbox(tr("允許本次對話請求使用付費模型", "Allow paid model calls for this message"),
                            value=False, key=f"winter_chat_paid_{chat_id}_{consent_epoch}")
    if not messages:
        st.subheader(tr("從一個問題開始", "Start with a question"), anchor=False)
        with st.container(horizontal=True):
            suggestions = ([(tr("解釋本書的觀點", "Explain the book’s argument"), tr("請依本書提供的記憶與已保存理解，整理核心觀點、限制，並引用記憶編號。", "Use this book’s saved memories and notes to summarize its main argument and limitations. Cite the memory IDs.")),
                            (tr("學習整本書", "Study the entire book"), tr("請幫我學習整本書的所有待更新記憶。", "Please learn all remaining memories for this book."))]
                           if book_id else [(tr("比較策略取捨", "Compare strategy trade-offs"), tr("請比較附上各方案的收益、回撤與 Sharpe，指出取捨及不能推論的部分。", "Compare returns, drawdowns and Sharpe ratios for the attached variants. Explain their trade-offs and the limits of the evidence.")),
                                             (tr("找出驗證缺口", "Find gaps in validation"), tr("根據這份實驗，哪些結論已被支持，哪些仍缺乏獨立驗證？", "Which conclusions does this experiment support, and which still need independent validation?")),
                                             (tr("整理下一步", "Plan next steps"), tr("把這份實驗整理成觀察、待驗證假設與三個具體的下一步研究。", "Summarize this experiment as observations, hypotheses to test, and three concrete next steps."))])
            if not book_id and not (attach and experiment):
                suggestions = [(tr("研究一則市場消息", "Research a market story"), tr("如何判斷一則市場消息是否改變原有的投資假設？", "How can I tell whether a market news story changes my investment hypothesis?")),
                               (tr("規劃研究問題", "Plan a research question"), tr("幫我把一個投資想法整理為研究問題、比較基準與待核查證據。", "Help me turn an investment idea into a research question, a benchmark and a list of evidence to check."))]
            for label, question in suggestions:
                if st.button(label, disabled=not ready or book_busy):
                    suggestion = question
    prompt = document_input(store, knowledge, chat_id, selected_sources, uploaded_ids=uploaded_ids, ready=ready,
                            busy=book_busy, as_of=as_of)
    prompt = prompt or suggestion
    retry = False
    if messages and messages[-1]["role"] == "user" and messages[-1].get("managed_status", "ready") == "ready":
        st.caption(tr("上一則問題尚未取得回覆。重新送出會產生新的 API 請求。", "The last question has no reply. Retrying creates a new API request."))
        retry = st.button(tr("重新送出上一則問題", "Resend last question"), disabled=not ready or book_busy, key="retry_chat")
    if not (prompt or retry) or not ready or book_busy:
        return
    st.session_state["winter_chat_consent_epoch"] = consent_epoch + 1
    question = prompt or messages[-1]["content"]
    if is_book_learning_request(question):
        if as_of is not None:
            st.warning(tr("學習會產生目前的新理解。請先關閉知識時間限制，再啟動整本學習。", "Studying creates new notes. Turn off the knowledge cutoff before starting whole-book study."))
            return
        target = book_id or (next(iter(sources)) if len(sources) == 1 else None)
        if not target:
            st.warning(tr("請先在「對話書籍」選擇要學習的書，再送出整本學習要求。", "Choose the book first, then send the study request."))
            return
        try:
            current = book_learning.get_learning(knowledge, target)
            if current and current["status"] == "running":
                job = current
            elif current and current["status"] in {"paused", "failed", "interrupted", "cancelled"}:
                job = book_learning.resume_learning(knowledge, current["job_id"], provider_id, model, api_key, output_language=output_language())
            else:
                include_derived = bool(st.session_state.get(f"chat-learning-{target}-include-derived", False))
                job = book_learning.start_learning(knowledge, target, provider_id, model, api_key,
                                                   include_derived=include_derived, output_language=output_language())
            if chat_id == "new":
                chat_id = store.create_chat(tr("書籍學習", "Book study"), "")
            event = json.dumps({"book_learning_job": job["job_id"], "source_ids": [target]})
            scope = tr("原文、使用者補充與衍生研究記憶", "source text, user additions, and derived research memories") if job.get("include_derived") else tr("原文與使用者補充記憶", "source text and user additions")
            store.add_message(chat_id, "user", tr(f"請學習所選書籍的全部待更新{scope}。", f"Please study all pending memories for this book from the {scope}."), context=event)
            receipt = (tr("整本學習任務已完成，請查看上方進度與書籍摘要。", "Book study complete. See the progress panel and book summary above.") if job["status"] == "complete" else
                       tr(f"已建立或接續整本學習任務，範圍是本書的{scope}。系統會逐條保存理解，跳過已完成項目，再更新書籍摘要。上方可以查看進度、停止與繼續；這則通知不代表已學完。", f"Book study started or resumed for the {scope}. Completed items are skipped. You can view progress, stop, or resume above."))
            store.add_message(chat_id, "assistant", receipt, "local", "", event)
            st.session_state["next_chat"] = chat_id
            st.session_state["ew_chat_next_book"] = target
            st.rerun()
        except (ChatError, ValueError, OSError, sqlite3.Error):
            st.error(tr("整本學習尚未啟動或繼續，請查看上方任務狀態、剩餘請求額度與 AI 連線設定。", "Book study could not start or resume. Check the task status, remaining request budget, and AI connection."))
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
            chat_id = store.create_chat(tr("書籍對話", "Book conversation") if book_id else question[:70], experiment["id"] if attach and experiment else "")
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
            raise ChatError(tr("上一則問題的書籍來源已變更或尚未選取，請重新選書並提問。", "The previous question’s sources changed or are no longer selected. Choose the book and ask again."))
        elif as_of is not None:
            request_messages.append({"role": "user", "content": question})
        with st.spinner(tr(f"{PROVIDERS[provider_id].label} 正在閱讀所選資料並回覆…", f"{PROVIDERS[provider_id].label} is reading the selected material…")):
            from early_winter.workbench.chat_news import complete_chat_with_news, needs_financial_news
            from early_winter.workbench.investment_tracking import investment_question
            track_current = investment_tracking and as_of is None and investment_question(question)
            if (news_enabled and needs_financial_news(question)) or track_current:
                from early_winter_news import news_store
                response = complete_chat_with_news(provider_id, model, api_key, request_messages, packed,
                    images=images, as_of=as_of, news_db_path=news_store.DEFAULT_DB_PATH,
                    search_api_key=news_search_key, finalizer=complete_chat,
                    enabled=news_enabled, investment_tracking=track_current, output_language=output_language())
            else:
                response = complete_chat(provider_id, model, api_key, request_messages, packed, output_language=output_language(),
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
                st.session_state["chat_tracking_receipt"] = registration_text(registered, output_language=output_language())
            except (ValueError, OSError, sqlite3.Error):
                st.session_state["chat_tracking_receipt"] = tr("回答已保存，但追蹤入帳未完成；本次不會顯示為已啟動追蹤。", "Reply saved. Tracking could not be registered.")
        st.session_state["next_chat"] = chat_id
        st.rerun()
    except (ChatError, ValueError) as error:
        if isinstance(error, ChatError):
            st.session_state.pop("ai_verified_connection", None)
        st.session_state["next_chat"] = chat_id
        st.session_state["chat_error"] = (str(error) if isinstance(error, ChatError) else
                                           tr("書籍或理解已更新，這次回答未保存。請以最新記憶重新提問。", "The source or its notes changed. This answer was not saved. Refresh the memories and ask again."))
        st.rerun()


def render_experiment_picker():
    if not by_id:
        st.info(tr("目前沒有已保存的實驗。", "No saved experiments yet."))
        return
    selected = st.selectbox(tr("目前實驗", "Current experiment"), list(by_id), format_func=lambda value: by_id[value]["label"],
                            key="experiment", persist_state="session")
    st.caption(tr(f"{len(entries)} 份實驗 · {by_id[selected]['case_count']} 個方案", f"{len(entries)} experiments · {by_id[selected]['case_count']} variants in this experiment"))
    if st.button(tr("重新整理資料", "Refresh data"), icon=":material/refresh:"):
        for cached in (catalog, experiment_data, curve_data, table_data, trace_catalog):
            cached.clear()
        st.rerun()


def open_backtest():
    st.session_state.update(workspace="NDx 本機研究", ndx_strategy_view="研究流程", ndx_operation="backtest")


def open_assistant(route):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="A5", winter_agent_route=route,
                            winter_edition="", winter_redraft_report=False)

def open_department_opportunities():
    st.session_state.update(workspace="板塊機會", sector_from_deep_research=True)


def open_analysis_task(conversation_id):
    st.query_params["conversation"] = conversation_id
    open_assistant("a1")


def show_analysis_tasks():
    from winter_agents.chat_ui import STATE, _api, _label
    from winter_agents.result_sources_ui import show_department_sources

    with st.expander(tr("最近的研究任務", "Recent research tasks"), expanded=True, on_change="rerun") as panel:
        if not panel.open:
            return
        try:
            tasks = _api("/api/v1/departments/analysis/tasks")
        except (OSError, ValueError):
            st.info(tr("暫時無法連接本機任務紀錄。", "Local task history is currently unavailable."))
            return
        if not tasks:
            st.caption(tr("尚未有投資分析任務。", "No investment analysis tasks yet."))
            return
        choices = {item["id"]: item for item in tasks}
        task_id = st.selectbox(tr("選擇研究任務", "Select a research task"), list(choices),
                               format_func=lambda k: choices[k]["question"] + " · " + _label(STATE, choices[k]["status"]),
                               key="analysis_task_pick")
        if choices[task_id]["status"] == "completed":
            job = _api("/api/v1/jobs/" + task_id)
            if isinstance(job, dict):
                show_department_sources((job.get("result") or {}).get("a1") or {}, "analysis-" + task_id)
        st.button(tr("回到這項任務的對話", "Open the original conversation"), key="analysis_task_open",
                  on_click=open_analysis_task, args=(choices[task_id]["conversation_id"],))


st.session_state.setdefault("workspace", HOME if st.query_params.get("conversation") else DASHBOARD)
from winter_agents.department_ui import restore_strategy_page
linked_view = st.query_params.get("view")
if linked_view in MAIN_VIEWS and st.session_state.get("winter_main_view") != linked_view:
    st.session_state.update(workspace=MAIN_VIEWS[linked_view], winter_main_view=linked_view)
elif linked_view not in MAIN_VIEWS:
    st.session_state.pop("winter_main_view", None)
long_views = {"long-risk-review": "長期風控複核", "long-factor-research": "長期因子比較", "strategy-idea": "中文策略草稿"}
from winter_agents import vibe_department_pages
long_views.update({"paper-risk": "策略審批", "portfolio-research-risk": "研究報告與組合風險",
                   "paper-authorization": "策略執行", "local-paper-ledger": "本機模擬帳本", "futu-paper": "行情與執行"})
long_views.update({values[0]: name for name, values in vibe_department_pages.PAGES.items()})
long_views.update({"news-signal-replay": "新聞收集部", "news-intent-history": "新聞收集部",
                   "daily-news-events": "新聞收集部"})
if linked_view in long_views and st.session_state.get("winter_long_link") != linked_view:
    st.session_state.update(workspace=long_views[linked_view], winter_long_link=linked_view)
    if linked_view == "news-signal-replay":
        st.session_state["news_department_section"] = "replay"
    elif linked_view == "news-intent-history":
        st.session_state["news_department_section"] = "intents"
    elif linked_view == "daily-news-events":
        st.session_state["news_department_section"] = "events"
    elif linked_view == "futu-paper":
        st.session_state["futu_workspace"] = "account"
elif linked_view not in long_views:
    st.session_state.pop("winter_long_link", None)
if linked_view == "strategy-comparison" and not st.session_state.get("winter_opened_comparison_link"):
    st.session_state.update(workspace="策略比較", winter_opened_comparison_link=True)
elif linked_view != "strategy-comparison":
    st.session_state.pop("winter_opened_comparison_link", None)
if linked_view in ("paper-strategy","paper-demo") and st.session_state.get("winter_paper_link")!=linked_view:
    if linked_view=="paper-strategy":
        st.session_state.update(workspace="模擬策略提案")
    else:
        st.session_state.update(workspace="歷史示範")
    st.session_state["winter_paper_link"]=linked_view
elif linked_view not in ("paper-strategy","paper-demo"):
    st.session_state.pop("winter_paper_link",None)
if linked_view == "vibe-trading" and not st.session_state.get("winter_opened_vibe_link"):
    st.session_state.update(workspace="Vibe-Trading", winter_opened_vibe_link=True)
elif linked_view != "vibe-trading":
    st.session_state.pop("winter_opened_vibe_link", None)
if linked_view == "qlib-scenarios" and st.session_state.get("winter_opened_scenarios_link") != (st.query_params.get("comparison") or True):
    st.session_state.update(workspace="Qlib 分段與成本比較", winter_opened_scenarios_link=st.query_params.get("comparison") or True)
elif linked_view != "qlib-scenarios":
    st.session_state.pop("winter_opened_scenarios_link", None)
if linked_view == "weekly" and st.session_state.get("winter_open_view") != linked_view:
    st.session_state.update(workspace="每週市場研報", winter_open_view=linked_view)
elif linked_view != "weekly":
    st.session_state.pop("winter_open_view", None)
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
restore_strategy_page(st.session_state)
if st.session_state["workspace"] == "策略審批":
    old_risk = st.session_state.pop("vp_risk_view", None)
    if old_risk == "research" or st.session_state.get("review_report_id"):
        st.session_state["workspace"] = "研究報告與組合風險"
if st.session_state["workspace"] == "策略執行":
    old_execution = st.session_state.pop("vp_execution_view", None)
    if old_execution == "demo":
        st.session_state["workspace"] = "歷史示範"
    elif old_execution == "legacy":
        st.session_state.update(workspace="行情與執行", futu_workspace="executor")
    elif old_execution == "paper" and (candidate := st.session_state.get("vp_target_candidate") or
                                        st.session_state.get("vp_candidate_execution")):
        from winter_agents import vibe_paper_desk
        try:
            record = next((row for row in vibe_paper_desk.records() if row["id"] == candidate), None)
        except (ValueError, OSError, sqlite3.Error):
            record = None
        st.session_state["vp_target_candidate"] = candidate
        if record and record["state"] in ("proposed", "blocked"):
            st.session_state["workspace"] = "策略審批"
        elif record and record["state"] in ("active", "paused", "stopped", "completed"):
            st.session_state["workspace"] = "本機模擬帳本"
if st.session_state["workspace"] == "行情與執行":
    st.session_state.update(workspace="模擬執行部", sim_venue="Futu")
if (st.session_state.get("workspace") == "Agent 對話"
        and st.session_state.get("agent_conversation_mode") == "研究任務"
        and st.session_state.pop("ew_deep_kind", None) == "投資研判"):
    open_department_opportunities()
if st.session_state["workspace"] != "板塊機會":
    st.session_state.pop("sector_from_deep_research", None)
if st.session_state["workspace"] != "研究報告與組合風險":
    st.session_state.pop("vp_return_to_risk", None)
if (handoff_page := st.session_state.get("department_handoff_page")) and st.session_state["workspace"] != handoff_page:
    st.session_state.pop("department_handoff_page", None)
    st.session_state.pop("department_requested_version", None)
if st.session_state.get("workspace") not in LOCATIONS and st.session_state["workspace"] not in MAIN_VIEWS.values():
    st.session_state["workspace"] = DASHBOARD
if st.session_state.get("library_view") not in ("實驗筆記", "策略"):
    st.session_state["library_view"] = "實驗筆記"
st.session_state.setdefault("chat_book_id", "")
st.session_state.setdefault("ai_provider", os.environ.get("LLM_PROVIDER", "deepseek").strip().lower())
if st.session_state["ai_provider"] not in PROVIDERS:
    st.session_state["ai_provider"] = "deepseek"
if next_chat := st.session_state.pop("next_chat", None):
    st.session_state["chat_selection"] = next_chat

page = st.session_state["workspace"]
section_name, _ = LOCATIONS.get(page, (page, ""))
with st.sidebar:
    sidebar_brand()
    with st.container(key="winter-departments", gap="small"):
        render_main_navigation(page)
        if page in LOCATIONS and page != HOME and section_name not in ("知識庫", "設定"):
            with st.expander(tr("部門工作區", "Department workspaces")):
                render_sidebar_navigation(page, departments=True)

section, _, description = PAGE_NOTES.get(page, (navigation_label(page), page, ""))
if page in vibe_department_pages.PAGES:
    section, description = navigation_label(page), ""
with page_title_slot:
    if page in DEPARTMENT_TITLES:
        st.title(tr(*DEPARTMENT_TITLES[page]), anchor=False)
    elif page == DASHBOARD:
        st.title(tr("CEO 儀表板", "CEO Dashboard"), anchor=False)
    elif page in (HOME, AUTO_RUN, RESULTS, SETTINGS):
        titles = {HOME:tr("助手", "Assistant"), AUTO_RUN:tr("自動運行", "Automatic mode"),
                  RESULTS:tr("研究成果", "Research results"), SETTINGS:tr("設定", "Settings")}
        st.title(titles[page], anchor=False)
    elif page == "策略審批":
        st.title(navigation_label(section_name), anchor=False)
    else:
        page_header(navigation_label(section_name), section, description)
if page == DASHBOARD:
    from winter_agents.ceo_dashboard import show_dashboard
    show_dashboard(today)
    st.stop()
if page in LOCATIONS and page != HOME:
    render_section_navigation(page, departments=True)
from winter_agents.vibe_decay_watch_ui import watch_tick
watch_tick()
experiment_pages = ("總覽與圖表", "實驗整理", "回撤反查")
needs_experiment = page in experiment_pages or (page == HOME and st.session_state.get("agent_conversation_mode") == "對話")
entries = catalog(str(ROOT)) if needs_experiment else []
by_id = {entry["id"]: entry for entry in entries}
identifier = st.session_state.get("experiment") if by_id else None
if by_id and identifier not in by_id:
    identifier = next(iter(by_id))
    st.session_state["experiment"] = identifier
if page in ("總覽與圖表", "實驗整理", "回撤反查"):
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.popover(tr("目前研究", "Current research"), icon=":material/query_stats:"):
            render_experiment_picker()
        st.button(tr("執行回測", "Run backtest"), on_click=open_backtest, icon=":material/play_arrow:")

provider_id, model, effective_key, model_valid, verified = connection_values()
from winter_agents.macro_connection_ui import sync_connection
sync_connection()
workspace_state = dict(experiment_count=len(entries), has_key=bool(effective_key),
                       verified=verified, model_valid=model_valid)
try:
    if page in ("實時新聞", "投資分析", "策略版本"):
        from early_winter.workbench.document_search_ui import show_pdf_search
        show_pdf_search(KNOWLEDGE_DB_PATH, scope=page)
    if page in DEPARTMENT_TITLES:
        from winter_agents.department_pages import show_department_home
        show_department_home(page)
    elif page == AUTO_RUN:
        from winter_agents.auto_run_ui import show_auto_run
        show_auto_run()
    elif page == RESULTS:
        from winter_agents.results_ui import show_results
        show_results()
    elif page == SETTINGS:
        from winter_agents.workbench_settings_ui import show_settings
        show_settings(ROOT, KNOWLEDGE_DB_PATH, provider_id, model, effective_key, bool(effective_key) and model_valid)
        if st.session_state.get("winter_settings_category") == "model":
            from winter_agents.sol_news_ui import render as show_news_comparison
            show_news_comparison()
    elif page in vibe_department_pages.PAGES:
        vibe_department_pages.render(page)
    elif page == "AI 與研究":
        from winter_agents.macro_agent_ui import show_settings_connection
        render_research_settings(connection_status=show_settings_connection)
    elif page in ("策略待辦", "模擬策略提案", "Vibe 因子研究", "Qlib 分段與成本比較"):
        from winter_agents.department_ui import show_department
        show_department(page)
    elif page == "每週排程":
        from early_winter.workbench.weekly_ui import render_weekly_schedule
        render_weekly_schedule()
    elif page == "投資分析":
        from early_winter.analyst_roster import ANALYST_PROFILES
        from winter_agents.vibe_daily_ui import daily_entry
        show_analysis_tasks()
        daily_entry("analysis")
        if st.toggle(tr("查看個股與 ETF 研究", "Show stock and ETF research"), key="a1_stock_etf_research"):
            from winter_agents.news_signal_replay_ui import show_managed_research
            show_managed_research()
        st.button(tr("分析直接及 ETF 間接持股","Review direct and ETF holdings"),
                  on_click=lambda: st.session_state.update(workspace="直接與間接持股"),key="a1_portfolio_exposure")
        with st.container(horizontal=True):
            st.button(tr("向投資分析部提問", "Ask the investment analysis department"), icon=":material/chat:",
                      type="primary", on_click=open_assistant, args=("a1",))
            st.button(tr("查看已保存的報告", "Read saved reports"), icon=":material/library_books:",
                      on_click=go_to, args=("報告展示",))
        st.subheader(tr(f"人物分析師（{len(ANALYST_PROFILES)} 位）", f"Analyst personas ({len(ANALYST_PROFILES)})"))
        st.write(" · ".join(profile["name"] for profile in ANALYST_PROFILES.values()))
        from winter_agents.vibe_review_ui import show_review
        show_review(risk=False)
    elif page == "策略審批":
        from winter_agents.department_ui import show_linked_version
        from winter_agents.vibe_paper_ui import show_desk
        if not show_linked_version(page):
            show_desk(department="risk", section="review")
    elif page == "研究報告與組合風險":
        from winter_agents.vibe_review_ui import show_review
        show_review(risk=True)
    elif page == "本機模擬帳本":
        from winter_agents.vibe_paper_ui import show_desk
        show_desk(department="execution", section="ledger")
    elif page == "歷史示範":
        from winter_agents.vibe_paper_ui import show_demo
        show_demo()
    elif page == "長期風控複核":
        from winter_agents.long_research_ui import show_risk
        show_risk()
    elif page == "長期因子比較":
        from winter_agents.long_research_ui import show_factors
        show_factors()
    elif page == "中文策略草稿":
        from winter_agents.strategy_idea_ui import show_ideas
        show_ideas()
    elif page == "策略比較":
        from winter_agents.strategy_comparison_ui import show_comparison
        show_comparison()
    elif page in ("策略版本", "策略執行"):
        from winter_agents.department_ui import show_department
        show_department(page)
    elif page == "每日簡報":
        from winter_agents.vibe_daily_ui import show_daily
        show_daily(department="news")
    elif page in NEWS_PAGES:
        gateway = os.environ.get("WINTER_COMMANDER_URL", "http://127.0.0.1:8766")
        if page == "板塊機會" and st.session_state.get("sector_from_deep_research"):
            st.button(tr("返回助手的深度研究", "Return to assistant research"), icon=":material/arrow_back:",
                      on_click=go_to, args=("Agent 對話",))
        if page == "實時新聞":
            st.button(tr("請經理查找原始新聞", "Ask the manager to find original sources"), icon=":material/search:",
                      on_click=open_assistant, args=("news",))
            st.link_button(tr("新聞事件與研究交接", "Open news events and research handoffs"), gateway + "/news", icon=":material/news:")
        if page == "報告展示":
            st.link_button(tr("開啟已遷移的研報與原文", "Open archived reports and source documents"), gateway + "/archive", icon=":material/library_books:")
        if page == "研究報告":
            from early_winter_news.report_gallery_ui import show_report
            selected_report = st.session_state.get("research_active_report")
            st.button(tr("返回研報庫", "Return to report library"), icon=":material/arrow_back:",
                      on_click=show_report if selected_report else go_to,
                      args=(selected_report or "報告展示",))
        if page == "新聞來源":
            show_data_connections()
        render_news(page, provider_id, model, effective_key, bool(effective_key) and model_valid)
    elif page in BROKER_PAGES:
        render_broker(page, ROOT, department_view=True)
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
        from winter_agents.auto_run_ui import launch_control
        experiment = None
        if identifier is not None and not by_id[identifier].get("errors"):
            try:
                experiment = experiment_data(str(ROOT), identifier)
            except data.ArtifactError:
                pass
        st.session_state.setdefault("agent_conversation_mode", "A5")
        with st.container(key="winter-chat-tools", horizontal=True, gap="small", vertical_alignment="center",
                          horizontal_alignment="distribute"):
            conversation_mode = st.segmented_control(tr("使用方式", "Chat mode"), ["A5", "對話", "研究任務"],
                key="agent_conversation_mode", required=True, persist_state="session", label_visibility="collapsed",
                format_func={"A5":tr("助手對話", "Assistant"), "對話": tr("文件與快速對話", "Quick chat"), "研究任務": tr("深度研究", "Research")}.get)
            with st.container(horizontal=True, gap="xsmall", width="content", key="winter-chat-actions"):
                assignment = st.container(width="content") if conversation_mode == "A5" else None
                with st.popover(tr("自動運行", "Schedule"), icon=":material/autoplay:"):
                    st.button(tr("查看運行狀態", "View status"), key="winter_auto_status", width="stretch",
                              on_click=navigate_main, args=(AUTO_RUN,), icon=":material/monitor_heart:")
                    st.caption(tr("在同一頁啟動新聞整理與所有交易員，並核對授權及限額。",
                                  "Start news processing and all traders together and check approvals and limits."))
                    launch_control()
        if conversation_mode == "A5":
            from winter_agents.chat_ui import show_commander
            openai_key = effective_key if provider_id == "openai" and model_valid else None
            show_commander(openai_key=openai_key, research_model=model if provider_id == "openai" else None,
                           autonomous=True, attachment_store=KNOWLEDGE_DB_PATH, toolbar=assignment)
        elif conversation_mode == "研究任務":
            from early_winter.workbench.task_ui import render_research_tasks
            from early_winter_news import news_store
            st.button(tr("開啟投資分析部的「發現機會」", "Open Discover opportunities in Investment Analysis"),
                      icon=":material/arrow_forward:", on_click=open_department_opportunities)
            render_research_tasks(KnowledgeStore(KNOWLEDGE_DB_PATH), provider_id=provider_id,
                model=model, api_key=effective_key, ready=bool(effective_key) and model_valid,
                news_db_path=news_store.DEFAULT_DB_PATH, chat_store=WorkbenchStore(DB_PATH))
        else:
            show_chat(experiment, WorkbenchStore(DB_PATH), provider_id, model, effective_key,
                      bool(effective_key) and model_valid)
    elif page == "實驗整理":
        view = st.segmented_control(tr("整理內容", "Organize"), ["實驗筆記", "策略"], key="library_view", format_func=option_label)
        if view == "策略":
            from early_winter.workbench.strategies import show_strategies
            show_strategies(ROOT, entries, KnowledgeStore(KNOWLEDGE_DB_PATH), navigate_knowledge, go_to)
        else:
            show_library(entries, WorkbenchStore(DB_PATH), identifier)
    else:
        if identifier is None:
            research_hub(go_to, **workspace_state)
            st.info(tr("請將工作台放在包含 runs/ 的 Early-winter 專案根目錄，即可查看原有實驗與討論功能。", "Place the workbench in the Early-winter project folder containing runs/ to access saved experiments and discussions."))
            st.stop()
        if by_id[identifier].get("errors"):
            st.error(tr("這份實驗資料不完整：", "Incomplete experiment data: ") + "；".join(by_id[identifier]["errors"]))
            st.stop()
        experiment = experiment_data(str(ROOT), identifier)
        store = WorkbenchStore(DB_PATH)
        if page == "總覽與圖表":
            show_overview(experiment, store, **workspace_state)
except (data.ArtifactError, OSError, sqlite3.Error, ValueError) as error:
    st.error(tr("無法讀取所選資料或本機研究庫，請確認檔案完整且資料夾可寫入。", "Could not read the selected data or local research database. Check the files and folder permissions."))
    if isinstance(error, data.ArtifactError):
        st.caption(str(error))

