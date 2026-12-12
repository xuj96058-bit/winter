"""Public evidence selection and opt-in handoff inside Winter's budgeted research chat."""
import sqlite3
from urllib.parse import urlsplit

import streamlit as st

from . import vibe_daily_store as briefs, vibe_source_review as service
from .chat_ui import DEFAULT_RESEARCH_MODEL, tr

_ERRORS = (OSError, ValueError, KeyError, sqlite3.Error)


def open_brief(key):
    st.session_state.update(workspace="跨文件複核", source_review_requested=key)


def _stage(key):
    service.load(key)
    st.session_state.update(workspace="Agent 對話",agent_conversation_mode="A5",winter_agent_route="a1",
                            winter_edition="", winter_redraft_report=False, source_review_staged=key)


def _local_api():
    from . import chat_ui
    parsed = urlsplit(chat_ui.BASE)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("This review requires the local Winter coordinator.")
    return chat_ui._api


def _read_result(key):
    api = _local_api()
    return service.projected(key,lambda jid:api("/api/v1/jobs/"+jid))


def _receipt(key):
    return service.recover(key,lambda cid:_local_api()("/api/v1/conversations/"+cid+"/jobs"))


def show_staged(route,report_id,cap,language,connection,active,*,research_model=DEFAULT_RESEARCH_MODEL, research_provider="openai"):
    """The existing chat calls this after its ordinary spending controls. Rendering never dispatches."""
    key = st.session_state.get("source_review_staged")
    if not key: return
    from . import chat_ui
    try:
        packet = service.load(key)
        assignment = service.assignment(key)
        with st.container(border=True):
            st.subheader(tr("投資分析經理 · 跨文件複核","Investment research manager · source review"),anchor=False)
            st.text(service.question(packet))
            st.caption(tr("經理可在今天補查資料。原簡報的研究截止時間及所選引文會一併送出。",
                          "The manager may consult current evidence. The original cutoff and selected quotes accompany this request."))
            if _receipt(key):
                st.info(tr("這份來源組合已有派工紀錄。","This selection already has an assigned job."))
            else:
                provider = assignment["options"].get("research_provider", "openai") if assignment else research_provider
                local = provider == "local_qwen"
                limit = assignment["options"]["max_usd"] if assignment else (0 if local else cap)
                model = assignment["options"].get("research_model", DEFAULT_RESEARCH_MODEL) if assignment else research_model
                st.caption(tr(f"本次複核的研究模型為 {model}。", f"This review will use {model}."))
                if route != "a1" or report_id:
                    st.info(tr("請在派工選擇投資分析部及自動研報版本。","Choose Investment analysis and Automatic report version."))
                if provider != research_provider:
                    st.info(tr("重送會沿用原來的研究模型，請選回該模型。", "Select the model from the original assignment to retry it."))
                elif not local and not connection:
                    st.info(tr("如要送出，請先在本分頁設定研究連線。","Configure the research connection in this tab to submit."))
                elif not local and limit < 0.1:
                    st.info(tr("付費複核需要至少 US$0.10 的任務額度。", "A paid review needs a task limit of at least US$0.10."))
                if st.button(tr(f"確認送交經理 · 本輪上限 US${limit:g}",f"Submit to manager · limit US${limit:g}"),
                        key="xr_confirm_"+key,disabled=bool(active or provider != research_provider
                                                           or (not local and (not connection or limit < 0.1)) or route!="a1" or report_id)):
                    api = _local_api()
                    draft = service.reserve(key,limit,language,
                              lambda title:api("/api/v1/conversations",{"title":title})["id"],
                              research_model=model, research_provider=provider,
                              allow_paid=not local and bool(connection) and limit > 0)
                    st.query_params["conversation"] = draft["conversation_id"]
                    chat_ui._send(draft["conversation_id"],draft,connection)
            if st.button(tr("收起待送問題","Dismiss staged question"),key="xr_clear"):
                st.session_state.pop("source_review_staged",None)
                st.rerun()
    except _ERRORS as exc:
        st.error(str(exc))


def _comparisons(packet):
    sources = {s["id"]:s for s in packet["sources"]}
    names = {"duplicated":tr("相同連結、標題或內容版本","Matching URL, headline, or content hash"),
             "shared_attribution":tr("兩文提及同一傳訊來源","Both name the same news service"),
             "same_publisher":tr("相同發布者或網站","Same publisher or site"),
             "unverified":tr("發布者不同，原始消息是否獨立待核","Different publishers; independence of the original reporting is unverified")}
    metrics = {"revenue":tr("營收","revenue"),"profit":tr("盈利","profit"),"guidance":tr("指引","guidance")}
    for pair in packet["pairs"]:
        a,b = (sources[pair[k]] for k in ("left","right"))
        st.text(a["title"]+" ↔ "+b["title"])
        st.caption(a["id"]+" · "+b["id"])
        overlap = pair["shared_symbols"]+pair["shared_title_words"]
        st.write(tr("交集　","Overlap　")+(", ".join(overlap) or tr("未識別到共同標的或標題關鍵詞","No shared symbol or headline keyword identified")))
        st.write(tr("消息來源　","Attribution　")+names[pair["independence"]]+(" · "+", ".join(pair["shared_attribution"]) if pair["shared_attribution"] else ""))
        difference = ", ".join(metrics[k] for k in pair["possible_disagreements"])
        if difference:
            st.warning(tr(f"{difference}出現方向相反的措辭。請核對期間、單位和適用公司。",
                          f"Opposing directional wording about {difference}. Check the period, units, and issuer."))
        else:
            st.caption(tr("規則未標出同一標的、同一指標的相反措辭。其他差異仍需讀原文。",
                          "The rule found no opposite wording on a shared symbol and metric. Read the originals for other differences."))


