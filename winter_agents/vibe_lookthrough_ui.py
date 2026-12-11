"""Optional read-only, local CSV holdings look-through for a saved comparison."""
import json

import streamlit as st

from .chat_ui import tr
from . import vibe_lookthrough as calc


def show_lookthrough(report, *, key=None):
    k = "vibe-lt-" + str(key or report["id"])
    if not st.toggle(tr("分析 ETF 成分股", "Analyze ETF equity holdings"), key=k + "-open"):
        return
    st.caption(tr("以訊號日入選 ETF 等權計算目標組合。這裡只使用你提供的成分表，來源由你核對。結果不代表實際成交或個人持倉。",
                  "Estimates an equally weighted target basket at the signal. You supply and verify the holdings source. Results describe neither fills nor personal positions."))
    dates = [row["signal_date"] for row in report["factor"]["rankings"]]
    with st.form(k + "-form"):
        signal = st.selectbox(tr("訊號收市日", "Signal close date"), dates[::-1], key=k + "-date")
        st.code(calc.HEADER, language=None)
        st.caption(tr("每行一隻股票。weight_pct 填百分數（2.5 表示 2.5%）。as_of 是持倉日，published_at 是首次公布日，兩欄填美國市場日期 YYYY-MM-DD。source 填可核對的檔名或來源。請略去現金、基金和未分類項目，保留其原有比重。相同股票一律用相同代碼。",
                      "One equity per row. Enter percentages (2.5 means 2.5%). Use US market dates YYYY-MM-DD for holdings as_of and first published_at. Give a verifiable file or source. Omit cash, funds and unclassified rows, keeping original weights. Use consistent ticker identifiers."))
        uploaded = st.file_uploader(tr("上傳持倉 CSV（UTF-8，最多 2 MB）", "Upload holdings CSV (UTF-8, 2 MB maximum)"),
                                    type="csv", max_upload_size=2, key=k + "-file")
        pasted = st.text_area(tr("或貼上 CSV（含欄名）", "Or paste CSV with header"), max_chars=calc.MAX_BYTES,
                              key=k + "-paste", height=100)
        submitted = st.form_submit_button(tr("計算已披露持股比重", "Calculate disclosed holdings exposure"),
                                          icon=":material/account_tree:")
    result_key = k + "-report"
    if submitted:
        st.session_state.pop(result_key, None)
        if bool(uploaded) == bool(pasted.strip()):
            st.error(tr("請選擇上傳或貼上一份持倉表。", "Provide one holdings CSV by upload or paste."))
        else:
            try:
                st.session_state[result_key] = calc.analyze(report, signal, uploaded.getvalue() if uploaded else pasted)
            except (ValueError, KeyError) as exc:
                st.error(str(exc))
    result = st.session_state.get(result_key)
    if not result or result["report_id"] != report.get("id"):
        return
    st.markdown(tr(f"**{result['signal_date']} 訊號的持股比重**", f"**Holdings exposure for the {result['signal_date']} signal**"))
    st.caption(tr("只採用訊號日前已公布的最近一期持倉。日期沒有公布時間，故排除同日資料。舊資料可能已與訊號日持倉不同。缺少的部分保留為未知，披露部分不會重新分配到 100%。",
                  "Uses the latest holdings date published strictly before the signal day. Same-day releases lack a verified time. Older snapshots may differ from actual holdings. Uncovered weight remains unknown and disclosed positions retain their original weights."))
    original, factor = result["original"], result["factor"]
    with st.container(horizontal=True):
        for b, label in ((original, tr("原策略已披露比重", "Original disclosed weight")),
                         (factor, tr("因子策略已披露比重", "Factor disclosed weight"))):
            st.metric(label, f"{b['covered_pct']:.2f}%", delta=tr(f"未知 {b['unknown_pct']:.2f}%",
                      f"Unknown {b['unknown_pct']:.2f}%"), delta_color="off", delta_arrow="off")
    funds = []
    for leg, b in ((tr("原策略", "Original"), original), (tr("因子策略", "Factor"), factor)):
        for row in b["funds"]:
            funds.append({tr("策略", "Rule"): leg, "ETF": row["etf"], tr("持倉日", "As of"): row["as_of"],
                          tr("公布日", "Published"): row["published_at"], tr("距訊號日天數", "Age in days"): row["age_days"],
                          tr("已披露（ETF %）", "Disclosed (% of ETF)"): row["covered_pct"],
                          tr("來源", "Source"): row["source"]})
    st.dataframe(funds, hide_index=True, alt=tr("每隻 ETF 的持倉來源及覆蓋", "Per-ETF disclosure dates, sources and coverage"))
    if not result["equities"]:
        st.info(tr("所選 ETF 沒有在訊號日前公布的持倉，無法計算已披露股票比重。", "No disclosed holdings for the selected ETFs were published before this signal."))
    else:
        st.caption(tr("按股份代碼合計。0% 表示輸入資料中未披露。同公司不同股份類別仍分列，未知部分也可能包含表中股票。",
                      "Aggregated by ticker. A zero means no disclosed weight in these inputs. Share classes stay separate. The unknown allocation may include listed equities."))
        st.dataframe([{tr("股票", "Equity"): x["symbol"], tr("原策略已披露（%）", "Original disclosed (%)"): x["original_known_pct"],
                       tr("原策略 ETF", "Original ETFs"): ", ".join(x["original_etfs"]),
                       tr("因子策略已披露（%）", "Factor disclosed (%)"): x["factor_known_pct"],
                       tr("因子策略 ETF", "Factor ETFs"): ", ".join(x["factor_etfs"])} for x in result["equities"]],
                     hide_index=True, alt=tr("兩組入選 ETF 的已披露股票權重", "Disclosed ticker weights across both ETF baskets"))
    st.download_button(tr("下載本次成分股計算 JSON", "Download holdings calculation JSON"),
                       json.dumps(result, ensure_ascii=False, allow_nan=False),
                       file_name="winter-etf-holdings-" + result["signal_date"] + ".json", mime="application/json",
                       key=k + "-json", on_click="ignore")
