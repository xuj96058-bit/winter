"""Frost-blue presentation; native widgets keep all routing and session behavior."""
from pathlib import Path
from urllib.parse import quote

import streamlit as st

from .i18n import tr


SNOWFLAKE = '<span class="ew-snow" aria-hidden="true">ac_unit</span>'


def apply_style():
    # Local, reviewed CSS only. Never render imported articles or user HTML here.
    st.html(Path(__file__).with_name("winter.css"))


def sidebar_brand():
    st.html(f'''<div class="ew-brand"><span class="ew-brand-mark">{SNOWFLAKE}</span>
      <div><strong>Winter</strong><span>{tr("研究工作台", "Research workbench")}</span></div></div>''')


def page_header(page, section, description):
    with st.container(key="ew-header", gap="xsmall"):
        if section and section != page:
            st.caption(section)
        st.title(page, anchor=False)
        if description:
            st.caption(description)


def welcome_banner():
    """An original inline mountain panorama. All copy is fixed, localized text."""
    heading = tr("今天想研究什麼？", "What shall we explore?")
    text = tr("輸入投資問題，或上傳文件一起分析。", "Ask a research question or attach a document for review.")
    scene = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 230" preserveAspectRatio="xMaxYMid slice">
        <defs>
          <linearGradient id="w-sky" x1="0" y1="0.4" x2="0.95" y2="0.5">
            <stop stop-color="#11294e"/><stop offset=".42" stop-color="#143e74"/>
            <stop offset=".76" stop-color="#4287c5"/><stop offset="1" stop-color="#70b5dd"/>
          </linearGradient>
          <radialGradient id="w-haze"><stop stop-color="#e5fcff" stop-opacity=".8"/>
            <stop offset=".44" stop-color="#89e5f6" stop-opacity=".5"/><stop offset="1" stop-color="#86cfe6" stop-opacity="0"/></radialGradient>
          <linearGradient id="w-snow" x1="0" y1="0" x2="0.18" y2="1">
            <stop stop-color="#fff"/><stop offset=".64" stop-color="#b5e5ff"/><stop offset="1" stop-color="#6dace0"/>
          </linearGradient>
          <linearGradient id="w-face" x1="0" y1="0" x2=".8" y2=".85">
            <stop stop-color="#5689ca"/><stop offset="1" stop-color="#194c89"/>
          </linearGradient>
          <linearGradient id="w-front" x1="0" y1="0" x2=".1" y2="1">
            <stop stop-color="#165092"/><stop offset="1" stop-color="#102e5a"/>
          </linearGradient>
          <linearGradient id="w-mist"><stop stop-color="#132e55"/><stop offset=".32" stop-color="#14396a"/>
            <stop offset=".61" stop-color="#1f5594" stop-opacity="0"/></linearGradient>
        </defs>
        <path fill="url(#w-sky)" d="M0 0H1040V230H0Z"/>
        <ellipse cx="858" cy="96" rx="281" ry="177" fill="url(#w-haze)"/>
        <g fill="none" stroke="#e4f6ff" stroke-opacity=".23">
          <circle cx="860" cy="87" r="66"/><circle cx="860" cy="87" r="102"/>
          <circle cx="860" cy="87" r="151"/><circle cx="860" cy="87" r="214"/>
        </g>
        <circle cx="860" cy="87" r="39" fill="#f1fcff"/>
        <g fill="#e5f7ff"><circle cx="666" cy="44" r="1.7"/><circle cx="544" cy="26" r="1.3"/>
          <circle cx="592" cy="96" r="1.5"/><circle cx="732" cy="26" r="1.3"/>
          <circle cx="921" cy="37" r="1.6"/><circle cx="1016" cy="22" r="1.3"/>
          <path d="M628 61l1 5 5 1-5 1-1 5-1-5-5-1 5-1zM987 50l1 5 5 1-5 1-1 5-1-5-5-1 5-1z"/>
        </g>
        <path fill="#c7eafb" opacity=".7" d="M305 167L447 128 461 132 514 117 528 120 589 100 607 112 652 94 728 132 776 122 840 136 891 108 907 114 956 83 970 91 1004 75 1040 87V230H305Z"/>
        <path fill="#78b2df" d="M425 154L580 110 601 109 651 85 665 98 681 96 742 134 797 143 840 139 915 99 948 106 976 80 990 83 1040 57V230H425Z"/>
        <path fill="#e7f9ff" d="M589 113L651 85 641 97 647 97 615 112 629 101ZM962 102L976 80 990 83 1040 57 1022 77 997 84 989 96 979 89Z"/>
        <path fill="#568fcb" d="M446 172L550 142 605 118 645 129 694 93 715 89 771 45 790 70 810 74 851 118 871 123 958 160 1040 127V230H446Z"/>
        <path fill="url(#w-snow)" d="M508 195L604 138 645 129 694 93 715 89 771 45 766 79 738 114 749 107 707 159 672 171 626 195Z"/>
        <path fill="url(#w-face)" d="M771 45L790 70 810 74 851 118 871 123 926 157 847 185 736 211 697 169 727 130 761 89Z"/>
        <path fill="#c1e7ff" d="M771 45L790 70 810 74 851 118 824 100 816 98 801 82 794 81 810 107 795 95 783 74 780 79 773 64 766 79Z"/>
        <path fill="#609bd4" d="M771 45L751 79 727 102 739 82 715 101 729 87 690 111 709 93 715 89Z"/>
        <path fill="#3b78b9" d="M760 83L739 116 701 158 714 134 693 148 715 123 700 129 726 107 722 119Z"/>
        <path fill="#effaff" d="M686 107L715 89 698 106 677 115 685 113 648 147 660 127 633 142Z"/>
        <path fill="#1f5697" d="M785 89L815 126 814 116 834 132 817 108 838 126 852 147 873 145 894 159 844 186Z"/>
        <path fill="#306cae" d="M312 195L519 152 551 155 594 130 605 118 638 120 667 151 679 156 710 174 754 169 821 190 875 170 944 145 980 117 1000 128 1040 103V230H312Z"/>
        <path fill="#92c9ed" d="M476 171L555 147 605 118 591 136 570 149 585 146 547 165 553 157ZM605 118L638 120 658 142 635 128 621 128Z"/>
        <path fill="url(#w-front)" d="M350 216L525 169 560 173 587 157 620 155 668 183 694 183 768 199 818 193 886 161 910 157 957 119 980 117 1040 83V230H350Z"/>
        <path fill="#65a6d4" d="M843 184L898 151 912 147 957 119 980 117 1040 83 1012 108 973 122 949 146 957 132 935 143 908 160Z"/>
        <path fill="#123563" d="M520 230L612 202 652 197 731 214 780 210 870 194 916 179 943 182 982 161 1040 143V230Z"/>
        <path fill="url(#w-mist)" d="M0 0H1040V230H0Z"/>
      </svg>"""
    st.html(f"""
    <style>.winter-scene {{background-image:url("data:image/svg+xml,{quote(scene)}")}}</style>
    <div class="winter-welcome">
      <div class="winter-scene" aria-hidden="true"></div>
      <div class="winter-hello"><span>WINTER &nbsp; / &nbsp; RESEARCH</span>
        <strong>{heading}</strong><p>{text}</p></div>
    </div>""")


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
