"""An independent, native Streamlit console for the US research department."""
from __future__ import annotations

from datetime import datetime
import json
import os
import sqlite3
import time

import streamlit as st

from ..strategy_rsi import report
from . import controller, funding, insights, planner, store

PAGES={"home":"研究概況","fusion":"美股融合研究","history":"策略與回測","topics":"選題佇列","reports":"復盤與日報",
       "science":"數學研究","alpha":"多股票機器學習","sources":"資料與樣本","settings":"設定與授權"}
PHASE={"idle":"尚未啟動","starting":"啟動中","planning":"規劃下一題","sourcing":"核對行情","running":"研究中",
       "resting":"等候下一輪","checking":"檢查中","data":"等候新資料","budget":"等候預算",
       "network":"等候連線","resources":"等候本機資源","quota":"等候下載額度","scanning":"尋找合適樣本",
       "error":"準備恢復","pausing":"正在暫停","paused":"已暫停","stopping":"正在停止","cancelling":"正取消本題",
       "attention":"需要處理","consent":"等候授權"}


def hk(value, *, compact=False):
    if not value:
        return "—"
    dt=datetime.fromisoformat(value) if isinstance(value,str) else datetime.fromtimestamp(value,store.HK)
    return dt.astimezone(store.HK).strftime("%m-%d %H:%M" if compact else "%Y-%m-%d %H:%M:%S")


def go(page, rid=None):
    st.session_state["cr_page"]=page
    if rid:
        st.session_state["cr_target"]=rid


def badge(s):
    label=("已停止" if s["phase"]=="idle" and s["since"] else PHASE.get(s["phase"],"檢查狀態"))
    color="orange" if s["phase"] in ("attention","error","budget","data") else (
          "green" if s["intent"]=="run" else "gray")
    st.badge(label,color=color,icon=":material/adjust:")


def _action(label, action, icon, primary=False):
    if st.button(label,key="cr_action_"+action,type="primary" if primary else "secondary",icon=f":material/{icon}:"):
        try:
            controller.control(action)
        except (ValueError, OSError, sqlite3.Error) as exc:
            st.error(str(exc) if isinstance(exc,ValueError) else "背景服務未能啟動，請檢查本機儲存和程序狀態。")
        else:
            st.rerun()


def _commands(s):
    with st.container(horizontal=True,vertical_alignment="center",gap="small"):
        badge(s)
        if s["intent"]=="off":
            _action("啟動長期研究","start","play_arrow",True)
        if s["intent"]=="pause":
            _action("繼續研究","resume","play_arrow",True)
        if s["intent"]=="run":
            _action("暫停研究","pause","pause")
            if s["current"]:
                _action("取消本題，換下一題","skip","skip_next")
            if not s["current"] and s["phase"] in ("resting","data","scanning","network","resources","error"):
                _action("立即檢查下一題","check","refresh")
        if s["intent"]!="off":
            _action("停止長期研究","stop","stop")
        if s["intent"] in ("run","stop") and s["updated"]<store.now()-25 and s["heartbeat"]<time.time()-60:
            if st.button("恢復背景服務",icon=":material/restart_alt:",key="cr_recover"):
                controller.ensure()
                st.rerun()
        if s["grant_id"] and st.button("撤銷 A3 付費授權",key="cr_revoke_top",icon=":material/lock:"):
            funding.revoke()
            controller.ensure()
            st.rerun()


def _spend(fees):
    with st.container(border=True,gap="small"):
        st.markdown("**研究預算**　·　香港時間")
        for label,spent,held,cap in (("今日 A3",fees["daily"],fees["reserved"],fees["daily_cap"]),
                                     ("本月 A3",fees["month"],fees["pending"],fees["monthly_cap"])):
            st.progress(min(1.,(spent+held)/max(.01,cap)),text=f"{label}　US$ {spent:.4f} / {cap:.2f}")
        shared=fees["shared"]
        st.caption(f"今日預留 US$ {fees['reserved']:.4f}　·　Winter 共用餘額 US$ {shared['available_usd']:.2f}")
        if fees["uncertain"]:
            st.caption(f"本月含 US$ {fees['uncertain']:.4f} 未能確認用量的保守估算。")


