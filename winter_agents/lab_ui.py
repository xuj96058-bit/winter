"""In-chat research consent and records, with no execution or promotion controls."""
import json
import re
import pandas as pd
import streamlit as st


def research_options(prompt, tr, *, route, has_pdf, has_csv, report_id, paid_turn,
                     local_research, model, connected, cap):
    """Return per-submission overrides. Only the user's text may request cloud work."""
    from . import lab_developer, lab_expert, lab_request
    from .assistant_research import _DRAFT_ONLY

    lab = lab_request.requested(prompt)
    explicit = bool(re.search(lab_request.LAB, prompt, re.I))
    has_pdf = has_pdf or bool(re.search(r"PDF|[0-9]\s*[頁页]|已核[對对]\s*OCR|OCR verified", prompt, re.I))
    if not (lab or has_pdf or has_csv):
        return {}
    if _DRAFT_ONLY.search(prompt) or re.search(r"[僅仅]摘要|只要摘要|summary only", prompt, re.I):
        return dict(allow_paid=False)
    if lab and re.search(lab_request.MODEL, prompt, re.I):
        raise ValueError(tr("研究實驗室僅提供雲端模型。請移除本機模型指令並授權本題。",
                            "Only the cloud API is supported. Remove the offline model instruction and authorize this question."))
    if lab_developer.IDEA.search(prompt) or re.search(lab_expert.REVIEW, prompt, re.I):
        if local_research:
            raise ValueError(tr("此工作需要 OpenAI API。", "This task requires the OpenAI API."))
        if not connected or not model or cap <= 0:
            raise ValueError(tr("請在「設定 → 模型與預算」選擇支援的 OpenAI 模型、設定連線及正數預算，再授權本題。",
                                "Set a supported OpenAI model, connection and positive budget in Settings → Models and budget, then authorize this question."))
        if not paid_turn:
            raise ValueError(tr("這項研究需要本題雲端授權。請先勾選本題付費模型，再送出原問題。",
                                "This request needs cloud access. Authorize paid use for this question and submit it again."))
        if has_pdf and not explicit:
            raise ValueError(tr("如需以雲端分析 PDF，請在問題中明確寫「自主研究」或「研究實驗室」及所需頁碼。",
                                "For cloud work on a PDF, explicitly write “research lab” and specify the desired pages."))
    eligible = (lab and (not has_pdf or explicit) and route in ("auto", "a3") and not report_id
                and not re.search(lab_request.BLOCK, prompt, re.I))
    if eligible and paid_turn and not local_research and model and connected and cap > 0:
        return dict(lab_cloud=True, research_provider="openai", research_model=model,
                    allow_paid=True, max_usd=cap, autonomous_research=True)
    return dict(allow_paid=False)


def examples(tr):
    with st.expander(tr("自主研究、組合與合約回測","Autonomous research, portfolios and derivatives"),
                     icon=":material/science:"):
        st.write(tr("貼上以下任一指令。單一公式預設大於零做多，否則離場。多股按因子排名，下一根開盤模擬成交。",
                    "Paste one example. Single-asset factors go long above zero and exit otherwise. Multi-asset scores rank holdings for the next open."))
        st.code(tr("自主研究 AAPL MSFT NVDA，風險調整動能，每週，最多 4 輪",
                   "Research lab AAPL MSFT NVDA, factor=roc(close,20)/std(roc(close,1),20), weekly"),language=None)
        st.code(tr("自主研究 AAPL MSFT NVDA，研究想法「20 日動能除以近 10 天日回報的標準差」，每週，最多 3 輪",
                   "Research lab AAPL MSFT NVDA, factor idea “20-day momentum divided by volatility of daily returns over ten days”, weekly"),language=None)
        st.caption(tr("「研究想法」需要選用設定頁的 OpenAI 模型並勾選本題授權。授權後可請雲端協助設計公式、診斷結果和選擇壓力測試。"
                      "未授權的自主研究只比較固定規則參數。",
                      "Factor ideas require OpenAI and permission for this question. Cloud research can design formulas, review results and select stress tests. "
                      "Without permission, autonomous research compares fixed parameters only."))
        st.code(tr("自主研究，按 PDF 第 2 至 3 頁的公式回測，最多 3 輪",
                   "Research lab, backtest the formula on PDF pages 2 to 3"), language=None)
        st.caption(tr("普通 PDF 回測在本機執行。使用雲端分析時，請在問題中寫「自主研究」或「研究實驗室」，並指定規則頁碼。",
                      "Ordinary PDF backtests run locally. For cloud analysis, include “research lab” and the rule page numbers."))
        st.code(tr("回測 QQQ，因子公式=close/sma(close,20)-1，2025-01-02 至 2025-12-31，補免費行情",
                   "Backtest QQQ, factor=close/sma(close,20)-1, 2025-01-02 to 2025-12-31, fetch missing prices"),language=None)
        st.code(tr("回測 多空動能 AAPL MSFT NVDA，20 日動能，做多 1 隻，做空 1 隻，每週",
                   "Backtest long short momentum AAPL MSFT NVDA 20 days long 1 short 1 weekly"),language=None)
        st.code(tr("跨市場比較 QQQ 0700.HK，因子公式=roc(close,20)，2025-02-03 至 2025-11-28，補免費行情",
                   "Cross-market comparison QQQ 0700.HK, factor=roc(close,20), 2025-02-03 to 2025-11-28, fetch missing prices"),language=None)
        st.caption(tr("另加「補免費行情」才會在缺資料時向 Yahoo Finance 查詢代號、日期和週期。附件原檔留在本機。所有結果僅限歷史研究。",
                      "Add “fetch missing prices” to request missing symbols, dates and intervals from Yahoo Finance. "
                      "Original files stay local. Historical simulation only."))
        st.write(tr("附上日線期權鏈或期貨合約 CSV，再貼上相應指令。","Attach a daily options chain or futures quote CSV with the corresponding prompt."))
        st.code(tr("回測 期權 SPX 買入 CALL 1 張\n回測 期貨 ES 做多 1 張，提前 5 天轉倉",
                   "Backtest options SPX buy CALL 1 contract\nBacktest futures ES long 1 contract"),language=None)
        st.caption("date, symbol, contract, expiry, multiplier, bid, ask · "+tr(
            "期權另需 right, strike, spot，可加 iv。期貨另需 settle。","Add right, strike, spot and optional iv for options or settle for futures."))