def _record(key):
    packet = service.load(key)
    st.caption(packet["id"])
    job_id = _receipt(key)
    if job_id:
        result = _read_result(key)
        st.text(tr("經理任務 ","Manager job ")+job_id+" · "+str(result["status"]))
        if result["revision_id"]:
            st.caption(tr("經理研報版本 ","Manager report revision ")+result["revision_id"])
            st.text(result["summary"])
        elif result["result_status"] or result["status"] in ("failed","completed","incomplete"):
            st.info(tr("目前未有可顯示的完整研判。來源授權或研報版本變更時，結果會重新核對。",
                       "A completed visible report is unavailable. Source permission and revision checks run on each read."))
        def open_chat():
            st.query_params["conversation"]=result["conversation_id"]
            st.session_state.update(workspace="Agent 對話",agent_conversation_mode="A5")
        st.button(tr("開啟原研究對話","Open original research conversation"),key="xr_open_"+key,on_click=open_chat)
    else:
        st.button(tr("到助手設定預算並確認送出","Open assistant to review budget and submit"),key="xr_stage_"+key,
                  on_click=_stage,args=(key,))
    return packet


def show_review():
    st.subheader(tr("每日簡報跨文件複核","Cross-document review of a daily brief"),anchor=False)
    try:
        items = {r["id"]:r for r in briefs.history(200)}
        selected = st.session_state.pop("source_review_requested",None)
        if selected and selected not in items:
            items[selected] = briefs.load(selected)
        if not items:
            st.info(tr("請先在新聞收集部保存一份簡報。","Save a brief in News collection first."))
            return
        if selected: st.session_state["xr_brief"] = selected
        bid = st.selectbox(tr("原始簡報","Original brief"),list(items),key="xr_brief",
            format_func=lambda k:items[k]["as_of"]+" · "+items[k]["mode"]+" · "+k[:13])
        brief = briefs.load(bid)
        st.caption(tr("研究截止 ","Research cutoff ")+brief["as_of"]+" · "+bid)
        if brief["mode"]=="retrospective":
            st.warning(tr("事後回顧可包含截止後才收錄的來源。","This retrospective can include sources archived after the cutoff."))
        sources = service.eligible(brief)
        if len(sources)<2:
            st.info(tr("這份簡報只有一則或沒有合資格的公開來源。請選另一份簡報。",
                       "Fewer than two public sources qualify in this brief. Select another brief."))
            return
        ids = st.multiselect(tr("選擇二至四則公開來源","Select two to four public sources"),list(sources),
              default=list(sources)[:2],max_selections=4,key="xr_sources_"+bid,
              format_func=lambda k:sources[k]["date"]+" · "+sources[k]["publisher"]+" · "+sources[k]["title"])
        if len(ids)>=2:
            packet = service.compare(bid,ids)
            for s in packet["sources"]:
                with st.container(border=True):
                    st.text(s["title"])
                    kind = tr("封存節錄","Archive excerpt") if s["quote_kind"]=="excerpt" else tr("僅有標題","Headline only")
                    st.caption(" · ".join([s["id"],s["publisher"],s["date"],kind]))
                    st.text(s["quote"])
                    if s["captured_after_cutoff"]:
                        st.caption(tr("在截止時間後收錄","Archived after cutoff"))
                    st.link_button(tr("閱讀原文","Read original"),s["url"],key="xr_link_"+s["id"])
            _comparisons(packet)
            if st.button(tr("保存所選來源與比對","Save selection and comparison"),key="xr_save"):
                st.session_state["xr_history_"+bid] = service.save(bid,ids)["id"]
        keys = service.history(bid)
        if keys:
            st.subheader(tr("已保存的來源組合及經理結果","Saved comparisons and manager results"),anchor=False)
            key = st.selectbox(tr("複核紀錄","Review record"),keys,key="xr_history_"+bid,format_func=lambda k:k[:23])
            packet = _record(key)
            with st.expander(tr("核對這個版本的來源與比對","Inspect this version's sources and comparison")):
                for s in packet["sources"]: st.text(" · ".join([s["id"],s["date"],s["publisher"],s["title"]])+"\n"+s["quote"])
                _comparisons(packet)
    except _ERRORS as exc:
        st.error(str(exc))

