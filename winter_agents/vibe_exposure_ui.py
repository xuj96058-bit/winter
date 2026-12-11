"""Point-in-time equity exposure from direct positions and dated ETF disclosures."""
from datetime import datetime, timezone
import json
import sqlite3
import streamlit as st
from .chat_ui import tr
from . import vibe_exposure as exposure

ERRORS=(ValueError,RuntimeError,OSError,KeyError,TypeError,sqlite3.Error)


def _render(result):
    labels={"exceeded":tr("已披露單一證券超限","Disclosed security exceeds limit"),
            "uncertain":tr("未分類部分可能令單一證券超限","Unclassified exposure could breach the limit"),
            "within":tr("單一證券在研究限額內","Single-security weights within research limit")}
    st.write(labels[result["status"]])
    st.caption(tr("截至 UTC 日終","As of end of UTC day")+" "+result["as_of"]+"　"+
               tr("單一證券限額","Single-security limit")+f" {result['name_limit_pct']:g}%")
    st.dataframe([{tr("已辨識股票","Identified equities"):f"{result['known_equity_pct']:.4f}%",
                   tr("獨立現金持倉","Direct cash"):f"{result['cash_pct']:.4f}%",
                   tr("未分類資產","Unclassified"):f"{result['unclassified_pct']:.4f}%"}],
                  hide_index=True,alt=tr("總資產的曝險分配","Allocation of total portfolio value"))
    if result["rows"]:
        st.dataframe([{tr("證券","Security"):r["symbol"],
                       tr("直接 %","Direct %"):round(r["direct_pct"],6),tr("經 ETF %","Through ETFs %"):round(r["via_fund_pct"],6),
                       tr("合計 %","Total %"):round(r["total_pct"],6),
                       tr("間接曝險明細","Indirect exposures"): ", ".join(f"{symbol} {w:.4f}%" for symbol,w in r["by_fund"].items()) or "—"}
                      for r in result["rows"]],hide_index=True,alt=tr("每隻股票的直接與間接曝險","Direct and indirect exposure per security"))
    if result["funds"]:
        st.dataframe([{tr("ETF","ETF"):r["fund"],tr("持股日","Holdings date"):r["holdings_date"],
                       tr("可用日","Available date"):r["available"],tr("未分類佔組合 %","Unclassified % of portfolio"):round(r["unknown_pct"],6),
                       tr("資料版本","Source version"):r["snapshot_id"],tr("來源","Source"):r["source"]} for r in result["funds"]],
                     hide_index=True,alt=tr("各基金採用的資料日期和版本","Dated fund holdings disclosures used"))
    st.caption(tr("權重均佔整個組合。披露不足、基金內現金、衍生工具及已識別的巢狀基金列為未分類。同一股票代碼的持倉合計，發行人的不同股份類別各自計算。",
                  "Weights are percentages of the entire portfolio. Undisclosed assets, fund cash, derivatives and identified nested funds are unclassified. Identical tickers aggregate. Different share classes of one issuer remain separate."))
    if "id" in result:st.text(result["id"])


def show_exposure():
    st.subheader(tr("直接持股及 ETF 成分曝險","Direct holdings and ETF look-through"),anchor=False)
    mode=st.segmented_control(tr("持股曝險研究","Holdings analysis"),["calculate","sources","history"],
         required=True,default="calculate",key="vx_mode",format_func=lambda k:{"calculate":tr("組合分析","Portfolio analysis"),
         "sources":tr("成分資料","Holdings disclosures"),"history":tr("已保存分析","Saved analyses")}[k])
    try:
        if mode=="history":
            reports=exposure.history("EXP")
            if not reports:st.info(tr("尚未保存曝險分析。","There are no saved exposure analyses."));return
            by_id={r["id"]:r for r in reports}
            choice=st.selectbox(tr("研究版本","Analysis version"),list(by_id),
                format_func=lambda k:f"{by_id[k]['as_of']} · {by_id[k]['recorded_at'][:19]} · {k[-8:]}")
            _render(by_id[choice])
        elif mode=="sources":
            st.caption(tr("QQQ 採用 Invesco 的股票佔淨資產百分比。首次封存時的 UTC 日期作為保守的可用日。","QQQ uses Invesco equity weights as a percentage of NAV. The first archived UTC date is the conservative date of availability."))
            if st.button(tr("查詢 Invesco 並封存 QQQ 版本","Refresh and archive QQQ from Invesco"),key="vx_refresh"):
                with st.spinner(tr("讀取公開持股…","Fetching public holdings…")):
                    data=exposure.capture_qqq(refresh=True)
                st.success(tr("已封存持股","Disclosure archived")+" · "+data["holdings_date"])
            with st.form("vx_import"):
                blob=st.text_area(tr("自訂 ETF 的已披露股票 CSV","Disclosed equity holdings CSV for any ETF"),height=120,
                                  placeholder="etf,symbol,weight_pct,as_of,published_at,source\nFUND,AAPL,8,2026-03-31,2026-04-15,Issuer report")
                st.caption(tr("每個版本只填同一來源已披露的股票及其佔基金淨資產百分比，published_at 填資料實際公開日。","Enter disclosed equities and their percentages of fund NAV. Each version uses one source and its actual publication date."))
                submit=st.form_submit_button(tr("保存成分版本","Archive holdings versions"))
            if submit:
                records=exposure.import_csv(blob)
                st.success(tr(f"已核對 {len(records)} 份持股。",f"Verified {len(records)} holdings disclosures."))
            sources=exposure.history("ETF")
            if sources:
                st.dataframe([dict(ETF=x["fund"],**{tr("持股日","Holdings date"):x["holdings_date"],
                  tr("可用日","Available date"):x["available"],tr("股票數","Equities"):len(x["weights"]),
                  tr("來源","Source"):x["source"],tr("版本","Version"):x["id"]}) for x in sources],hide_index=True,
                  alt=tr("已封存的 ETF 披露版本","Archived ETF disclosure versions"))
        else:
            st.caption(tr("示例為直接持有 AAPL 10%、QQQ 60% 及現金 30%。可輸入其他長倉，以組合市值的百分比表示。","The example holds 10% AAPL, 60% QQQ and 30% cash. Enter other long positions as percentages of portfolio value."))
            with st.form("vx_research"):
                positions=st.text_area(tr("研究持倉 CSV","Research positions CSV"),"kind,symbol,weight_pct\nequity,AAPL,10\nfund,QQQ,60\ncash,USD,30",height=120)
                cutoff=st.date_input(tr("研究日期（UTC 日終）","Research date (UTC end of day)"),datetime.now(timezone.utc).date())
                limit=st.number_input(tr("單一證券研究限額 %","Single-security research limit %"),min_value=.01,max_value=100.,value=20.)
                save=st.checkbox(tr("將這次輸入與結果保存於本機研究紀錄","Save these inputs and results in local research history"),value=False)
                go=st.form_submit_button(tr("合計直接與間接曝險","Calculate direct and indirect exposure"))
            if go:
                st.session_state.pop("vx_result",None)
                st.session_state["vx_result"]=exposure.analyze(positions,cutoff.isoformat(),limit,save=save)
            if receipt:=st.session_state.get("vx_result"):_render(receipt)
    except ERRORS as exc:
        st.warning(tr("未能核對這份曝險研究。","Unable to verify this exposure analysis.")+" "+str(exc))
