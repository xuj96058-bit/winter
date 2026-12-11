"""Extended Alpha Zoo inputs and dated research drafts."""
import json
import pandas as pd
import streamlit as st
from .chat_ui import tr
from .factor_guide_ui import show_guide
from . import vibe_enriched_factors as ext, vibe_factors as zoo


@st.cache_data(show_spinner=False,max_entries=6)
def _table(raw):
    return ext.parse(raw)


def show_factors():
    options={"cn":tr("A 股成交額、VWAP 與基準","A-share turnover, VWAP and benchmark"),
             "us":tr("美股行情、財報及三因子","US prices, financial filings and market factors"),
             "us_vwap":tr("美股半導體與設備股 VWAP","US semiconductors and equipment VWAP"),
             "us_vwap_broad":tr("美股 11 個板塊常規時段 VWAP","US regular-session VWAP across 11 sectors"),
             "upload":tr("匯入有日期的 CSV","Import dated CSV")}
    chosen=st.selectbox(tr("研究資料","Research dataset"),list(options),format_func=options.get,key="xf_data")
    if chosen=="upload":
        st.caption(tr("每列為訊號日已公開的一隻股票資料。必要欄為 date、symbol、available_on、source，另加因子欄位。缺值留白。日期皆用 YYYY-MM-DD。",
                      "Each row contains public inputs for a symbol and signal date. Supply date, symbol, available_on, source and factor columns. Use ISO dates and blank missing values."))
        st.caption(tr("volume 使用股數，amount 使用原幣成交總額，vwap 是每股成交量加權均價。收益率用小數。", "Use shares for volume, total traded currency for amount, price per share for VWAP and decimals for returns."))
        raw_example,_=ext.bundled("us")
        st.download_button(tr("下載美股範例 CSV","Download US example CSV"),raw_example,"winter-factor-example.csv","text/csv")
        upload=st.file_uploader(tr("因子資料 CSV","Factor data CSV"),type="csv",key="xf_upload")
        if upload is None:return
        raw=upload.getvalue()
    else:
        raw,manifest=ext.bundled(chosen)
        st.caption(manifest["description"]+" · "+manifest["definition"])
        with st.expander(tr("資料來源及檔案指紋","Sources and input digests")):
            st.json(manifest,expanded=False)
            if chosen=="us":st.json(json.loads((ext.ROOT/'us-filings.json').read_bytes()),expanded=False)
    try:
        table=_table(raw)
        symbols=sorted(table.symbol.unique())
        with st.expander(tr("選擇研究股票池","Select the research universe")):
            selected=st.multiselect(tr("橫截面股票","Cross-sectional symbols"),symbols,default=symbols,key="xf_universe_"+chosen)
        if len(selected)<2:
            st.info(tr("請至少選兩隻股票供排名。","Select at least two symbols to compare ranks."))
            return
        table=table.loc[table.symbol.isin(selected)]
        catalog=zoo.active_catalog()
        metas={r["id"]:r for r in catalog if zoo.required_fields(r)<=set(table)}
        if not metas:st.info(tr("這份資料缺少可計算的因子欄位。","No catalog factor has all its required fields."));return
        dates=sorted(table.date.unique()); fields=sorted(set(table)-ext.BASE_COLUMNS)
        st.caption(tr(f"{len(metas)}／{len(catalog)} 個因子的所需欄位存在。","Available input columns match "+str(len(metas))+" of "+str(len(catalog))+" formulas.")+
                   tr(" 有效分數仍取決於所選日期、股票和預熱期。"," Score availability depends on date, assets and warm-up."))
        if (ext.ROOT/'registry-check.json').is_file():
            with st.expander(tr("478 個因子的實際試算紀錄","Observed results across the 478-factor catalog")):
                audit=json.loads((ext.ROOT/'registry-check.json').read_bytes())
                observations = audit["results"]
                qualified = {f for f, items in observations.items() if any(a.get("ranking") for a in items)}
                original = {f for f, items in observations.items() if any(a.get("ranking") and a.get("declared") for a in items)}
                st.write(tr(f"在至少一個樣本日，{len(qualified)} 個因子可以區分股票；其中 {len(original)} 個在原列市場取得這項結果。",
                            f"{len(qualified)} factors separated symbols on a sample date, including {len(original)} in their listed markets."))
                if qualified - original:
                    st.caption(tr("目前只在其他市場取得有效排名", "Usable ranks observed only in other markets") + " · " + ", ".join(sorted(qualified - original)))
                rows=[dict(factor=f,panel=a["panel"],date=a.get("date"),finite=a.get("finite"),rankable=a.get("ranking"),declared_market=a.get("declared"),error=a.get("error","")) for f,items in audit["results"].items() for a in items]
                st.dataframe(rows,hide_index=True)
        mode=st.radio(tr("研究工作","Research task"),["score","study","history"],horizontal=True,key="xf_mode",
                      format_func=lambda x:{"score":tr("計算因子","Factor scores"),"study":tr("建立策略草稿","Strategy draft"),"history":tr("已存回測","Saved backtests")}[x])
        if mode=="history":
            runs=ext.history()
            if runs:
                record=runs[st.selectbox(tr("研究版本","Research version"),list(runs))]
                st.json(record,expanded=False)
                st.download_button(tr("下載該版本使用的行情","Download the exact input data"),ext.input_for(record["dataset_sha256"]),"factor-inputs.csv","text/csv")
            else:st.info(tr("尚未保存擴充資料回測。","No extended-panel results saved."))
            return
        default=next((f for f in (st.session_state.pop("xf_staged",None),{"us":"fund_roe","us_vwap":"alpha101_005","us_vwap_broad":"alpha101_097"}.get(chosen,"gtja191_075")) if f in metas),next(iter(metas)))
        if mode=="score":
            factor=st.selectbox(tr("選擇因子","Factor"),list(metas),index=list(metas).index(default),key="xf_factor_"+chosen)
            preferred_day = st.session_state.pop("xf_staged_date", None)
            if preferred_day not in dates:
                preferred_day = "2026-03-02" if chosen=="us" and "2026-03-02" in dates else dates[-1]
            day=st.selectbox(tr("訊號日（收市後）","Signal date (after close)"),dates,index=dates.index(preferred_day),key="xf_date_"+chosen)
            m=metas[factor]
            show_guide(factor)
            st.caption(f"{factor} · "+", ".join(sorted(zoo.required_fields(m)))+" · "+tr("原研究市場","Declared markets")+" "+", ".join(m.get("universe",[])))
            if factor=="gtja191_075":st.caption(tr("依原公式使用實際基準收市價。","Uses an observed benchmark in the published formula."))
            if st.button(tr("計算當日分數","Compute signal scores"),key="xf_scores"):
                scores=ext.compute(table[table.date<=day],m,[day]).iloc[0].sort_values(ascending=False)
                st.dataframe(scores.rename(tr("因子分數","Factor score")).to_frame())
                if scores.nunique()<2:st.warning(tr("該日可用分數不足以區分標的。","No usable cross-sectional spread on this date."))
            return
        if len(dates)<2:
            st.info(tr("回測至少需要兩個交易日。","A backtest requires at least two trading sessions."))
            return
        factors=st.multiselect(tr("組合因子（最多五項）","Blend up to five factors"),list(metas),default=[default],max_selections=5,key="xf_blend_"+chosen)
        spec=[]
        for f in factors:
            show_guide(f, expanded=False)
            a,b=st.columns(2)
            order=a.selectbox(f+" · "+tr("方向","Direction"),["high","low"],format_func=lambda k:tr("高分優先","Highest first") if k=="high" else tr("低分優先","Lowest first"),key="xfd_"+f)
            weight=b.number_input(f+" · "+tr("相對權重","Relative weight"),min_value=0.01,max_value=100.,value=1.,key="xfw_"+f)
            spec.append((f,order,weight))
        left,right=st.columns(2)
        start=left.selectbox(tr("首個訊號日","First signal date"),dates[:-1],index=max(0,len(dates)-7),key="xfs_"+chosen)
        end=right.selectbox(tr("最後交易日","Final trade date"),dates[1:],index=len(dates)-2,key="xfe_"+chosen)
        top=left.number_input(tr("持股數","Holdings"),1,int(table.symbol.nunique()),min(2,int(table.symbol.nunique())))
        fee=right.number_input(tr("每邊成本（基點）","One-way cost (basis points)"),0.,100.,10.)
        st.caption(tr("使用收市後排名，下一交易日開市等權買入、收市賣出。最多 120 日。年報截面只有一個訊號日。","Rank after close, buy equal weights next open and exit at close; up to 120 sessions. Annual-report inputs cover one signal date."))
        if st.button(tr("執行並保存歷史回測","Run and save historical backtest"),disabled=not spec,key="xf_run"):
            r=ext.study(table,spec,start,end,top,fee)
            st.success(f"{r['return_pct']:+.2f}% · "+ext.save_result(raw,r))
            st.dataframe(r["days"],hide_index=True)
    except (ValueError,KeyError,RuntimeError,OSError,UnicodeError) as exc:
        st.error(str(exc))

