"""Workbench sections and their existing, independently addressable destinations."""
import streamlit as st

from .i18n import tr


DEPARTMENT_SECTIONS = {
    "助手": {"對話": ("Agent 對話",)},
    "新聞收集部": {
        "新聞與公告": ("實時新聞", "研究閱讀"),
        "每日簡報": ("每日簡報",),
        "資料來源": ("新聞來源",),
    },
    "投資分析部": {
        "研究任務": ("投資分析", "新聞查詢", "跨新聞研究", "研究假設", "宏觀與資金流", "公告事件研究", "跨文件複核"),
        "研報庫": ("報告展示", "每週市場研報", "圖表庫", "研報數字複核"),
        "發現機會": ("板塊機會",),
    },
    "策略開發部": {
        "策略草稿與版本": ("策略版本", "中文策略草稿", "策略待辦", "模擬策略提案"),
        "因子研究": ("Vibe 因子研究", "長期因子比較", "擴充因子資料", "因子失效監測"),
        "回測與驗證": ("Qlib 分段與成本比較", "NDx 本機研究", "樣本外驗證", "策略比較", "總覽與圖表", "實驗整理", "回撤反查", "期權情境"),
    },
    "風控部": {
        "待審提案": ("策略審批",),
        "組合風險": ("研究報告與組合風險", "組合風險與債券", "直接與間接持股"),
        "歷史複核": ("長期風控複核",),
    },
    "模擬交易執行部": {
        "待本人授權": ("策略執行",),
        "模擬帳本": ("本機模擬帳本", "行情與執行", "歷史示範"),
        "交易覆盤": ("交易日誌與影子策略", "出入金績效"),
    },
    "知識庫": {"知識": ("知識庫", "記憶追溯", "識海星圖")},
    "設定": {"設定": ("AI 與研究", "每週排程")},
}
SECTIONS = {
    "市場研究": {"研報": ("每週市場研報", "研究報告", "報告展示", "圖表庫"),
                 "新聞": ("實時新聞", "新聞查詢", "研究閱讀", "跨新聞研究"), "機會": ("板塊機會",)},
    "AI 對話": {"對話": ("Agent 對話",)},
    "策略與回測": {"策略": ("總覽與圖表", "實驗整理", "回撤反查")},
    "行情與執行": {"執行": ("行情與執行",)},
    "知識庫": DEPARTMENT_SECTIONS["知識庫"],
    "設定": {"設定": ("AI 與研究", "新聞來源", "每週排程")},
}
MAIN_SECTIONS = list(SECTIONS)[:-1]
LOCATIONS = {page: (section, group) for section, groups in SECTIONS.items()
             for group, pages in groups.items() for page in pages}
DEPARTMENT_LOCATIONS = {page: (section, group) for section, groups in DEPARTMENT_SECTIONS.items()
                        for group, pages in groups.items() for page in pages}
DEPARTMENT_LOCATIONS["研究報告"] = DEPARTMENT_LOCATIONS["報告展示"]
LABELS = {
    "板塊機會": "發現機會",
    "每週市場研報": "每週研報", "研究報告": "撰寫與編輯", "報告展示": "報告庫",
    "實時新聞": "新聞動態", "新聞查詢": "事件分析", "研究閱讀": "閱讀與搜尋",
    "總覽與圖表": "回測總覽", "實驗整理": "實驗與策略", "知識庫": "書籍與筆記",
    "新聞來源": "資料來源", "行情與執行": "Futu 模擬帳戶", "投資分析": "分析師團隊",
}
DEPARTMENT_LABELS = {**LABELS, "實時新聞": "最新消息", "研究閱讀": "搜尋新聞", "報告展示": "已保存研報"}

DASHBOARD = "營運總覽"
HOME = "Agent 對話"
AUTO_RUN = "自動運行"
RESULTS = "研究成果"
SETTINGS = "工作台設定"
DEPARTMENT_VIEWS = {
    "department-news": "新聞收集部", "department-research": "市場研究部",
    "department-strategy": "策略開發部", "department-risk": "風控部", "department-execution": "模擬執行部",
}
DEPARTMENT_TITLES = {
    "新聞收集部": ("新聞收集部", "News collection"), "市場研究部": ("市場研究部", "Market research"),
    "策略開發部": ("策略開發部", "Strategy development"), "風控部": ("風控部", "Risk control"),
    "模擬執行部": ("模擬執行部", "Paper execution"),
}
MAIN_VIEWS = {"dashboard": DASHBOARD, "assistant": HOME, "auto-run": AUTO_RUN,
              "results": RESULTS, "settings": SETTINGS, "memory": "知識庫", **DEPARTMENT_VIEWS}
