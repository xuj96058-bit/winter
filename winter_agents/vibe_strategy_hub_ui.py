"""Bilingual Winter views for local historical Vibe research."""
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
from zipfile import BadZipFile

import streamlit as st
from .chat_ui import tr
from . import vibe_strategy_hub as hub
from . import vibe_strategy_hub_store as store

ERRORS=(ValueError,TypeError,KeyError,IndexError,RuntimeError,OSError,BadZipFile,subprocess.TimeoutExpired,sqlite3.Error)


def _pick(prefix, include_single=False, result=None):
    choices=hub.candidates(include_single)
    selected=result.get("id") if isinstance(result,dict) else result
    if selected is None:
        if not choices:
            st.info(tr("請先在策略部保存歷史因子研究。","Save a historical factor study first."))
            return None
        selected=st.selectbox(tr("策略研究版本","Historical study version"),list(choices),
                              format_func=choices.get,key=prefix+"_version")
    try:
        r=hub.load(selected)
    except ERRORS as exc:
        st.error(str(exc))
        return None
    labels=hub.periods(r)
    period=st.selectbox(tr("研究期間","Study period"),range(len(labels)),format_func=labels.__getitem__,
                        key=prefix+"_period_"+selected)
    return r,period


def _action(label, key, compute):
    if st.button(tr(*label),key=key+"_run"):
        st.session_state.pop(key,None)
        try:
            with st.spinner(tr("正在計算歷史研究","Computing historical study")):
                st.session_state[key]=compute()
        except ERRORS as exc:
            st.error(str(exc))
    return st.session_state.get(key)


def show_decay():
    st.subheader(tr("因子與組合訊號衰減","Factor and signal decay"),anchor=False)
    st.caption(tr("在每次調倉比較因子排名與各標的其後可觀察持有期回報。Vibe 以最早五次及最近五次排名相關計算基準與近期平均。",
                  "Each rebalance compares factor ranks with subsequent holding-period returns. Vibe uses the earliest five and latest five rank correlations for the two averages."))
    pick=_pick("vibe_decay",True)
    if not pick:return
    r,period=pick
    components=["blend"]+[v["id"] for v in r.get("spec",{}).get("factors",[])]
    comp=st.selectbox(tr("訊號","Signal"),components,format_func=lambda x:tr("整體排名","Overall ranking") if x=="blend" else x,
                      key="vibe_decay_signal_"+r["id"])
    hist=_action(("計算衰減檢查","Run decay check"),f"vibe_decay_{r['id']}_{period}_{comp}",lambda:hub.decay(r["id"],period,comp))
    if not hist:return
    rows=hist["series"];last=rows[-1]
    labels={"healthy":("健康","Healthy"),"warning":("警示","Warning"),"decayed":("衰減","Decayed"),
            "critical":("嚴重","Critical"),"insufficient_data":("觀察不足","Insufficient history")}
    st.write(tr("最近一次評級","Latest rating")+" · "+tr(*labels[last["rating"]]))
    if last["ic_ratio"] is None:
        st.caption(tr("衰減比值需正數基準和兩段互不重疊的五次觀察。","The decay ratio needs a positive baseline and two separate sets of five observations."))
    st.line_chart({tr("排名相關","Rank IC"):[x["ic"] for x in rows],
                   tr("最近五次平均","Trailing five mean"):[x["rolling_ic_mean"] for x in rows],
                   tr("觀察期末","Observation end"):[x["end"] for x in rows]},x=tr("觀察期末","Observation end"))
    st.dataframe([{tr("訊號日","Signal date"):x["signal_date"],tr("觀察期末","Observation end"):x["end"],
                   tr("標的數","Securities"):x["n"],"Rank IC":x["ic"],tr("最初五次平均","First-five mean"):x["baseline_ic_mean"],
                   tr("近期平均","Recent mean"):x["rolling_ic_mean"],tr("近期／基準","Recent / baseline"):x["ic_ratio"],
                   "IR":x["rolling_ir"],tr("正相關比例","Positive fraction"):x["ic_positive_ratio"],
                   tr("評級","Rating"):tr(*labels[x["rating"]])} for x in rows],hide_index=True)
    if hist["skipped"]:st.caption(tr("不可計算的日期","Unusable observations")+" · "+", ".join(hist["skipped"]))


