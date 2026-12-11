"""Read-only cross-department review of a saved Vibe factor experiment."""
import sqlite3

import streamlit as st

from . import vibe_reports
from .chat_ui import tr


def _open(page, report_id):
    st.session_state.update(workspace=page, review_report_id=report_id)


def show_ic(report):
    from . import vibe_ranking, vibe_ranking_ui
    key = "vf_ic_" + report["id"]
    with st.container(horizontal=True):
        check = st.button(tr("檢驗因子排名", "Check factor rankings"), key=key)
        for page, zh, en in [("投資分析", "分析 ETF 成分", "Review ETF constituents"),
                             ("研究報告與組合風險", "查看組合風險", "Review portfolio risk")]:
            st.button(tr(zh, en), key=key + page, on_click=_open, args=(page, report["id"]))
    if check:
        st.session_state.pop("vf_ic_result", None)
        try:
            with st.spinner(tr("正在核對下期回報…", "Checking next-period returns…")):
                st.session_state["vf_ic_result"] = vibe_ranking.analyze_factor(report)
        except (RuntimeError, ValueError, OSError) as exc:
            st.warning(str(exc))
    result = st.session_state.get("vf_ic_result")
    if result and result["comparison_id"] == report["id"]:
        vibe_ranking_ui._display(result, key)


def _risk(report):
    from . import gs_quant_risk, gs_quant_ui, vibe_review
    choices = {"factor": tr("因子", "Factor"), "original": tr("原規則", "Original"),
               "equal_hold": tr("期初等權持有", "Buy and hold")}
    rows = []
    for key, label in choices.items():
        m = report[key]["metrics"]
        rows.append({tr("組合", "Portfolio"): label,
                     tr("扣費回報", "Net return"): f"{m['return_pct']:+.2f}%",
                     tr("最大回撤", "Max drawdown"): f"{m['max_drawdown_pct']:.2f}%",
                     tr("成交筆數", "Fills"): m["trade_count"]})
    st.dataframe(rows, hide_index=True, alt=tr("同期回測及風險比較", "Performance and risk over the same period"))
    if st.toggle(tr("分析入選 ETF 的波動與風險貢獻", "Review selected ETF volatility and risk shares"), key="vf_risk_show"):
        prepared = vibe_review.prepared_book(report)
        dates = [d["signal_date"] for d in reversed(prepared["decisions"])]
        with st.container(horizontal=True):
            signal = st.selectbox(tr("訊號收市日", "Signal close"), dates, key="vf_signal")
            window = st.segmented_control(tr("回看交易日數", "Lookback in sessions"), [20, 60],
                                          key="vf_window", default=20, required=True)
            kind = st.segmented_control(tr("組合", "Basket"), ["factor", "original"],
                                        key="vf_kind", default="factor", required=True, format_func=choices.get)
        prepared["decisions"] = report[kind]["rankings"]
        with st.spinner(tr("正在計算歷史風險…", "Computing historical risk…")):
            measures = gs_quant_risk.analyze(prepared, signal, window)
        gs_quant_ui._summary(measures)


def show_review(*, risk):
    if risk and (proposal := st.session_state.get("vp_return_to_risk")):
        from .vibe_paper_ui import _goto
        st.button(tr("返回風控提案", "Return to risk proposal"), key="vp_return_evidence",
                  on_click=_goto, args=("risk", proposal))
    try:
        records = vibe_reports.history()
        st.subheader(tr("Vibe 因子研究", "Vibe factor research"), anchor=False)
        st.caption(tr("只讀取策略開發部已保存的研究。這裡不能批准策略或送出訂單。",
                      "Read-only research from Strategy development. Approvals and orders are unavailable here."))
        if not records:
            st.info(tr("請先在策略開發部保存一次因子比較。", "First save a factor comparison in Strategy development."))
            return
        labels = {r["id"]: f"{r['factor_id']} · {r['scenario']} · {r['start']} – {r['end']} · {r['id'][:13]}"
                  for r in records}
        target = st.session_state.pop("review_report_id", None)
        if target and target not in labels:
            st.info(tr(f"找不到指定的來源報告 {target}。", f"The requested source report {target} is unavailable."))
            return
        if target in labels:
            st.session_state["vf_review_id"] = target
        key = st.selectbox(tr("因子比較紀錄", "Factor comparison record"), list(labels),
                           key="vf_review_id", format_func=labels.get)
        report = vibe_reports.load(key)
        top = report["strategy"]["top_k"]
        highest = report["direction"] == "strongest"
        st.caption(tr(f"選{'最高' if highest else '最低'}分的 {top} 隻 ETF · {report['sessions']} 個交易日",
                      f"{top} ETFs with {'highest' if highest else 'lowest'} scores · {report['sessions']} sessions"))
        if risk:
            _risk(report)
        from .vibe_lookthrough_ui import show_lookthrough
        show_lookthrough(report, key=("risk-" if risk else "analysis-") + key)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        st.warning(str(exc))
