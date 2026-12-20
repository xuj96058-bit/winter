"""Research drill-down. No parameters are applied to a frozen study from this view."""
from __future__ import annotations

import json

import streamlit as st

from ..strategy_rsi import journal, methods, report
from . import insights, planner, store
from .ui import hk, go

STATUS={"queued":"排隊中","shelved":"擱置","retired":"本題已結束","running":"進行中","completed":"通過研究門檻"}


def _memo(r):
    st.markdown("**原本要驗證甚麼**")
    st.text(r["question"])
    st.markdown("**實際觀察與共通失敗**")
    if r.get("common"):
        st.dataframe([{"開發問題":g["issue"],"涉及版本":"、".join(g["versions"])} for g in r["common"]],
                     hide_index=True,alt="跨版本共通問題")
    for x in r.get("observations",[]):
        st.text(x)
    for c in r.get("controlled",[]):
        st.text(f"{c['version']} 對照 V1　淨回報差 {c['net_points']:+.2f} 個百分點　回撤差 {c['drawdown_points']:+.2f} 個百分點　成本差 {c['cost_points']:+.2f} 個百分點")
        if not c.get("comparable",True):
            st.caption("對照中有一版沒有交易，無法判定改動效果。")
        else:
            st.caption("開發期改動符合對照條件。" if c["improved"] else "開發期改動未達對照條件。")
    for k,label in (("technical","資料、程式與成交檢查"),("refuted","已找到的反面證據"),
                    ("unknown","仍不能確定的原因"),("next","下一個可檢驗的方向")):
        st.markdown("**"+label+"**")
        for line in r[k]:
            st.text(line)


def _evidence(doc):
    info=doc.get("assignment")
    if info:
        st.text(info["why"])
        t=info["topic"]
        st.text(t["why"]+" "+t["experiment"])
        st.caption("事前預測　"+t["prediction"])
        st.caption("撤回條件　"+t["falsifier"])
        selected=info["selection"]
        if selected.get("selection"):
            st.caption(f"資料需求　{planner.NEEDS[t['need']]}　·　可供初選 {selected['eligible']} 檔　·　逐檔檢查 {selected.get('inspected','—')} 檔")
        st.caption(f"已參考 {info['briefing']['studies']} 題的開發統計。留出股票為 "+ "、".join(info["selection"]["witness"])+"。")
        if t["parent"]:
            st.caption("起點研究 "+t["parent"])
            if t["parent"].startswith("sr-"):
                st.button("回看起點研究",key="cr_parent_"+doc["id"],on_click=go,args=("history",t["parent"]))
        st.text("樣本日期　"+"　·　".join(
            {"train":"開發","validation":"驗證","final":"最終"}[k]+("為新時期" if v else "與過往時期重疊")
            for k,v in info["calendar_fresh"].items()))
    if doc.get("periods"):
        st.dataframe([{"用途":{"train":"開發","validation":"驗證","final":"最終"}[k],
                       "開始":doc["periods"][k]["start"],"結束":doc["periods"][k]["end"],"交易日":doc["periods"][k]["days"]}
                      for k in ("train","validation","final")],hide_index=True,alt="事先登記的研究日期分段")
    if doc.get("sources"):
        st.dataframe([{"代號":r["symbol"],"來源":r.get("provider","—"),"覆蓋":f"{r['coverage']:.2%}",
                      "缺棒":r.get("missing"),"收盤差異日":r.get("close_gap_days"),
                      "拆股":r.get("corporate_actions",{}).get("splits"),"派息":r.get("corporate_actions",{}).get("dividends"),
                      "指紋":r["fingerprint"][:12]} for r in doc["sources"]],hide_index=True,alt="來源、覆蓋與公司行動")
        for note in doc["sources"][0].get("warnings",[]):
            st.caption(note)
    if doc.get("robustness"):
        record=doc["robustness"]
        st.markdown("**獨立評估**")
        st.text(" ".join(record["reasons"]) or "進階壓力測試通過。")
        st.json(record,expanded=False)
    if doc.get("final"):
        st.markdown("**一次性最終檢查**")
        st.json(doc["final"],expanded=False)
    if doc.get("agenda"):
        idea=doc["agenda"]
        st.markdown("**模型反方意見**")
        st.text(idea.get("critique",idea.get("error","")))
        if idea.get("alternative"):
            st.text(idea["alternative"])
    st.caption("研究編號 "+doc["id"]+"　·　策略和評估指紋可在研究包中核對。")


