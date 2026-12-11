"""Standing checks on newly saved local factor evidence."""
import sqlite3
import subprocess
import streamlit as st
from .chat_ui import tr
from . import vibe_strategy_hub as hub,vibe_decay_watch as watch

ERRORS=(ValueError,OSError,KeyError,TypeError,IndexError,RuntimeError,subprocess.TimeoutExpired,sqlite3.Error)


def _score(x):
    return "—" if x is None else f"{x:.3f}"


def _periodic():
    for config in watch.watches():
        if config["auto"] and config["active"]:
            try:
                changed=watch.scan(config["id"])
                if changed:st.caption(tr("新研究已納入監察","Updated from newly available research")+" · "+config["id"][-8:])
            except ERRORS as exc:st.warning(str(exc)[:350])


def watch_tick():
    """Mount once in the open Winter workbench when at least one watch opts in."""
    if any(w["auto"] and w["active"] for w in watch.watches()):
        st.fragment(run_every=60)(_periodic)()


def show_watch():
    st.subheader(tr("持續監察因子衰減","Standing factor decay watches"))
    st.caption(tr("選擇起始研究後，Winter 固定最早五次排名相關的平均值。後續兼容研究涵蓋新的持有期時，只加入未觀察過的期間。","Winter fixes the baseline at the first five rank correlations. Later compatible studies extend the watch with newly observed, non-overlapping holding periods."))
    try:
        with st.expander(tr("建立監察","Create watch")):
            choices=hub.candidates(True)
            if choices:
                rid=st.selectbox(tr("起始研究","Baseline study"),list(choices),format_func=choices.get,key="dw_source")
                study=hub.load(rid);periods=hub.periods(study)
                period=st.selectbox(tr("起始研究期間","Baseline study period"),range(len(periods)),format_func=periods.__getitem__,key="dw_period_"+rid)
                components=["blend"]+[f["id"] for f in study.get("spec",{}).get("factors",[])]
                comp=st.selectbox(tr("追蹤訊號","Signal to watch"),components,format_func=lambda k:tr("整體排名","Overall rank") if k=="blend" else k,key="dw_comp_"+rid)
                limit=st.number_input(tr("近期五次平均／基準低於此值時提示","Alert when trailing five / baseline falls below"),.05,2.,.5,.05,key="dw_limit")
                auto=st.checkbox(tr("Winter 工作台開啟時自動檢查新研究","Check new studies while Winter's workbench is open"),key="dw_auto_new")
                if st.button(tr("建立持續監察","Create standing watch"),key="dw_add"):
                    saved=watch.create(rid,period,comp,limit,auto)
                    st.success(tr("已保存","Saved")+" · "+saved[-8:])
            else:st.info(tr("先在策略部保存因子研究。","Save a historical factor study first."))
        configs=watch.watches()
        if not configs:return
        by={w["id"]:w for w in configs}
        key=st.selectbox(tr("已保存監察","Saved watches"),list(by),format_func=lambda k:by[k]["component"]+" · "+by[k]["baseline_label"]+" · "+k[-8:],key="dw_selected")
        cfg=by[key]
        st.caption(tr("基準首個訊號／第五個持有期期末","First baseline signal / fifth holding-period end")+" · "+cfg["baseline_first"]+" / "+cfg["baseline_fifth"])
        st.write(tr("基準排名相關","Baseline rank IC"),_score(cfg["baseline_mean"]),tr("比值門檻","Ratio limit"),_score(cfg["limit"]))
        if cfg["baseline_mean"]<=0:
            st.info(tr("起始五次觀察平均為零或負數。此版本只保存排名相關觀察，比值暫無法判讀。","This baseline mean is zero or negative. The watch retains rank IC observations and leaves the ratio unavailable."))
        cols=st.columns(2)
        with cols[0]:
            if st.button(tr("暫停監察","Pause watch") if cfg["active"] else tr("恢復監察","Resume watch"),key="dw_toggle"):
                watch.configure(key,not cfg["active"],cfg["auto"]);st.rerun()
        with cols[1]:
            if st.button(tr("關閉自動檢查","Disable automatic check") if cfg["auto"] else tr("啟用自動檢查","Enable automatic check"),key="dw_auto"):
                watch.configure(key,cfg["active"],not cfg["auto"]);st.rerun()
        if st.button(tr("立即掃描新研究","Check new studies now"),key="dw_scan",disabled=not cfg["active"]):
            n=len(watch.scan(key));st.caption(tr("新增檢查","New checks")+" · "+str(n))
        hist=watch.findings(key)
        labels={"alert":tr("低於門檻","Below threshold"),"within_limit":tr("在門檻內","Within limit"),"insufficient":tr("觀察不足或基準非正數","Insufficient or nonpositive baseline")}
        st.dataframe([{tr("最新觀察日","Last observation"):r["last_end"],tr("狀態","State"):labels[r["status"]],
                        tr("近期／基準","Recent / baseline"):_score(r["ratio"]),tr("新增觀察數","New observations"):r["new_observations"],
                        tr("本期跌穿門檻日期","New downward crossings"):", ".join(r.get("new_breach_dates",[])),
                        tr("執行時間 UTC","Checked UTC"):r["checked_at"],tr("來源研究","Source study"):r["source_id"]}
                      for r in hist],hide_index=True)
    except ERRORS as exc:
        st.error(str(exc)[:350])