MAIN_DESTINATIONS = {
    DASHBOARD: ("營運總覽", "CEO Dashboard"),
    HOME: ("助手", "Assistant"), AUTO_RUN: ("自動運行", "Automatic mode"), **DEPARTMENT_TITLES, RESULTS: ("研究成果", "Research results"),
    SETTINGS: ("設定", "Settings"), "知識庫": ("知識庫", "Knowledge library"),
}


def navigate_main(destination):
    st.session_state["workspace"] = destination
    st.query_params.pop("view", None)
    st.query_params.pop("comparison", None)
    st.query_params.pop("edition", None)
    if destination == HOME:
        st.session_state.update(agent_conversation_mode="A5", winter_agent_route="auto", winter_edition="",
                                winter_redraft_report=False)
    if destination in MAIN_VIEWS.values():
        st.query_params["view"] = next(slug for slug, page in MAIN_VIEWS.items() if page == destination)


MAIN_GROUPS = (
    (("工作區", "Workspace"), ((DASHBOARD, "space_dashboard"), (HOME, "forum"),
                             (AUTO_RUN, "autoplay"), (RESULTS, "article"))),
    (("部門", "Departments"), (("新聞收集部", "newspaper"), ("市場研究部", "query_stats"),
                             ("策略開發部", "science"), ("風控部", "shield"), ("模擬執行部", "candlestick_chart"))),
    (("資源與設定", "Resources"), (("知識庫", "local_library"), (SETTINGS, "settings"))),
)


def render_main_navigation(page):
    section = DEPARTMENT_LOCATIONS.get(page, ("", ""))[0]
    section_home = {"投資分析部": "市場研究部", "模擬交易執行部": "模擬執行部", "設定": SETTINGS}
    active = page if page in MAIN_DESTINATIONS else section_home.get(section, section)
    for i, (label, items) in enumerate(MAIN_GROUPS):
        with st.container(key=f"winter-nav-{i}", gap="xxsmall"):
            st.caption(tr(*label))
            for destination, icon in items:
                key = {SETTINGS:"ew_settings_link", "知識庫":"ew_library_link"}.get(destination, "workspace-destination-" + destination)
                st.button(tr(*MAIN_DESTINATIONS[destination]), icon=f":material/{icon}:", key=key,
                          width="stretch", type="primary" if destination == active else "tertiary",
                          on_click=navigate_main, args=(destination,))

# Navigation keys are also persisted in sessions and used by deep links.
ENGLISH = {
    "新聞與公告": "News and announcements", "每日簡報": "Daily brief",
    "最新消息": "Latest news", "搜尋新聞": "Search news", "研究任務": "Research tasks",
    "研報庫": "Report library", "已保存研報": "Saved reports",
    "策略草稿與版本": "Drafts and versions", "策略待辦": "Strategy inbox", "模擬策略提案": "Paper strategy proposals",
    "因子研究": "Factor research", "Vibe 因子研究": "Vibe factor research", "回測與驗證": "Backtests and validation",
    "Qlib 分段與成本比較": "Qlib period and cost comparisons", "待審提案": "Pending proposals",
    "組合風險": "Portfolio risk", "研究報告與組合風險": "Research and portfolio risk", "歷史複核": "Historical reviews",
    "待本人授權": "Awaiting your authorization", "模擬帳本": "Paper ledgers", "本機模擬帳本": "Local paper ledger",
    "歷史示範": "Historical demo", "交易覆盤": "Trade review",
    "研究工具":"Research tools", "研究假設":"Research hypotheses", "研報數字複核":"Report data audit",
    "宏觀與資金流":"Macro and capital flows", "公告事件研究":"Event studies", "跨文件複核":"Cross-document review",
    "樣本外驗證":"Out-of-sample validation", "因子失效監測":"Factor decay", "擴充因子資料":"Extended factor data",
    "期權情境":"Options scenarios", "組合分析":"Portfolio analysis", "組合風險與債券":"Portfolio risk and bonds",
    "直接與間接持股":"Look-through holdings", "交易分析":"Trading analysis",
    "交易日誌與影子策略":"Trade journal and shadow strategy", "出入金績效":"Cash-flow performance",
    "助手": "Assistant", "新聞收集部": "News collection", "投資分析部": "Investment analysis",
    "策略開發部": "Strategy development", "風控部": "Risk control", "模擬交易執行部": "Paper trading execution",
    "研究": "Research", "分析師團隊": "Analyst team", "策略版本": "Strategy versions", "策略比較": "Strategy comparison",
    "長期風控複核": "Long-term risk review", "長期因子比較": "Long-term factor comparison", "中文策略草稿": "Strategy ideas", "策略審批": "Strategy reviews",
    "NDx 本機研究": "Local NDx research", "策略執行": "Strategy execution", "Futu 模擬帳戶": "Futu paper account",
    "市場研究": "Market research", "AI 對話": "AI chat", "策略與回測": "Strategies & backtests",
    "行情與執行": "Markets & execution", "知識庫": "Knowledge base", "設定": "Settings",
    "研報": "Reports", "新聞": "News", "機會": "Opportunities",
    "每週研報": "Weekly reports", "撰寫與編輯": "Write & edit", "報告庫": "Report library",
    "圖表庫": "Chart library", "新聞動態": "News feed", "事件分析": "Event analysis",
    "閱讀與搜尋": "Read & search", "跨新聞研究": "Cross-story research", "發現機會": "Discover opportunities",
    "回測總覽": "Backtest overview", "實驗與策略": "Experiments & strategies", "回撤反查": "Drawdown analysis",
    "書籍與筆記": "Books & notes", "記憶追溯": "Memory sources", "識海星圖": "Knowledge map",
    "AI 與研究": "AI & research", "資料來源": "Data sources", "每週排程": "Weekly schedule",
}


