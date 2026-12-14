"""The five department landing pages of the desktop workbench."""
import streamlit as st

from .chat_ui import tr


def _market_research():
    sections = {"results": tr("研究成果", "Research results"), "candidates": tr("個股與 ETF 研究", "Stock and ETF research"),
                "team": tr("研究團隊", "Research team"), "review":tr("投研覆核","Research review"),
                "exam": tr("研究評估", "Research evaluation"),"evidence":tr("投研驗證中心","Research validation")}
    section = st.segmented_control(tr("市場研究部內容", "Market research sections"), list(sections),
                                   default="results", required=True, format_func=sections.get, key="market-section", label_visibility="collapsed")
    if section=="evidence":
        from .evidence_ui import render
        from runtime import storage_root
        render(st,storage_root())
        return
    if section=="review":
        from .analyst_review_ui import show_review
        show_review()
        return
    if section == "exam":
        from .research_exam_ui import show_exam
        show_exam()
        return
    if section == "results":
        from .results_ui import show_department_results
        show_department_results("research")
        return
    if section == "candidates":
        from .news_signal_replay_ui import show_managed_research
        show_managed_research()
        return
    from early_winter.analyst_roster import ANALYST_PROFILES
    st.subheader(tr("A1 · 市場研究經理", "A1 · Market research manager"))
    st.caption(tr("深度投資研判支援三表聯動、盈利預測、逆向 DCF、同業與分部估值。到「投研覆核」檢查計算、分歧和分析師往績。",
                  "Deep research supports linked statements, earnings, reverse DCF, peers and segments. Open Research review to check calculations, disagreements and outcomes."))
    st.write(tr("經理按題目選擇分析師、分配證據，並在研報列出各方判斷、分歧及資料缺口。",
                "The manager selects analysts for each question, assigns evidence and reports their conclusions, disagreements and evidence gaps."))
    st.subheader(tr(f"分析師 Agent（{len(ANALYST_PROFILES)} 位）", f"Analyst agents ({len(ANALYST_PROFILES)})"))
    st.caption(tr("每位 Agent 採用一種投資研究方法。", "Each agent applies an investment research approach."))
    st.caption(tr("A1 和獲分派的分析師可用本輪證據核算估值倍數、WACC、FCFF 與 DCF 敏感度、相關性、VaR、ES 及壓力情境，亦可試算每日重設 ETF。研報會另列計算者、結果及假設。",
                  "A1 and assigned analysts can calculate multiples, WACC, FCFF, DCF sensitivity, correlations, VaR, ES, stress and daily reset ETF scenarios. Reports label the analyst, results and assumptions."))
    rows = [{tr("分析師風格", "Analyst persona"): profile["name"],
             tr("研究重點", "Research focus"): tr(profile["focus"], profile["focus_en"])}
            for profile in ANALYST_PROFILES.values()]
    st.dataframe(rows, hide_index=True, height="content", alt=tr("分析師及研究重點", "Analysts and their research focus"))


def show_department_home(page):
    if page == "市場研究部":
        _market_research()
    elif page == "新聞收集部":
        from .news_risk_department_pages import show_news_department
        show_news_department()
    elif page == "策略開發部":
        from .strategy_department_page import show_strategy_department
        show_strategy_department()
    elif page == "風控部":
        from .news_risk_department_pages import show_risk_department
        show_risk_department()
    elif page == "模擬執行部":
        from .simulation_department_page import show_simulation_department
        show_simulation_department()
