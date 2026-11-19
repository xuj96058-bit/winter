"""Workbench sections and their existing, independently addressable destinations."""
import streamlit as st


SECTIONS = {
    "市場研究": {
        "研報": ("每週市場研報", "研究報告", "報告展示", "圖表庫"),
        "新聞": ("實時新聞", "新聞查詢", "研究閱讀", "跨新聞研究"),
        "機會": ("板塊機會",),
    },
    "AI 對話": {"對話": ("Agent 對話",)},
    "策略與回測": {"策略": ("總覽與圖表", "實驗整理", "回撤反查")},
    "行情與執行": {"執行": ("行情與執行",)},
    "知識庫": {"知識": ("知識庫", "記憶追溯", "識海星圖")},
    "設定": {"設定": ("AI 與研究", "新聞來源", "每週排程")},
}
MAIN_SECTIONS = list(SECTIONS)[:-1]
LOCATIONS = {page: (section, group) for section, groups in SECTIONS.items()
             for group, pages in groups.items() for page in pages}
LABELS = {
    "每週市場研報": "每週研報", "研究報告": "撰寫與編輯", "報告展示": "報告庫",
    "實時新聞": "新聞動態", "新聞查詢": "事件分析", "研究閱讀": "閱讀與搜尋",
    "總覽與圖表": "回測總覽", "實驗整理": "實驗與策略", "知識庫": "書籍與筆記",
    "新聞來源": "資料來源",
}


def _open_section(section):
    st.session_state["workspace"] = next(iter(SECTIONS[section].values()))[0]
    if section == "行情與執行":
        st.session_state["ndx_view"] = "模擬盤"


def _select_section():
    _open_section(st.session_state["ew_main_section"])


def _select_group(section):
    group = st.session_state["ew_market_group"]
    st.session_state["workspace"] = SECTIONS[section][group][0]


def _select_page():
    st.session_state["workspace"] = st.session_state["ew_leaf"]


def render_sidebar_navigation(page):
    section = LOCATIONS[page][0]
    selected = section if section in MAIN_SECTIONS else None
    st.session_state["ew_main_section"] = selected
    with st.container(key="ew-navigation"):
        st.radio("工作區", MAIN_SECTIONS, index=None, key="ew_main_section",
                 label_visibility="collapsed", on_change=_select_section)


def render_settings_link():
    st.button("設定", key="ew_settings_link", icon=":material/settings:", width="stretch",
              type="secondary" if LOCATIONS[st.session_state["workspace"]][0] == "設定" else "tertiary",
              on_click=_open_section, args=("設定",))


def render_section_navigation(page):
    section, group = LOCATIONS[page]
    groups = SECTIONS[section]
    if len(groups) > 1:
        st.session_state["ew_market_group"] = group
        st.segmented_control("市場研究內容", list(groups), key="ew_market_group", required=True,
                             on_change=_select_group, args=(section,), label_visibility="collapsed")
    pages = groups[group]
    if len(pages) > 1:
        st.session_state["ew_leaf"] = page
        st.segmented_control(f"{section}工作區", list(pages), format_func=lambda name: LABELS.get(name, name),
                             key="ew_leaf", required=True, on_change=_select_page, label_visibility="collapsed")