def navigation_label(value):
    return tr(value, ENGLISH.get(value, value))


def _open_section(section, sections):
    st.session_state["workspace"] = next(iter(sections[section].values()))[0]
    if section == "行情與執行":
        st.session_state["ndx_view"] = "模擬盤"


def _select_section(sections):
    _open_section(st.session_state["ew_main_section"], sections)


def _select_group(groups):
    group = st.session_state["ew_market_group"]
    st.session_state["workspace"] = groups[group][0]


def _select_page():
    st.session_state["workspace"] = st.session_state["ew_leaf"]


def render_sidebar_navigation(page, *, departments=False):
    sections = DEPARTMENT_SECTIONS if departments else SECTIONS
    locations = DEPARTMENT_LOCATIONS if departments else LOCATIONS
    main = [name for name in sections if name not in ("知識庫", "設定")] if departments else MAIN_SECTIONS
    section = locations[page][0]
    selected = section if section in main else None
    st.session_state["ew_main_section"] = selected
    with st.container(key="ew-navigation"):
        labels = {name: navigation_label(name) for name in main}
        st.radio(tr("工作區", "Workspace"), main, index=None, key="ew_main_section", format_func=labels.get,
                 label_visibility="collapsed", on_change=_select_section, args=(sections,))


def render_settings_link(*, departments=False):
    sections = DEPARTMENT_SECTIONS if departments else SECTIONS
    locations = DEPARTMENT_LOCATIONS if departments else LOCATIONS
    if departments:
        st.button(navigation_label("知識庫"), key="ew_library_link", icon=":material/local_library:", width="stretch",
                  type="secondary" if locations[st.session_state["workspace"]][0] == "知識庫" else "tertiary",
                  on_click=_open_section, args=("知識庫", sections))
    st.button(navigation_label("設定"), key="ew_settings_link", icon=":material/settings:", width="stretch",
              type="secondary" if locations[st.session_state["workspace"]][0] == "設定" else "tertiary",
              on_click=_open_section, args=("設定", sections))


def render_section_navigation(page, *, departments=False):
    sections = DEPARTMENT_SECTIONS if departments else SECTIONS
    locations = DEPARTMENT_LOCATIONS if departments else LOCATIONS
    section, group = locations[page]
    groups = sections[section]
    if len(groups) > 1:
        st.session_state["ew_market_group"] = group
        st.segmented_control(tr("部門內容", "Department sections"), list(groups), key="ew_market_group", required=True,
                             format_func={name: navigation_label(name) for name in groups}.get,
                             on_change=_select_group, args=(groups,), label_visibility="collapsed")
    pages = groups[group]
    if len(pages) > 1:
        st.session_state["ew_leaf"] = "報告展示" if departments and page == "研究報告" else page
        labels = DEPARTMENT_LABELS if departments else LABELS
        options = {name: navigation_label(labels.get(name, name)) for name in pages}
        if departments and len(pages) > 5:
            st.selectbox(tr("選擇工具", "Select a tool"), list(pages), format_func=options.get,
                         key="ew_leaf", on_change=_select_page)
        else:
            st.segmented_control(tr(f"{section}工作區", f"{navigation_label(section)} pages"), list(pages),
                                 format_func=options.get, key="ew_leaf", required=True, on_change=_select_page,
                                 label_visibility="collapsed")