def _record(rid):
    from ..strategy_rsi import ui as studio
    doc=journal.load(rid)
    done=doc["state"] in journal.TERMINAL
    status=report.outcome(doc)
    st.text(doc["plan"]["goal"])
    st.caption("、".join(doc["plan"]["symbols"])+"　·　"+hk(doc["created"])+" HKT　·　"+rid[-8:])
    with st.container(horizontal=True):
        st.metric("已保存版本",str(len(doc["attempts"]))+" / "+str(doc["plan"]["max_rounds"]),border=True)
        st.metric("進入驗證",len(doc["validations"]),border=True)
        st.metric("最終期","已開啟" if doc.get("opened") else "未開啟",border=True)
        st.metric("模型費用",f"US$ {doc.get('receipt',{}).get('cost_usd',0):.4f}",border=True)
    if done:
        st.badge(report.STATUSES.get(status,doc["phase"]),color="green" if status=="passed" else "orange")
        for reason in (doc.get("decision") or {}).get("reasons",[])[:6]:
            st.text(reason)
    else:
        st.progress(min(1.,len(doc["attempts"])/doc["plan"]["max_rounds"]),text=doc["phase"])
        if st.button("更新此題",icon=":material/refresh:",key="cr_reload_run"):
            st.rerun()
    sections=["版本與交易","研究過程","資料與驗證"]
    if doc.get("assignment",{}).get("science"):
        sections.append("公式與論文")
    if done:
        sections.extend(["整輪復盤","下載研究包"])
    page=st.segmented_control("查看研究",sections,default=sections[0],required=True,key="cr_detail_"+rid)
    if page==sections[0]:
        if doc["attempts"]:
            studio._inspect(doc)
        else:
            st.info("尚無已完成的版本。可在研究過程查看目前步驟。")
    elif page==sections[1]:
        _events(rid)
    elif page==sections[2]:
        _evidence(doc)
    elif page=="公式與論文":
        from ..quant_science import views
        views.study(doc)
    elif page=="整輪復盤" and done:
        _memo(insights.report_for(rid))
    elif done:
        st.caption("包括各版程式、逐筆成交、研究記憶、條件與資料指紋，不包含原始行情、金鑰或授權。")
        st.download_button("下載 HTML 報告",report.page([doc]),"Winter-"+rid[-8:]+".html","text/html",on_click="ignore")
        st.download_button("下載研究 ZIP",report.bundle(doc),"Winter-"+rid[-8:]+".zip","application/zip",on_click="ignore")
        st.download_button("下載復盤 JSON",store.encode(insights.report_for(rid)),"Review-"+rid[-8:]+".json",
                           "application/json",on_click="ignore")


@st.fragment(run_every="5s")
def _events(rid):
    rows=insights.event_log(rid)
    st.caption("香港時間 · 每五秒更新 · 保留每個重要步驟和失敗原因")
    for r in rows[::-1]:
        with st.container(horizontal=True,vertical_alignment="top"):
            st.caption(r["time"])
            st.text(r["phase"]+"　"+r["note"])


def history():
    target=st.session_state.pop("cr_target",None)
    first=insights.history(limit=1)
    if target:
        past=not bool(journal.load(target).get("continuous"))
        st.session_state["cr_history_type"]="單次研究" if past else "長期研究"
        st.session_state["cr_selected"]=target
    st.session_state.setdefault("cr_history_type","長期研究" if first else "單次研究")
    category=st.segmented_control("來源",["長期研究","單次研究"],
                                  required=True,key="cr_history_type")
    rows=insights.history(category=="單次研究")
    if not rows:
        st.info("這一類還沒有研究紀錄。")
        return
    names={r["id"]:f"{('R'+str(r['n']).zfill(3)) if r['n'] else r['mode']} · {hk(r['created'],compact=True)} · "+
           report.STATUSES.get(r["result"] or r["state"],r["phase"])+f" · {r['title'][:64]}" for r in rows}
    if st.session_state.get("cr_selected") not in names:
        st.session_state.pop("cr_selected",None)
    rid=st.selectbox("選擇課題",list(names),format_func=names.get,key="cr_selected",
                     index=None if "cr_selected" in st.session_state else 0)
    if rid:
        _record(rid)