def show_journal():
    st.subheader(tr("交易日誌與影子規則","Trade journal and shadow rules"),anchor=False)
    st.caption(tr("選擇本機成交明細，按下分析後以 Vibe 先進先出配對。通用 CSV 可用 datetime、symbol、side、quantity、price 及 fee 欄。時間以匯出檔內時區解讀。",
          "Select a local execution journal and press Analyze for Vibe FIFO matching. Generic CSV accepts datetime, symbol, side, quantity, price and fee. Timestamps use the export’s clock."))
    file=st.file_uploader(tr("上傳成交明細","Upload executions"),type=["csv","xlsx","xls"],max_upload_size=4,key="vibe_private_journal")
    if file is None:
        st.session_state.pop("vibe_uploaded_journal_analysis",None)
        return
    blob=file.getvalue()
    prices=st.file_uploader(tr("另選美股收市價 CSV 以重測持有期（date、symbol、close）",
                            "Optional US closing prices CSV to retest holding periods (date, symbol, close)"),
                            type=["csv"],max_upload_size=4,key="vibe_journal_closes")
    closes=prices.getvalue() if prices else None
    fingerprint=sha256(blob).hexdigest()+"-"+sha256(closes or b"").hexdigest()
    key="vibe_uploaded_journal_analysis"
    # At most one uploaded journal report is retained in this browser session.
    if st.session_state.get(key,{}).get("fingerprint")!=fingerprint:
        st.session_state.pop(key,None)
    if st.button(tr("分析及重測上傳日誌","Analyze uploaded journal and retest"),key="vibe_journal_submit"):
        try:
            with st.spinner(tr("正在配對成交與檢驗規則","Pairing executions and testing rules")):
                report=hub.journal(blob,Path(file.name).suffix.lower(),closes)
            st.session_state[key]=dict(fingerprint=fingerprint,report=report)
        except ERRORS as exc:
            st.error(str(exc))
    state=st.session_state.get(key)
    if not state:return
    r=state["report"]
    st.write(tr("已辨識的格式","Detected format")+f" · {r['format']}   "+tr("成交筆數","Execution records")+f" · {r['fills']}")
    st.dataframe([{tr("結算貨幣","Currency"):p["currency"],tr("已配對回合","FIFO matches"):p["total_roundtrips"],
                   tr("勝率","Win rate"):None if p["win_rate"] is None else f"{p['win_rate']:.1%}",tr("累計損益","Total P&L"):p["total_pnl"],
                   tr("股息","Cash dividends"):p["total_dividends"],tr("平均持有日數","Average holding days"):p["avg_holding_days"]} for p in r["profiles"]],hide_index=True)
    if r.get("behavior"):
        st.dataframe([{tr("行為指標","Behavior metric"):k,tr("程度","Severity"):v} for k,v in r["behavior"].items()],hide_index=True)
    st.caption(tr("按交易日期以前 70% 訓練，以之後進場的已平倉交易重測。回合內損益已計入日誌費用。跨越分界的回合獨立列出。",
                  "The earliest 70% of execution dates form training. Later completed entries are the retest. Matched P&L includes recorded fees. Boundary-spanning lots are counted separately."))
    if r["cutoff"]: st.write(tr("重測起始日","Retest from")+f" · {r['cutoff']}　"+tr("跨期回合","Boundary lots")+f" · {r['crossing']}")
    if not r["rules"]:
        st.info(tr("Vibe 提取規則需要至少五個在訓練段內已平倉的盈利回合。","Vibe needs at least five profitable round trips closed inside training to extract rules."))
        return
    st.dataframe([{tr("規則","Rule"):x["id"],tr("市場","Market"):x["market"],tr("入場小時","Entry hours"):f"{x['hour_min']:02d}–{x['hour_max']:02d}",
                   tr("支持範例","Training support"):x["support"],tr("學得的持有日數範圍","Learned holding-day range"):str(x["native_holding_range"])} for x in r["rules"]],hide_index=True)
    if r["test"]:
        st.caption(tr("入場規則重測沿用日誌中實際出場價和股數。","Entry-rule retest uses recorded quantities and actual exits."))
        st.dataframe([{tr("規則","Rule"):x["rule"],tr("幣別","Currency"):x["currency"],tr("符合回合","Retained matches"):x["filtered"]["n"],
                       tr("規則損益","Rule P&L"):x["filtered"]["pnl"],tr("同期回合","All matches"):x["all"]["n"],
                       tr("同期損益","All P&L"):x["all"]["pnl"]} for x in r["test"]],hide_index=True)
    else:
        st.caption(tr("測試期尚無已平倉回合。","The test window has no closed round trips."))
    if r.get("exits"):
        st.caption(tr("美股持有期重測沿用後段日誌的入場價與數量。取所學日數範圍中點，入場日計第一個交易日，於指定日以提供的收市價離場。每邊佣金及滑點各計 5／10 基點，價格須跟入場價使用同一股數口徑。",
                      "US holding-period retests use the later journal entries and quantities. Exit at the supplied close of the midpoint holding session, counting entry as session one. Commission and slippage each cost 5/10 bps per side. Closing prices must use the same share basis as entries."))
        st.dataframe([{tr("規則","Rule"):x["rule"],tr("幣別","Currency"):x["currency"],tr("持有日數","Sessions held"):x["hold_sessions"],
                       tr("有價可重測","Priced lots"):x["tested"],tr("缺收市價","Missing closes"):len(x["missing"]),
                       tr("超越日誌末日","Past end"):x["beyond_end"],tr("一般成本損益","Standard-cost P&L"):x["base_pnl"] if x["tested"] else None,
                       tr("雙倍成本損益","Double-cost P&L"):x["double_pnl"] if x["tested"] else None} for x in r["exits"]],hide_index=True)


