"""Frost-blue presentation; native widgets keep all routing and session behavior."""
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st

from .i18n import tr


SNOWFLAKE = '<span class="ew-snow" aria-hidden="true">ac_unit</span>'


def apply_style():
    # Local, reviewed CSS only. Never render imported articles or user HTML here.
    st.html(Path(__file__).with_name("frontend.css"))


def sidebar_brand():
    st.html(f'''<div class="ew-brand"><span class="ew-brand-mark">{SNOWFLAKE}</span>
      <div><strong>Early winter</strong><span>早冬 · 研究工作台</span></div></div>''')


def page_header(page, section, description):
    with st.container(key="ew-header", gap="xsmall"):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.caption(f"EARLY WINTER  /  {section}")
            today = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y.%m.%d")
            timezone_label = tr("香港時間", "Hong Kong time")
            st.html(f'<div class="ew-date">{today}<span>{timezone_label}</span></div>', width="content")
        st.title(page, anchor=False)
        st.caption(description)


def research_hub(navigate, *, experiment_count, has_key, verified, model_valid):
    """Show verifiable local state without loading private stores or testing APIs."""
    with st.container(key="ew-hub"):
        workspace, status = st.columns([1.6, 1], gap="medium")
        with workspace, st.container(border=True, key="ew-workspaces", height="stretch", gap="small"):
            st.subheader(tr("研究工作區", "Research workspace"), anchor=False)
            shortcuts = [
                ("forum", tr("Agent 研究", "Agent research"), tr("帶著實驗與書籍來源，延續每一次思考。", "Discuss questions with your experiments and books as sources."), tr("開啟研究對話", "Open research chat"), "Agent 對話"),
                ("newspaper", tr("市場情報", "Market intelligence"), tr("閱讀消息、對照觀點，把證據帶進報告。", "Read news, compare views, and add evidence to reports."), tr("閱讀市場消息", "Read market news"), "實時新聞"),
                ("menu_book", tr("知識與記憶", "Knowledge & memory"), tr("整理讀過的內容，累積可追溯的研究依據。", "Organize your reading and trace each idea to its source."), tr("繼續書籍學習", "Continue book study"), "知識庫"),
            ]
            for icon, title, description, label, destination in shortcuts:
                with st.container(key=f"ew-shortcut-{icon}", horizontal=True,
                                  vertical_alignment="center", gap="small"):
                    with st.container(width=42):
                        st.markdown(f":blue[:material/{icon}:]")
                    with st.container(gap=None):
                        st.markdown(f"**{title}**")
                        st.caption(description)
                    st.button(label, key=f"ew-open-{icon}", type="tertiary",
                              on_click=navigate, args=(destination,), icon=":material/arrow_forward:")
            st.caption(tr("從消息到理解，再從理解到驗證。", "Follow a story from its sources to a testable idea."))
        with status, st.container(border=True, key="ew-status", height="stretch", gap="small"):
            st.subheader(tr("工作階段", "Session"), anchor=False)
            st.html(f'<div class="ew-status-mark">{SNOWFLAKE}</div>')
            state = tr("研究資料已載入", "Research data loaded") if experiment_count else tr("開始你的第一份研究", "Start your first research project")
            st.markdown(f"**{state}**", text_alignment="center")
            st.caption(tr(f"{experiment_count} 份已保存實驗 · 按需連接外部服務", f"{experiment_count} saved experiments · External services connect on demand"), text_alignment="center")
            if not model_valid:
                ai_state = tr("請檢查模型設定", "Check the model settings")
            elif verified:
                ai_state = tr("最近請求成功", "Last request succeeded")
            elif has_key:
                ai_state = tr("已設定 · 尚未驗證", "Configured · Unverified")
            else:
                ai_state = tr("等待輸入 Key", "API key needed")
            with st.container(horizontal=True, horizontal_alignment="distribute", gap="xsmall"):
                st.caption(tr("AI 連線", "AI connection"))
                st.caption(ai_state)
            st.button(tr("準備行情與回測", "Set up market data and backtesting"), icon=":material/candlestick_chart:",
                      on_click=navigate, args=("行情與執行",), width="stretch")
            st.caption(tr("OpenD 連線與任務需在行情頁手動啟動。", "Start OpenD connections and tasks from the market data page."))


def sidebar_footer():
    st.html('''<div class="ew-sidebar-footer"><strong>早冬，讓研究慢慢成形。</strong>
      <span>個人資料留在自己的環境<br>連線時再輸入</span></div>''')
