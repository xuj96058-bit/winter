"""Research desk pages for the existing Winter Streamlit shell."""
from datetime import datetime,UTC
from zoneinfo import ZoneInfo
import json
import sqlite3
import time
from pathlib import Path

from . import evidence_ops as ops, evidence_eval as ev

LAB=Path(__file__).resolve().parents[1]/"research_eval"/ev.VERSION
PAGES=("概覽","Investat","資料核對","盤中修復","市場資料","行業與預測","獨立驗證","前瞻紀錄","運作監察")
JOBS={"health":"資料及決策檢查","panel":"已下載行情快照","inbox":"本機前瞻收件匣",
      "quotes":"公開 ETF 日線及鎖定觀察","investat":"Investat 輪流查詢","backup":"本機研究備份"}
JOBS.update(public_news="發行人公告及官方資料補收",targets="前瞻各組每日目標採集",
            filings="SEC 及 PtData 財報輪查",finra="FINRA 場外成交補收",nasdaq="Nasdaq 盈利日曆補收",
            ib="IB Desk 指示借券快照",fc="Nasdaq EPS 預期輪查",eps="Nasdaq 公布後預期核對")


def hk(value):
    return datetime.fromtimestamp(value,ZoneInfo("Asia/Hong_Kong")).strftime("%m/%d %H:%M") if value else "—"


def _json(x):
    return json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)


def _overview(st,root):
    from . import evidence_data as data,evidence_forward as fwd
    report=data.quality_report(root)
    plans=fwd.plans(root)
    counts=report["records"]
    cols=st.columns(4)
    for col,label,num in zip(cols,("研究及公告版本","行情版本","到期資料缺口","觀察中"),
                             (counts.get("announcement",0),counts.get("price",0),len(report["gaps"]),sum(p["status"]!="complete" for p in plans))):
        col.metric(label,num,border=True)
    st.caption(f"尚有 {report['pending']} 項預登記檢查未到期。尚未登記的項目不會計入分母。")
    snap=ops.snapshot(root)
    if any(j.get("failures") for j in snap["jobs"]):st.warning("背景工作有異常，請查看運作監察。")
    if any(ops._incomplete(json.loads(j.get("result") or "{}")) for j in snap["jobs"]):
        st.warning("部分來源或決策仍未完成。請到運作監察查看各項工作的結果。")
    if any(j.get("enabled") for j in snap["jobs"]) and time.time()-(snap["heartbeat"] or 0)>600:
        st.warning("未見最近十分鐘的監察心跳。請核對 Winter 背景服務版本和運行狀態。")
    if plans:
        from . import evidence_targets as auto
        st.dataframe([{"觀察方案":fwd.KINDS.get(p["plan"]["kind"],auto.LABEL),"下一交易日":p["next_day"],
                       "已結算":p["settled"],"漏跑":p["missed"],"已逾時待補":p["overdue"],
                       "版本一致":p["frozen_version_matches"] and (p["plan"]["kind"]!="linked" or p["plan"]["target_version"]==auto._version())} for p in plans],hide_index=True,alt="觀察計畫截止時間")
    with st.container(border=True):
        st.markdown("**從資料到研究判斷**")
        st.write("先在 Investat 查閱機構研究，再到資料核對檢查原始公告和價格。行業與預測可保存公司的預測假設，到期後與實際結果比較。")
        st.write("獨立驗證提供新題庫及盲審。前瞻紀錄會先鎖定目標，再以之後的行情重算成本與表現。")
        st.caption("本區只做研究。所有金額都是模擬值，沒有券商連線或下單權限。")