def display(artifact,key,tr):
    audit=artifact["lab"]
    prefix="lab-"+str(key)
    if receipt := audit.get("cloud"):
        estimated = any(item.get("conservative_estimate") for item in receipt.get("calls", []))
        label = tr("雲端研究費用上限估算", "Estimated cloud research cost ceiling") if estimated else tr("雲端研究費用", "Cloud research cost")
        st.caption(f"{label} · {receipt['model']} · USD {receipt['cost_usd']:.6f}")
    if artifact.get("type")=="lab_cross":
        for leg in artifact["legs"]:
            st.caption(leg["spec"]["symbols"][0]+" · "+leg["spec"]["currency"])
            st.line_chart(pd.DataFrame(leg["nav"]).set_index("date")[["nav"]])
    if artifact.get("nav"):
        table=pd.DataFrame(artifact["nav"])
        st.line_chart(table.set_index("date")[["nav"]],x_label=tr("時間","Time"),y_label=tr("淨值","NAV"))
        with st.expander(tr("逐筆成交及風險事件","Fills and risk events")):
            for name in ("fills","events","greeks"):
                if artifact.get(name):
                    st.caption({"fills":tr("成交","Fills"),"events":tr("事件","Events"),"greeks":"Greeks"}[name])
                    st.dataframe(pd.DataFrame(artifact[name]),hide_index=True)
            st.download_button(tr("下載淨值 CSV","Download NAV CSV"),table.to_csv(index=False).encode("utf-8-sig"),
                               "winter-nav.csv","text/csv",key=prefix+"nav",on_click="ignore")
    if audit.get("trials"):
        with st.expander(tr("研究版本與壓力測試","Candidate and stress tests"),expanded=True):
            rows=[]
            for trial in audit["trials"]:
                rows.append({tr("輪次","Trial"):trial["n"],tr("公式","Formula"):trial["formula"],
                             tr("改動","Change"):trial["change"],tr("評分","Score"):trial.get("score"),
                             tr("反證 %","Challenge %"):trial.get("attack",{}).get("return_pct"),
                             **{label:trial.get(k,{}).get("return_pct") for k,label in [
                                 ("train",tr("開發 %","Training %")),("validation",tr("驗證 %","Validation %")),
                                 ("stress",tr("壓力 %","Stress %"))]},
                             tr("覆核","Critic"):trial.get("error",trial["critic"])})
            st.dataframe(rows,hide_index=True)
            st.caption(tr("各期以原始本金重設。壓力測試延遲一根成交，佣金與滑價各加倍再加 1 基點，借券費加倍。"
                          "反證測試在驗證期移除最佳十日或最佳年度的貢獻。"
                          "評分考慮驗證回報、回撤、成本敏感性與開發期虧損。",
                          "Each period resets capital. Stress delays fills by one bar and doubles each cost plus one basis point. "
                          "Scores penalize drawdown, stress losses and training losses."))
    with st.expander(tr("部門交接、來源和研究程式","Handoffs, evidence and generated code")):
        if audit["handoffs"]:
            st.dataframe(audit["handoffs"],hide_index=True)
        if audit.get("document"):
            st.markdown(audit["document"]["markdown"])
        if audit.get("developer"):
            st.code(audit["developer"]["python"],language="python")
        if audit.get("trials"):
            st.json(audit["trials"],expanded=False)
        st.json({k:v for k,v in audit.items() if k not in ("developer","document","trials","handoffs")},expanded=False)
        st.download_button(tr("下載完整研究紀錄 JSON","Download research record JSON"),
                           json.dumps(artifact,ensure_ascii=False,indent=2,allow_nan=False).encode(),
                           "winter-study.json","application/json",key=prefix+"report",on_click="ignore")