def show_validation(result=None):
    st.subheader(tr("已確認草稿的逐段驗證","Walk-forward for confirmed drafts"),anchor=False)
    st.caption(tr("用所選期間比較 0、0.80、0.85、0.90 四個平均分門檻。Vibe 以訓練期一般成本回報選門檻，再鎖定門檻測下一段。尾段另作歷史留出檢查。",
                  "Compare four mean-score thresholds of 0, 0.80, 0.85 and 0.90. Vibe selects on standard-cost training return and freezes each choice before testing the next segment. The final dates form a historical holdout."))
    pick=_pick("vibe_generic_validation",False,result)
    if not pick:return
    r,period=pick
    with st.expander(tr("固定門檻留現金回放","Fixed-threshold cash replay")):
        cutoff=st.segmented_control(tr("平均排名分數門檻","Average ranked score threshold"),[0.,.8,.85,.9],
                                    default=.85,key="generic_fixed_cutoff_"+r["id"])
        if cutoff is not None:
            fixed=_action(("回放固定門檻","Replay fixed threshold"),f"generic_fixed_{r['id']}_{period}_{cutoff}",
                          lambda:hub.fixed(r["id"],period,cutoff))
            if fixed:
                st.dataframe([{tr("門檻","Threshold"):x["threshold"],
                               tr("成本","Costs"):tr("一般","Standard") if x["case"]=="base" else tr("雙倍","Double"),
                               tr("入場訊號","Entry signals"):x["entry_signals"],tr("扣費回報 %","Net return %"):x["return_pct"],
                               tr("收市最大回撤 %","Closing drawdown %"):x["eod_max_drawdown_pct"]} for x in fixed["rows"]],hide_index=True)
                st.caption(tr("門檻零在每個原訂調倉日入場。跨日策略計入期末變現成本。",
                              "Zero enters at each original rebalance. Rotation includes terminal liquidation costs."))
    out=_action(("執行逐段驗證","Run walk-forward study"),f"vibe_validation_{r['id']}_{period}",lambda:hub.validation(r["id"],period))
    if out and st.button(tr("保存逐段驗證","Save walk-forward study"),key=f"vibe_wf_save_{r['id']}_{period}"):
        try:
            with st.spinner(tr("正在核實並保存研究","Verifying and saving research")):
                saved=store.save(r["id"],period,out)
            st.success(tr("已保存研究","Saved study")+" · "+saved["id"])
        except ERRORS as exc:st.error(str(exc))
    with st.expander(tr("開啟已保存研究及送風控","Open saved research and submit to Risk"),on_change="rerun") as saved_box:
        if saved_box.open:
            _saved_validation(r["id"])
    if not out:return
    _validation_result(out)