def _current(s,last,upcoming):
    with st.container(border=True,gap="small"):
        if last:
            ongoing=bool(s["current"])
            st.markdown(("**目前研究**" if ongoing else "**上一題**")+f"　·　R{last['n']:03}　·　{hk(last['started'],compact=True)}")
            st.text(json.loads(last["plan"])["question"])
            if ongoing:
                st.progress(min(last["stage"]/last["limit_n"],1.),
                            text=f"{last['phase']}　·　已評估 {last['stage']} / {last['limit_n']} 版")
            else:
                st.caption(f"{report.STATUSES.get(last['status'],last['phase'])}　·　共 {last['stage']} 版")
            st.button("查看程式、交易與過程",icon=":material/monitoring:",key="cr_current_detail",
                      on_click=go,args=("history",last["id"]))
        else:
            st.markdown("**第一輪會怎樣進行**")
            st.text("讀取舊研究的開發教訓，選出一個可檢驗的美股問題，鎖定可用樣本，再寫 Python 和回測。")
            st.caption("先做對照，再按虧損原因改版。驗證失敗會保存原因，並重新排下一題。")
            past=insights.previous()
            if past:
                st.divider()
                st.markdown("**最近完成的單次研究**　·　"+past["mode"]+" 模式　·　"+hk(past["created"],compact=True))
                st.text(past["goal"][:150]+("…" if len(past["goal"])>150 else ""))
                st.caption(f"{past['stage']} 版　·　{past['validated']} 版進入驗證　·　"+
                           ("已開啟最終樣本" if past["opened"] else "未開啟最終樣本")+"　·　"+
                           report.STATUSES.get(past["result"],"已完成"))
                st.button("查看上次研究的程式與結果",key="cr_prior_jump",on_click=go,args=("history",past["id"]),icon=":material/history:")
        if upcoming:
            st.divider()
            st.caption("下一題候選　·　"+planner.LANES[upcoming["lane"]])
            st.text(upcoming["plan"]["question"])
            st.caption(upcoming["why"])
            st.button("查看選題依據",on_click=go,args=("topics",),key="cr_topic_jump",icon=":material/list_alt:")


