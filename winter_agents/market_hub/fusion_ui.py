"""Native read-only browser for the frozen US A research union."""
from datetime import date
import streamlit as st
from . import client

VIEWS = {
    "coverage": ("每年行情覆蓋", "Annual coverage"),
    "daily": ("成員每日行情", "Daily member prices"),
    "quote_additions": ("補入的完整日線", "Added daily bars"),
    "quote_status": ("缺價日期及原因", "Unpriced days and context"),
    "action_context": ("收購與停牌公告", "Merger and halt notices"),
    "membership": ("當日指數成員", "Historical membership"),
    "identifiers": ("當時股票代號", "Ticker by date"),
    "comparison": ("市況與 Beta 修復比較", "Regime and beta coverage"),
    "market": ("開發期市況", "Development market regimes"),
    "beta": ("開發期個股 Beta", "Development stock betas"),
    "exit_review": ("退出權益及報價核對", "Exit and price review"),
    "earnings": ("盈利、預期及分析師人數", "Earnings and consensus"),
    "dividends": ("分紅公告與支付日程", "Dividend dates"),
    "splits": ("拆股及分拆調整因子", "Splits and spin factors"),
    "macro": ("宏觀經濟", "Macro releases"),
    "treasury": ("國債收益率", "Treasury yields"),
    "research_daily": ("每日行情與行業", "Daily prices with industry"),
    "sic": ("歷史 SIC 行業", "SIC intervals"),
    "volatility": ("波動率與偏度指數", "Volatility and skew"),
    "put_call": ("股票期權認沽認購比", "Equity put/call"),
    "short_volume": ("場外沽空成交量", "Off-exchange short volume"),
    "borrow": ("本機借券指示報價", "Local indicative borrow quotes"),
    "action_references": ("代號及公司行動來源", "Identity and action references"),
}
SERIES = {
    "macro": ["cpi_yoy","core_cpi_yoy","fed_rate","jobless_claims","nonfarm_payrolls","unemployment"],
    "treasury": ["month1","month2","month3","month6","year1","year2","year3","year5","year7","year10","year20","year30"],
    "volatility": ["VIX","VIX9D","VIX3M","VIX6M","VXN","VVIX","SKEW"],
    **{t: ["primary","daily","legacy"] for t in ("market","beta","comparison")},
}
COLUMNS = {
    "year":"年份","sessions":"交易日","stocks":"證券數","member_days":"成員股票日","close_days":"有收市價",
    "recovered_close":"沿用補價","new_bars":"新增日線","unresolved":"缺收市價","first_gap":"首個缺日",
    "context_status":"核對狀態","note":"說明","quality":"品質","basis":"報價口徑","reason":"原因",
    "ticker_on_day":"當時代號","unknown_before":"原未知市況日","unknown_after":"修復後未知日",
    "no_beta_before":"原無 Beta 日","no_beta_after":"修復後無 Beta 日","changed_labels":"原已知分類改動",
    "cohort":"開發組別","series":"指標","review":"待核對","amount_review":"金額待核對",
    "symbol":"證券識別碼","day":"日期","close":"收市","source":"來源","announce_date":"公告日","pay_date":"預定支付日",
}
def render(tr):
    from .ui import csv_bytes, _cached_query
    st.markdown("**S&P 500 ∪ Nasdaq-100**　 · 　2017-01-03 — 2026-12-18")
    st.caption(tr("按交易日合併歷史成員。此版本供回顧研究，未驗證所有資料當時是否已公布。價格口徑可不同，權益及付款日程不代表已成交或收款。",
                  "Historical union for retrospective research. Check price bases and publication times. Entitlements and scheduled payments do not imply fills or receipts."))
    k=st.selectbox(tr("融合庫資料","Dataset"), list(VIEWS), format_func=lambda t: tr(*VIEWS[t]), key="mh_fusion_view")
    params={"table":"fusion_"+k, "limit":500}
    if k not in {"coverage","comparison"}:
        first,last=date(2017,1,3),date(2026,12,18)
        with st.form("mh_fusion_filter_"+k):
            with st.container(horizontal=True,vertical_alignment="bottom"):
                if k not in ("market","treasury","volatility","macro","put_call"):
                    sym=st.text_input(tr("證券識別碼，可留空","Winter ID, optional"),placeholder="AAPL",max_chars=32)
                    if sym.strip():
                        params["symbol"]=sym.strip()
                if k in SERIES:
                    choice=st.selectbox(tr("指標或組別","Series or group"),[""]+SERIES[k],format_func=lambda v: v or tr("全部","All"))
                    if choice:
                        params["metric"]=choice
                params["start"]=st.date_input(tr("開始日","Start"),first,first,last).isoformat()
                params["end"]=st.date_input(tr("結束日","End"),last,first,last).isoformat()
                st.form_submit_button(tr("查詢","Search"),type="primary")
    if k in {"comparison","market","beta","exit_review"}:
        st.caption(tr("僅涵蓋既有開發樣本及相關核對。市況缺失和個股缺價按不同單位統計。",
                      "Only the existing development samples and related checks. Regime gaps and stock price gaps use different units."))
    try:
        base=client.data_dir()/"fusion"
        state=tuple((base/n).stat().st_mtime_ns for n in ("manifest.json","Winter-US-A.duckdb"))
        with st.spinner(tr("正在讀取本機融合庫","Reading the local snapshot")):
            result=_cached_query(params,str(base),state)
    except (OSError,ValueError):
        st.error(tr("未能讀取融合庫。請檢查識別碼、日期先後和本機資料版本。","Check the identifier, date order and installed snapshot."))
        return
    rows=result["rows"]
    if not rows:
        st.info(tr("選定範圍暫無資料。請核對歷史識別碼和日期。","No matching records. Check the historical identifier and dates."))
        return
    if result["truncated"]:
        st.caption(tr("顯示及匯出最近 500 筆。可縮短日期範圍或指定股票。","Showing and exporting the latest 500 rows. Narrow the range for more detail."))
    labels={name:tr(zh,name) for name,zh in COLUMNS.items() if name in rows[0]}
    for name in ("url","evidence","crosscheck_url"):
        if name in rows[0]:
            labels[name]=st.column_config.LinkColumn(tr("來源連結","Evidence"),display_text=tr("查看","Open"))
    st.dataframe(rows,hide_index=True,column_config=labels,alt=tr(*VIEWS[k]))
    st.download_button(tr("匯出這批 CSV","Export these rows as CSV"),csv_bytes(rows),file_name="Winter-US-A-"+k+".csv",mime="text/csv",on_click="ignore")
    st.caption(" · ".join([next(iter(result["inputs"])),params["table"],f'{len(rows):,} '+tr("筆","rows")]))