def queue():
    st.subheader("下一題如何決定",anchor=False)
    st.caption("按最近二十題的比例輪替。深入已有方向 50%　·　尋找反例 30%　·　探索新理論 20%")
    upcoming=insights.panel()[3]
    if upcoming:
        with st.container(border=True):
            st.badge("目前優先",color="blue")
            st.text(upcoming["plan"]["question"])
            st.caption(upcoming["why"])
    rows=insights.topics()
    if not rows:
        st.info("啟動後會建立第一批待研究課題。也可先在資料與樣本加入獲准的研究筆記。")
        return
    statuses=[x for x in STATUS if any(r["status"]==x for r in rows)]
    key=st.pills("狀態",statuses,format_func=STATUS.get,default=statuses[0],required=True,key="cr_queue_filter")
    choices={r["id"]:r for r in rows if r["status"]==key}
    if not choices:
        return
    st.dataframe([{"編號":r["id"],"方向":planner.LANES[r["lane"]],"評分":r["score"],
                   "題目":r["plan"]["question"],"來源":r["plan"]["origin"]} for r in choices.values()],
                  alt="候選研究問題及排序",hide_index=True,height=min(356,40+len(choices)*36))
    selected=st.selectbox("展開選題依據",list(choices),format_func=lambda k:f"#{k}　"+choices[k]["plan"]["question"],
                          key="cr_queue_detail")
    row=choices[selected]
    t=row["plan"]
    for field,name in (("why","理論和證據"),("prediction","預測"),("experiment","驗證做法"),("falsifier","撤回條件")):
        st.markdown("**"+name+"**")
        st.text(t[field])
    r=t["rating"]
    st.caption("需要"+planner.NEEDS[t["need"]]+"　·　"+r["estimate"]+f"　·　結構相似度 {r['similarity']:.0%}　·　重複失敗扣 {r['penalty']} 分")
    st.dataframe([{"評估因素":planner.METRICS[k],"權重":f"{weight:.0%}","本題得分":round(r["parts"][k]*weight*100,2)}
                  for k,weight in planner.WEIGHTS.items()],hide_index=True,alt="六項研究優先順序評分")
    if row["reason"]:
        st.text(row["reason"])
    if t["parent"] and t["parent"].startswith("sr-"):
        st.button("追查起點研究",on_click=go,args=("history",t["parent"]),key="cr_follow_parent")


def reports():
    tab=st.segmented_control("研究記憶",["每日報告","研究方法","問研究紀錄","前瞻觀察"],default="每日報告",required=True)
    if tab=="問研究紀錄":
        st.caption("本機依研究紀錄回答，不呼叫模型。可問過去一週、常見失敗、四小時纏論、方法改進及下一題。")
        with st.form("cr_question"):
            q=st.text_input("想了解甚麼？",placeholder="最近哪幾類策略經常失敗？",max_chars=240)
            ask=st.form_submit_button("查詢研究紀錄")
        if ask and q.strip():
            text,refs=insights.answer(q)
            st.text(text)
            for rid in dict.fromkeys(refs):
                if rid and rid.startswith("sr-"):
                    st.button("查看 "+rid[-8:],key="cr_ref_"+rid,on_click=go,args=("history",rid))
        return
    if tab=="研究方法":
        st.caption("Harness² 只調整提出研究方法的次序。候選需三項互不重疊、選擇有差異的後續開發實驗，才可按預設規則升級。")
        regs=methods.registry()
        if regs:
            st.dataframe([{"編號":r["id"],"範圍":r["scope"],"有效對照":r["tests"],"狀態":r["state"],
                           "來源":r["origin"][-8:],"更新":hk(r["changed"])} for r in regs],
                         hide_index=True,alt="方法候選及獨立對照次數")
        else:
            st.info("尚未登記新的研究方法。")
        return
    with store.connect() as db:
        if tab=="前瞻觀察":
            rows=[dict(r) for r in db.execute("SELECT * FROM cr_forward ORDER BY at DESC")]
            st.caption("只在新行情累積 63 個交易日後，按原程式及原來源做一次離線觀察。固定版學術資料須等待同來源新版本。")
            if not rows:
                st.info("目前沒有通過全部檢查的觀察候選。")
            for row in rows:
                st.text(row["run"][-8:]+"　"+row["after_day"]+" 之後　"+row["status"])
                st.json(json.loads(row["body"]),expanded=False)
            return
        days=[r[0] for r in db.execute("SELECT day FROM cr_reports ORDER BY day DESC")]
    if not days:
        st.info("啟動後會建立香港日期的本機研究日報，不會自動發送給他人。")
        return
    day=st.selectbox("日報日期（香港）",days,key="cr_report_day")
    with store.connect() as db:
        row=db.execute("SELECT at,body FROM cr_reports WHERE day=?",(day,)).fetchone()
    result=json.loads(row["body"])
    st.caption("更新於 "+hk(row["at"])+"　·　費用按呼叫日期，版本按完成日期計。")
    with st.container(horizontal=True):
        for k,title in (("completed","完成課題"),("attempts","完結題目版本"),("trials","當日版本及修復嘗試"),("passed","通過檢查")):
            st.metric(title,result[k],border=True)
    fees=result["fees"]
    st.text(f"本日記帳 US$ {fees['daily']:.5f}　·　當時預留 US$ {fees['reserved']:.5f}")
    if result["issues"]:
        st.caption("開發期共通問題")
        st.bar_chart(result["issues"],height=190,alt="開發期各類失敗出現次數")
    for item in result["activity"]:
        with st.container(border=True):
            st.text(item["title"])
            st.text("下一步　"+item["next"])
            st.button(report.STATUSES.get(item["status"],item["status"])+" · 查看過程",
                      key="cr_report_"+item["id"],on_click=go,args=("history",item["id"]))
    st.download_button("下載日報資料",store.encode(result),f"A3-{day}.json","application/json",on_click="ignore")