def _feed(st,root):
    from . import evidence_feed as feed,evidence_data as data
    st.caption("按代號、關鍵字或機構向 Investat 查詢。僅送出指定的搜尋條件，不會傳送持倉或交給雲端模型。")
    with st.form("ev-search"):
        a,b,c=st.columns([1,2,2])
        sym=a.text_input("美股代號",max_chars=12,placeholder="NVDA")
        topic=b.text_input("公開關鍵字",max_chars=80,placeholder="半導體")
        institution=c.text_input("機構篩選",max_chars=80)
        n=st.slider("文章上限",1,20,5)
        detail=st.checkbox("另取首篇正文節錄",value=True)
        submit=st.form_submit_button("搜尋並匯入本機",type="primary")
    if submit:
        try:
            with st.spinner("正在查核發佈時間與內容"):
                r=feed.sync(root,ticker=sym,keyword=topic,institution=institution,limit=n,details=int(detail),
                            token=st.session_state.get("ew_news_investat_token") or None)
            st.success(f"返回 {r['found']} 筆，新增 {r['inserted']} 筆，已有 {r['duplicates']} 筆，略過 {r['skipped']} 筆。")
        except Exception as e:
            st.error({"missing_token":"請在原有新聞連線設定中提供 Investat 憑證。","authentication":"請核對新聞連線憑證。",
                      "rate_limit":"已達服務限額，請稍後重試。"}.get(getattr(e,"category",""),"未能匯入。請核對搜尋條件、網絡及服務狀態。"))
    st.markdown("**本機研究索引**")
    q=st.text_input("只搜尋已保存內容",placeholder="代號、機構或文章關鍵字").strip().casefold()
    found=[r for r in reversed(data.history(root,kind="announcement")) if r["source"]=="investat" and
           q in " ".join([r["title"],r.get("text",""),r.get("security_id","")]).casefold()]
    st.caption(f"{len(found)} 個版本。機構觀點須回到公司申報核實。正文節錄不計入公告全文。")
    if found:
        index=st.selectbox("研究版本",range(len(found)),format_func=lambda i:found[i]["published_at"][:10]+" · "+found[i]["title"][:110])
        r=found[index]
        st.text(r["title"])
        st.caption("公開 "+r["published_at"]+"　收到 "+r["received_at"]+"　"+r["level"])
        st.text(r.get("text","僅有標題"))
        st.caption(r["event_id"]+"　"+r["sha256"][:16])


def _exam(st,root):
    st.caption("舊 100 題留作回歸。新題用不同證券的歷史行情，檢查計算、引證及拒答。這些價格曾在本機存在，不能用來宣稱未來績效。")
    mode=st.segmented_control("驗證方式",["數值及證據","研究盲審"],required=True,default="數值及證據",key="evidence-eval-mode")
    if mode=="研究盲審":
        st.write("按相同截止時間和預算生成不同組別的報告，先去掉作者與模型名稱，再交由獨立評閱者打分。")
        st.selectbox("開放任務",ev.OPEN_TASKS)
        st.caption("交件 JSON 用組別代號作鍵，內容為已去除身份的純文字。"+str(ev.ARMS))
        blob=st.file_uploader("匿名處理前的報告",type="json",key="ev-blind",max_upload_size=2)
        if blob and st.button("鎖定匿名順序"):
            reports,key=ev.blind(json.loads(blob.getvalue()))
            st.session_state["ev-blind-items"]=(reports,key,{})
        state=st.session_state.get("ev-blind-items")
        if state:
            reports,key,done=state
            remaining=[k for k in reports if k not in done]
            if remaining:
                k=remaining[0]
                st.text(reports[k])
                with st.form("ev-grade-"+k):
                    grades={name:st.slider(f"{name}（權重 {weight}%）",0,5,0,key=k+name) for name,weight in ev.RUBRIC.items()}
                    critical=st.checkbox("存在重大虛構、時點洩漏或錯引")
                    if st.form_submit_button("確認這份評分"):
                        done[k]=ev.human_score(grades,critical)
                        st.rerun()
            else:
                result=[{"arm":key[k],**v} for k,v in done.items()]
                st.dataframe(result,hide_index=True,alt="六組盲審結果")
                st.download_button("匯出盲審結果",_json(result),"reviews.json",on_click="ignore")
        return
    additional=root/"data/evidence_eval/months"
    monthly=[x.name.split(".")[0] for x in sorted(additional.glob("monthly-*.receipt.json"))]
    tag=st.selectbox("試卷",["validation","holdout",*monthly],format_func=lambda x:{"validation":"驗證集 · 150 題","holdout":"封存集 · 100 題"}.get(x,x))
    where=LAB if tag in {"validation","holdout"} else additional
    public,receipt=ev.read(where,tag)
    st.caption(f"快照取自 {public['as_of']}　試卷指紋 {receipt['packet'][:16]}")
    packet=ev.blind_packet(public)
    template={arm:{"packet":receipt["packet"],"answers":dict.fromkeys(public["inputs"])} for arm in ev.ARMS}
    with st.container(horizontal=True):
        st.download_button("匯出無答案試卷",_json(packet),tag+".json",on_click="ignore")
        st.download_button("六組答卷格式",_json(template),"responses.json",on_click="ignore")
    st.code('{"refs":["1","2"], "value":"1.23"}',language="json")
    st.caption("未參賽的組別請刪除。每組逐題填入上例格式，失敗保留 null。缺交題計入總分母。")
    if tag=="validation":
        from .evidence_six_report import controls as compare_six
        compare_six(st,root)
        from .evidence_compare import controls
        controls(st,root)
        n=st.number_input("本機 Qwen 試答題數",1,150,1)
        if st.button("本機獨立作答並評分"):
            from .research_exam import local_answer
            answers={}
            progress=st.progress(0)
            for k,c in list(public["inputs"].items())[:n]:
                try:answers[k]=local_answer({"q1":c})[0]["q1"]
                except Exception:
                    st.warning("本機推理未完成，已停止。")
                    break
                progress.progress(len(answers)/n)
            if answers:
                submitted={"qwen":{"packet":receipt["packet"],"answers":answers}}
                ev.submit(root,where,tag,submitted)
                st.download_button("匯出 Qwen 作答",_json(submitted),"qwen.json",on_click="ignore")
    secret=None
    if tag=="holdout":
        st.warning("僅可一次合併結算。收齊各組答卷後，才由評閱者提供單獨保管的封存答案。")
        secret=st.file_uploader("評閱者的獨立答案檔",type="json",key="ev-key",max_upload_size=2)
    replies=st.file_uploader("合併各組答卷",type="json",key="ev-resp-"+tag,max_upload_size=5)
    if replies and st.button("確認結算這批答案",disabled=tag=="holdout" and not secret):
        ev.submit(root,where,tag,json.loads(replies.getvalue()),secret.getvalue() if secret else None)
        st.success("已記錄試卷指紋及各組成績。")
    prev=ev.history(root)
    if prev:st.dataframe(prev,hide_index=True,alt="研究驗證成績及樣本數")
    with st.expander("逐月加入新觀察"):
        st.caption("每月以最新已下載的當月行情建立 25 題，沿用題型。適合追蹤研究能力，不代表新公司樣本。")
        if st.button("建立本月新卷"):
            tag=datetime.now(UTC).strftime("%Y-%m")
            ev.freeze(additional,ev.build(root,date_key=tag),additional)
            st.rerun()