@st.fragment(run_every="5s")
def _home():
    if st.session_state.get("cr_page")!="home":
        st.rerun()
    s,c,last,upcoming,feed=insights.panel()
    cfg=s["config"]
    from ..fusion_research import console as shared
    shared.overview()
    with st.container(border=True,gap="small"):
        _commands(s)
        st.text(cfg["goal"])
        identity=f"OpenAI · {cfg['model']}" if cfg["cloud"] else "本機研究 · 不使用付費模型"
        st.caption(f"{identity}　／　每題最多 {cfg['rounds']} 版　／　回撤門檻 {cfg['max_dd']:g}%　／　僅研究，無下單權限")
        if cfg["science"]:
            access="可檢索公開文獻" if cfg["paper_search"] else "使用本機文獻"
            st.caption(f"自主數學研究　·　{access}　·　公式設計、對照及獨立驗證")
        if s["detail"]:
            if s["phase"] in ("attention","error"):
                st.warning(s["detail"])
            else:
                st.text(s["detail"])
        if s["intent"] in ("run","stop"):
            when=f"　·　預計再檢查 {hk(s['wake'])}" if s["wake"]>store.now() else ""
            st.caption(f"背景心跳 {hk(s['heartbeat'])}{when}　·　香港時間")
            if s["updated"]<store.now()-25 and s["heartbeat"]<time.time()-60:
                st.warning("沒有收到近期心跳，請檢查背景服務。")
        if s["intent"]=="off":
            st.caption("獨立啟動後可關閉網頁。可隨時暫停或停止，不會啟動模擬交易員。")
    with st.container(horizontal=True,gap="small"):
        for label,value in (("完成課題",c["completed"]),("策略版本",c["designs"]),("參與驗證",c["validated"]),
                            ("最終通過",c["passed"]),("待研究",c["queue"])):
            st.metric(label,f"{value:,}",border=True)
    if not c["jobs"] and c["legacy"]:
        st.caption(f"之前已完成 {c['legacy']} 題單次研究。上方只統計這個部門啟動後的成果。")
    a,b=st.columns([3,2],gap="medium")
    with a:
        _current(s,last,upcoming)
    with b:
        _spend(funding.summary())
        if s["resource"]:
            r=s["resource"]
            st.caption(f"上次資源檢查　CPU {r.get('cpu','—')}%　·　可用記憶體 {r.get('ram_gb','—')} GiB　·　磁碟 {r.get('free_gb','—')} GiB")
        st.button("管理目標、資料下載和 API",on_click=go,args=("settings",),key="cr_settings_jump",icon=":material/tune:")
    if s["current"]:
        events=insights.event_log(s["current"])
        st.markdown("**本題最新進度**")
        for event in reversed(events[-5:]):
            st.text(f"{event['time']}　{event['phase']}　{event['note']}")
    if c["closed"] and (recent:=insights.recent()):
        st.markdown("**最近完成與結束的研究**")
        st.dataframe([{"編號":f"R{r['n']:03}","研究問題":r["title"],"方向":planner.LANES[r["lane"]],
                  "策略版本":r["versions"],"參與驗證":r["validated"],"最終樣本":"已開啟" if r["opened"] else "封存",
                  "結果":report.STATUSES.get(r["status"],r["status"]),"常見開發問題":r["issue"] or "—",
                  "覆核時間":hk(r["finished"],compact=True)} for r in recent],
                  hide_index=True,alt="最近十二題的結果、研究方向和失敗原因")
        st.button("查看所有研究與交易紀錄",on_click=go,args=("history",recent[0]["run"]),
                  key="cr_all_results",icon=":material/manage_search:")
    if feed:
        with st.expander("部門活動紀錄",key="cr_recent_feed"):
            for row in feed:
                st.text(f"{hk(row['at'])}　{row['note']}")


def show(*,standalone=False):
    from . import ui_detail, ui_settings
    from ..fusion_research import console as shared
    from ..quant_science import views
    from ..alpha_lab import ui as alpha_ui
    if os.environ.get("WINTER_ISOLATED_TEST")=="1":
        st.warning("隔離測試環境 · 此頁資料不列入正式研究。")
    if standalone:
        st.caption("WINTER　 /　 A3　 /　 美國股票")
    with st.container(horizontal=True,vertical_alignment="center",horizontal_alignment="distribute"):
        st.header("自主量化研究部",anchor=False,width="content")
        st.badge("美股長期研究 · C 模式",icon=":material/biotech:",color="blue")
    st.session_state.setdefault("cr_page","home")
    page=st.pills("長期研究工作區",list(PAGES),format_func=PAGES.get,key="cr_page",required=True,
                  label_visibility="collapsed")
    try:
        {"home":_home,"fusion":shared.show,"history":ui_detail.history,"topics":ui_detail.queue,"reports":ui_detail.reports,
         "science":views.show,"alpha":alpha_ui.render,"sources":ui_settings.inventory,
         "settings":ui_settings.configure}[page or "home"]()
    except (OSError,sqlite3.Error,ValueError,KeyError) as exc:
        if isinstance(exc,ValueError) and not any(k in str(exc) for k in ("sk-","http","\\","Bearer","password","token")):
            st.error(str(exc)[:240])
        else:
            st.error("未能核對研究資料。請先檢查本機檔案及服務狀態。")
