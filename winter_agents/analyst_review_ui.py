"""Research desk. Re-open signed-off calculations and monitor forecasts separately."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
import streamlit as st

from early_winter.analyst_roster import ANALYST_PROFILES
from early_winter.analyst_track import analyst_track_report, sync_analyst_track
from .chat_ui import tr as t
from .native_research import RUNS, KNOWLEDGE, _verified_evidence_data, _RUN_ID
from .analyst_finance_report import quality_section, section

_HK=timezone(timedelta(hours=8))
_ERRORS=(OSError,sqlite3.Error,ValueError,TypeError,KeyError,OverflowError,RecursionError)


def _name(key):
    return ANALYST_PROFILES.get(key,{}).get("name",key)


def _date(text):
    return datetime.fromisoformat(text.replace("Z","+00:00")).astimezone(_HK).strftime("%Y-%m-%d %H:%M")


def _scoreboard(report):
    c=report["counts"]
    with st.container(horizontal=True):
        for k,label in (("prospective",t("前瞻登記","Prospective")),("archive",t("歷史匯入","Historical")),
                        ("pending",t("未到期","Pending")),("due",t("到期待補價","Awaiting prices")),
                        ("scored",t("方向已核對","Scored"))):
            st.metric(label,c[k],border=True)
    st.caption(t("上方為全部紀錄，含中性、更正和重複紀錄。只統計方向明確且到期可驗證的預測。",
                 "Totals include neutral, revised and duplicate records. Only verified mature directional forecasts are scored."))
    if not c["total"]:
        st.info(t("完成含個股分析師意見的深度研判後會自動登記。可用上方按鈕匯入過往報告。",
                  "New company reviews register automatically. Use the button above to import older research."))
        return
    choices={"prospective":t("前瞻登記","Prospective"),"archive":t("歷史匯入","Historical")}
    origin=st.segmented_control(t("登記方式","Registration"),list(choices),format_func=choices.get,
                     default="prospective" if c["prospective"] else "archive",required=True,key="analyst-origin")
    records=[r for r in report["records"] if r["origin"]==origin]
    if origin=="archive":
        st.info(t("舊報告僅作回溯對照。沒有原定期限的歷史意見不補填期限。","Retrospective comparison only. Missing historical horizons stay unscored."))
    if not records:
        st.caption(t("此類尚無評閱。","No reviews in this cohort."))
        return
    groups={"analysts":t("按分析師","Analyst"),"by_confidence":t("信心校準","Confidence"),
            "by_regime":t("市場環境","Regime"),"by_horizon":t("期限","Horizon"),"by_direction":t("方向","Signal")}
    group=st.selectbox(t("分組","Group by"),list(groups),format_func=groups.get,key="analyst-split")
    selected=report["archive_analysts" if group=="analysts" and origin=="archive" else group]
    vocab={"bullish":t("看多","Bullish"),"bearish":t("看空","Bearish"),"neutral":t("中性","Neutral"),
           "up":t("升市","Up"),"down":t("跌市","Down"),"range":t("橫行","Range"),"unknown":t("未知","Unknown")}
    rows=[]
    for a in selected:
        if a.get("origin",origin)!=origin:
            continue
        field={"by_horizon":"horizon_days","by_confidence":"confidence_band","by_direction":"signal","by_regime":"regime"}.get(group)
        band=a.get(field)
        row={t("分析師","Analyst"):_name(a["analyst"])}
        if field:
            row[groups[group]]=vocab.get(band,band)
        if group=="by_horizon":
            row[t("設定","Source")]=a["horizon_source"]
        row.update({t("總數","Total"):a["total"],t("已評分","Scored"):a["scored"],t("命中","Hits"):a["hits"],
                    t("失誤","Misses"):a["misses"],t("命中率 %","Hit %"):a["hit_rate_pct"],
                    t("方向調整超額（百分點）","Signed excess pp"):a["mean_signed_excess_pp"],
                    t("樣本","Sample"):t("不足","Limited") if a["sample_status"]=="insufficient" else t("可描述","Descriptive")})
        rows.append(row)
    st.dataframe(rows,hide_index=True,alt=t("分組預測表現","Grouped forecast results"))
    st.caption(t("每組至少 20 筆已評分且跨 5 個入場日才列比率。信心分數只用於分組，不能視為勝率。重疊期間的結果可能相關。",
                 "Rates need 20 scored cases over 5 distinct entry dates. Confidence is ordinal. Overlapping periods may be dependent."))
    st.subheader(t("逐筆核對","Forecast log"))
    statuses={None:t("全部","All"),"miss":t("只看失誤","Misses"),"pending":t("未到期","Pending"),
              "due":t("待補行情","Awaiting prices"),"unscored":t("不計分","Excluded"),"scored":t("已計分","Scored"),
              "observed":t("中性觀察","Neutral observation")}
    chosen=st.selectbox(t("核對狀態","Status"),list(statuses),format_func=statuses.get,key="analyst-status")
    details=[]
    reasons={"not_mature":t("尚未到期","Not mature"),"wrong_direction":t("方向錯誤","Wrong direction"),
             "duplicate_window":t("重複窗口","Duplicate"),"superseded":t("已更正","Revised"),
             "flat":t("價格持平","Flat"),"missing_horizon":t("缺期限","Missing horizon"),
             "direction_hit":t("方向正確","Correct"),"neutral_no_direction":t("中性","Neutral"),
             "awaiting_verified_closes":t("缺可驗證收市價","Awaiting verified closes")}
    for r in records:
        if chosen and not (r["status"]==chosen or chosen=="miss" and r.get("hit") is False):
            continue
        details.append({t("出稿時間（香港）","Issued (HK)"):_date(r["completed_at"]),t("分析師","Analyst"):_name(r["analyst"]),
          t("標的","Ticker"):r["ticker"],t("方向","View"):vocab.get(r["signal"],r["signal"]),
          t("信心","Confidence"):r["confidence"],t("交易日數","Sessions"):r["horizon_days"],
          t("起日","Entry"):r["entry_date"],t("到期","Due"):r["due_date"],
          t("核對","Review"):reasons.get(r["reason"],r["reason"]),t("標的 %","Return %"):r.get("return_pct"),
          "QQQ %":r.get("benchmark_return_pct"),t("超額（百分點）","Excess pp"):r.get("excess_pp"),"ID":r["id"][:12]})
    if details:
        st.dataframe(details,hide_index=True,alt=t("評閱明細","Individual analyst reviews"))
    else:
        st.caption(t("沒有符合條件的評閱。","No matching reviews."))
    st.download_button(t("匯出本組核對紀錄","Export cohort evidence"),json.dumps(records,ensure_ascii=False,indent=2),
                       "Winter-"+origin+".json","application/json",key="analyst-download",on_click="ignore")


def _track():
    with st.container(horizontal=True,vertical_alignment="bottom"):
        st.subheader(t("分析師往績","Analyst outcomes"))
        sync=st.button(t("匯入及核對到期紀錄","Import and reconcile"),key="analyst-sync",icon=":material/sync:")
    st.caption(t("僅讀取本機研究與行情快照。按鈕會把核對結果寫入獨立的本機紀錄，不會呼叫模型或下單。",
                 "Reconcile saved research against local snapshots. Updates a separate local log. No model calls or trades."))
    try:
        report=(sync_analyst_track if sync else analyst_track_report)(RUNS.parents[2])
    except _ERRORS:
        st.error(t("無法驗證績效紀錄，暫停顯示。請檢查本機檔案及資料版本。","Tracking data could not be verified. Check local files and versions."))
        return
    _scoreboard(report)
    with st.expander(t("計分方法與資料限制","Method and coverage")):
        st.write(t("預測後下一個紐約交易日收市起計，按原定交易日數評估。新評閱未指定期限時使用 63 個交易日的監測期。看多須上漲、看空須下跌，持平計失誤，中性只作觀察。",
                   "From the next New York session close, use the review horizon or 63 sessions for new undated reviews. Up for bullish, down for bearish. Flat misses. Neutral is observed only."))
        st.write(t("超額為標的回報減同期 QQQ，看空的方向調整超額反號。以當時已知的 QQQ 20 日漲跌超過正負 3% 區分升跌市，其餘為橫行。缺資料列未知。",
                   "Excess is return less QQQ. Signed excess reverses bearish calls. QQQ trailing 20-session moves beyond ±3% identify rising and falling regimes when available at issue."))
        if report.get("diagnostics"):
            st.json(report["diagnostics"])


def _model_detail(record):
    v=record["values"]
    if v.get("assumptions"):
        st.caption(t("模型輸入按小數表示比率，例如 0.09 代表 9%。","Driver rates are fractions, e.g. 0.09 is 9%."))
        st.json(v["assumptions"],expanded=True)
    if record["kind"]=="statements":
        keys=[("revenue","營收"),("ebit","營業利潤"),("net_income","淨利"),("eps","每股盈利"),("cfo","營運現金流"),
              ("cfi","投資現金流"),("cff","融資現金流"),("cash","現金"),("assets","資產"),("liabilities","負債"),
              ("equity","權益"),("balance_error","資產負債差額"),("cash_error","現金差額"),("funding_gap","資金缺口")]
        st.dataframe([{t("科目","Line"):t(zh,k.upper()),**{y["period"]:y[k] for y in v["years"]}}
                      for k,zh in keys],hide_index=True,height="content",alt=t("逐年三表及勾稽差額","Linked annual forecast and checks"))
    if record["kind"] in ("sotp","peers"):
        st.dataframe(v["parts" if record["kind"]=="sotp" else "peers"],hide_index=True,alt=t("估值明細","Valuation breakdown"))
    st.json(v,expanded=False)


def _recheck(data,folder):
    """Reconcile older reports against their own frozen evidence, without changing the signed result."""
    from early_winter.analyst_checks import evaluate
    records=data.get("finance_records",[])
    sources={s["id"]:s for s in data.get("sources",[])}
    needed={eid for row in records for eid in row["evidence_ids"]}
    for review in data.get("company_reviews",[]):
        needed.update(review.get("evidence_ids",[]))
    for eid in needed:
        if eid not in sources or _verified_evidence_data(folder,sources[eid]) is None:
            raise ValueError("missing_or_modified_evidence")
    if not records or data.get("quality_checks"):
        return {}
    a=data.get("answer") or {}
    body="\n".join(str(a.get(k) or "") for k in ("summary","no_opportunity_reason"))
    result={"A1":dict(evaluate(data.get("question",""),records,body),actor="A1")}
    for r in data.get("company_reviews",[]):
        if r["status"] not in ("reviewed","abstained") or not r.get("review_id"):
            continue
        rows=[row for row in records if row["actor"]==r.get("analyst") and
              row["calculation_id"] in r.get("calculation_ids",[]) and
              set(row["evidence_ids"])<=set(r["evidence_ids"])]
        if rows:
            result[r["review_id"]]=dict(evaluate(r["question"],rows,r.get("reasoning",""),
                                  subject=r.get("ticker","")),actor=r["analyst"])
    return result


def _archive():
    from early_winter.investment_agent import load_public_result
    from early_winter.analyst_disputes import summary
    st.subheader(t("研究底稿","Research files"))
    st.caption(t("選取已完成的深度研判，查閱計算和多空分歧。缺少原始證據時暫停展示。",
                 "Open completed deep research to inspect calculations and disagreements. Missing evidence blocks display."))
    only_open=st.checkbox(t("只列出尚未裁決的分歧","Unresolved disputes only"),key="analyst-open-only")
    files={}
    for path in RUNS.glob("winter-*/result.json"):
        try:
            if (not _RUN_ID.fullmatch(path.parent.name) or path.is_symlink() or path.parent.is_symlink()
                    or path.stat().st_size>16_000_000):
                continue
            raw=json.loads(path.read_bytes())
            if raw.get("status")!="completed" or not (raw.get("finance_records") or raw.get("company_reviews")):
                continue
            visible=load_public_result(path,knowledge_db=KNOWLEDGE)
            if not visible:
                continue
            opened=sum(r["status"]=="open" for r in visible.get("disputes",[]))
            if only_open and not opened:
                continue
            marker=t(f"未決 {opened} · ",f"{opened} open · ") if opened else ""
            files[path.parent.name]=(_date(raw["completed_at"]),marker+str(raw.get("question",""))[:90],path)
        except _ERRORS:
            continue
    if not files:
        st.info(t("暫無可核對的底稿。","No eligible research files yet."))
        return
    choice=st.selectbox(t("選擇研報","Report"),sorted(files,key=lambda k:files[k][0],reverse=True),
                        format_func=lambda k:" · ".join(files[k][:2]),key="review-file")
    data=load_public_result(files[choice][2],knowledge_db=KNOWLEDGE)
    if not data:
        st.warning(t("資料或引用已失效。","Sources or permissions changed."))
        return
    try:
        replay=_recheck(data,files[choice][2].parent)
    except _ERRORS:
        st.error(t("原始證據檔與報告紀錄不符或已缺失，已暫停展示。","Evidence is missing or has changed. Report withheld."))
        return
    if replay:
        st.caption(t("按現有規則事後覆核。原有報告及當時決策不變。","Retrospective checks under current rules. The original decision is unchanged."))
        st.markdown(quality_section(replay,t))
    if data.get("quality_checks"):
        st.markdown(quality_section(data["quality_checks"],t))
    if data.get("disputes"):
        st.markdown(summary(data["disputes"],t))
        for row in data["disputes"]:
            with st.expander(row["dispute_id"]+" · "+t("補證及裁決歷程","Reassessment history")):
                st.json({"history":row["history"],"decisions":row["ruling_history"]})
    records=data.get("finance_records",[])
    if records:
        st.markdown(section(records,t))
        for row in records:
            with st.expander(_name(row["actor"])+" · "+row["kind"]+" · "+row["calculation_id"],on_change="rerun") as box:
                if box.open:
                    _model_detail(row)
        st.download_button(t("匯出計算及證據指紋","Export calculations and source hashes"),
                           json.dumps(records,ensure_ascii=False,indent=2),"Winter-calculations.json",
                           "application/json",on_click="ignore")
    if not data.get("disputes") and not records:
        st.caption(t("這份評閱沒有可核對的計算或分歧。","This review has no eligible calculations or disputes."))
    if data.get("sources"):
        st.dataframe([{k:s.get(k) for k in ("id","title","available_at","url","sha256")} for s in data["sources"]],
                     hide_index=True,alt=t("原始證據索引","Source index"))


def show_review():
    views={"track":t("分析師往績","Analyst outcomes"),"archive":t("計算與分歧","Models and disputes")}
    view=st.segmented_control(t("覆核範圍","Review scope"),list(views),format_func=views.get,default="track",
                              required=True,key="analyst-view")
    if view=="archive":
        _archive()
    else:
        _track()