def _validation_result(out):
    st.write(tr("每次排名取首幾隻","Ranked basket size")+f" · {out['top_k']}　"+tr("研究期間","Study window")+" · "+out["period"])
    st.caption(tr("每段由現金開始、期末計平倉成本。跨日策略按草稿原定調倉日換倉，空倉期現金利息為零。每個留出段均屬回看歷史。",
                  "Each segment starts flat and includes closing costs. Rotation trades on the draft’s rebalance dates. Idle cash earns zero. All evaluation periods use historical observations."))
    st.dataframe([{tr("階段","Phase"):tr("最終留出","Final holdout") if f["kind"]=="final" else tr("逐段驗證","Validation"),
                   tr("訓練截至","Train through"):f["train_end"],tr("測試期間","Test dates"):f["start"]+" – "+f["end"],
                   tr("門檻","Threshold"):f["threshold"],tr("入場訊號次數","Entry signals"):f["filtered"]["base"]["entry_signals"],
                   tr("一般成本回報 %","Standard net return %"):f["filtered"]["base"]["return_pct"],
                   tr("雙倍成本回報 %","Double-cost net return %"):f["filtered"]["double"]["return_pct"],
                   tr("每次入場一般成本 %","Always / standard %"):f["always"]["base"]["return_pct"],
                   tr("每次入場雙倍成本 %","Always / double %"):f["always"]["double"]["return_pct"]} for f in out["folds"]],hide_index=True)
    st.caption(tr("研究計劃指紋","Sealed plan")+" · "+out["plan_sha256"])


def _saved_validation(result_id):
    try:
        items=store.history("VWF",result_id)
        if not items:
            st.info(tr("尚未保存逐段驗證。","No saved walk-forward versions."))
            return
        labels={i["id"]:i["period"]+" · "+i["created_at"][:19]+" · "+i["id"][-8:] for i in items}
        key=st.selectbox(tr("已保存研究","Saved study"),list(labels),format_func=labels.get,key="vibe_wf_saved_"+result_id)
        saved=store.load(key)
        _validation_result(saved)
        if st.button(tr("送風控保存歷史複核","Save historical Research Lab risk review"),key="vibe_wf_risk_"+key):
            with st.spinner(tr("正在核對金額與各段收市淨值","Checking capital and closing NAV for each period")):
                record=store.review(key)
            _risk_result(record)
    except ERRORS as exc: st.error(str(exc))


def _risk_result(record):
    st.write(tr("超過收市回撤限額","Closing drawdown exceeded the limit") if record["status"]=="exceeded"
             else tr("已觀察收市回撤在限額內","Observed closing drawdown is within the limit"))
    st.caption(tr("研究本金（美元）","Research capital (USD)")+f" · {record['budget_usd']:,.0f}　"+
               tr("最大已觀察收市回撤","Largest observed closing drawdown")+f" · {record['worst_close_drawdown_pct']:.2f}%　"+
               tr("限額","Limit")+f" · {record['limit_pct']:.2f}%")
    st.caption(tr("複核範圍為封存回測各段及接續的收市淨值。交易權限須另行處理。",
                  "The review covers closing NAV within and across the archived segments. Trading permission is separate."))
    st.text(record["id"])


def show_validation_risk_history():
    st.subheader(tr("逐段驗證的歷史風控複核","Historical risk reviews of walk-forward runs"),anchor=False)
    try:
        items=store.history("VWR")
        if not items:
            st.info(tr("尚未有逐段研究送交複核。","No walk-forward research review has been submitted."))
            return
        labels={r["id"]:r["period"]+" · "+r["id"][-8:] for r in items}
        selected=st.selectbox(tr("逐段驗證複核版本","Walk-forward review version"),list(labels),format_func=labels.get,key="vibe_wf_risk_h")
        _risk_result(store.load(selected))
    except ERRORS as exc:st.error(str(exc))