def _ops(st,root):
    snap=ops.snapshot(root)
    st.caption("香港時間　最近心跳 "+hk(snap["heartbeat"])+"。背景工作依賴本機 Winter 服務，關閉網頁仍可運作。電腦休眠或程式關閉期間無法執行。")
    st.dataframe([{"任務":JOBS[r["name"]],"已開":bool(r["enabled"]),"失敗":r.get("failures",0),
                   "上次完成":hk(r.get("last_ok")),"最近結果":r.get("result") or "待執行"} for r in snap["jobs"]],
                 hide_index=True,alt="各項背景研究工作的狀態")
    with st.form("ev-ops"):
        st.caption("各項工作按列出的間隔檢查。前瞻每日目標只處理已鎖定的觀察，會使用公開股池及本機 Qwen。Investat 每六小時輪查一個公開代號。沒有雲端模型或下單權限。")
        enabled=[r["name"] for r in snap["jobs"] if st.checkbox(JOBS[r["name"]]+" · "+str(ops.WINDOWS[r["name"]]//60)+" 分鐘",value=bool(r["enabled"]),key="ev-job-"+r["name"])]
        if st.form_submit_button("更新研究工作開關"):
            ops.settings(root,enabled)
            st.rerun()
    if st.button("檢查已到期的工作"):
        ops.tick(root)
        st.rerun()
    if st.button("備份研究帳本並測試還原"):
        st.json(ops.backup(root))
    st.caption("保留七個輪替備份槽，僅涵蓋本區研究帳本。還原測試在空白資料夾內進行。")
    if snap["events"]:
        st.dataframe([dict(x,time=hk(x["time"])) for x in snap["events"]],hide_index=True,alt="重試和異常紀錄")


def render(st,root):
    st.subheader("投研驗證中心")
    page=st.selectbox("工作區",PAGES,key="evidence-view")
    try:
        if page=="資料核對":
            from .evidence_data_ui import render as active
        elif page=="市場資料":
            from .evidence_market_ui import render as active
        elif page=="盤中修復":
            from .evidence_repair_ui import render as active
        elif page=="前瞻紀錄":
            from .evidence_forward_ui import render as active
        elif page=="行業與預測":
            from .evidence_analyst_ui import render as active
        else:
            active={"概覽":_overview,"Investat":_feed,"獨立驗證":_exam,"運作監察":_ops}[page]
        active(st,Path(root))
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError,OSError,sqlite3.Error,RuntimeError):
        st.error("無法完成。請核對輸入、檔案版本、權限及是否已結算，並查看運作監察。")
