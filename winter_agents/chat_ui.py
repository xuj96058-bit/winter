"""A5 conversations in the existing Winter research workbench."""
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import streamlit as st

BASE = os.environ.get("WINTER_COMMANDER_URL", "http://127.0.0.1:8766")
DEFAULT_NATIVE_CAP_USD = 3.0
STATE = {"queued":"等待中", "running":"進行中", "completed":"已完成", "failed":"未完成", "interrupted":"已中斷"}
MODE_LABELS = {"company_research": "個股資料研判", "market_outlook": "市場方向摘要",
               "archive": "封存週報分析", "weekly_research": "指定週報撰稿",
               "investment_research": "Earlywinter 完整投資研判"}
INTENT_LABELS = {
    "sources": "A5 查閱來源", "result": "A5 查閱結果", "clarify": "A5 釐清問題",
    "order": "A5 回覆委託要求", "chat": "A5 直接回覆",
}
ROUTE_LABELS = {
    "a1": "A5 → A1 研究", "a3": "A5 → A3 回測", "a1_a3": "A5 → A1 研究 → A3 回測",
    "chat": "A5 直接回覆",
}


def _api(path, payload=None, research_key=None):
    request = Request(BASE + path, data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type":"application/json"})
    if research_key:
        base = urlsplit(BASE)
        if (base.scheme != "http" or base.hostname != "127.0.0.1" or base.username or base.password
                or base.path or base.query or base.fragment or path != "/api/v1/jobs"):
            raise ValueError("工作階段的研究連線只可用於本機 Winter 派工。")
        request.add_unredirected_header("X-Winter-Research-Key", research_key)
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.load(exc)["error"]
        except (ValueError, KeyError):
            detail = f"HTTP {exc.code}"
        raise ValueError(str(detail)) from exc


def _select_conversation():
    chosen = st.session_state.winter_selected_chat
    if chosen:
        st.query_params["conversation"] = chosen
    elif "conversation" in st.query_params:
        del st.query_params["conversation"]
    st.session_state.pop("winter_pending", None)


def _activity_title(job):
    routing = job.get("routing") or {}
    status = job["status"]
    if routing.get("source") in ("pending", "classifying"):
        if status in ("failed", "interrupted"):
            return "A5 派工未完成"
        return "A5 等待判斷派工" if routing["source"] == "pending" else "A5 正在判斷派工"
    label = ROUTE_LABELS.get(job["route"], "A5 派工")
    if job["route"] == "chat":
        label = INTENT_LABELS.get(routing.get("intent"), label)
    state = STATE.get(status, status)
    if status == "completed" and routing.get("intent") == "clarify":
        state = "等待你補充"
    return f"{label} · {state}"


def _activity(job):
    routing = job.get("routing") or {}
    with st.expander("任務紀錄 · " + _activity_title(job)):
        source = {"rule": "派工規則", "model": "模型語意判斷", "fallback": "備用派工規則"}.get(routing.get("source"))
        if source:
            st.text(" · ".join(filter(None, (source, routing.get("reason")))))
        cost = routing.get("cost_usd")
        if isinstance(cost, (int, float)) and (cost > 0 or routing.get("source") == "model"):
            details = f"A5 派工費用估算上限 US${cost:.4f}"
            if isinstance(routing.get("cap_usd"), (int, float)):
                details += f"，本輪總上限 US${routing['cap_usd']:g}"
            st.caption(details)
        for event in _api(f"/api/v1/jobs/{job['id']}/events"):
            st.write(f"{event['agent']} · {event['message']}")
        st.caption(f"任務 {job['id']} · 追蹤 {job.get('trace_id', '')}")


def _messages(cid):
    jobs = {j["id"]:j for j in _api(f"/api/v1/conversations/{cid}/jobs")}
    messages = _api(f"/api/v1/conversations/{cid}/messages")
    seen = set()
    for item in messages:
        with st.chat_message("user" if item["role"] == "user" else "assistant"):
            artifact = item.get("artifact") or {}
            if item["role"] != "user":
                label = MODE_LABELS.get(artifact.get("source_mode"))
                st.caption(" · ".join(x for x in [item.get("agent") or "A5", label] if x))
            st.markdown(artifact.get("markdown") or item["content"])
            if artifact:
                holdout = artifact.get("holdout", {})
                if holdout.get("nav"):
                    import pandas as pd
                    nav = pd.DataFrame(holdout["nav"]).rename(columns={"strategy":"策略", "benchmark":"SPY"})
                    st.line_chart(nav, x="date", y=["策略","SPY"], x_label="後段留出期間",
                                  y_label="淨資產（美元）")
                sources = [s for s in artifact.get("evidence", []) if isinstance(s, dict)]
                if sources:
                    with st.expander(f"原始來源（{len(sources)}）"):
                        for source in sources:
                            title = source.get("title") or source["id"]
                            url = source.get("url") or ""
                            if urlsplit(url).scheme in ("https", "http"):
                                st.link_button(title, url, icon=":material/open_in_new:",
                                               key=f"source-{item['id']}-{source['id']}")
                            else:
                                st.write(title)
                            st.caption(" · ".join(str(x) for x in (source.get("id"), source.get("date")) if x))
                if artifact.get("type") == "report" and artifact.get("hypothesis"):
                    if st.button("回測這份研報的價格假設", key=f"test-report-{item['id']}", icon=":material/timeline:"):
                        draft = {"question":"回測這一版研報的價格假設", "route":"a3",
                                 "options":{"report_job_id":item["job_id"]}, "request_id":uuid4().hex}
                        st.session_state["winter_pending"] = draft
                        _send(cid, draft)
                with st.expander("版本與資料"):
                    st.json(artifact, expanded=False)
            job = jobs.get(item.get("job_id"))
            if item["role"] != "user" and job and job["id"] not in seen:
                _activity(job)
                seen.add(job["id"])
    return jobs


def _send(cid, draft, research_key=None):
    if not cid:
        cid = _api("/api/v1/conversations", {"title":draft["question"][:65]})["id"]
        st.query_params["conversation"] = cid
    draft["conversation_id"] = cid
    options = draft.get("options", {})
    uses_connection = (
        draft.get("route", "auto") != "a3"
        and options.get("allow_paid") is not False
        and (not options.get("report_id") or options.get("research_mode") == "weekly_research")
    )
    _api("/api/v1/jobs", draft, research_key=research_key if uses_connection else None)
    st.session_state.pop("winter_pending", None)
    st.rerun()


#: A5 晨報服務（PrismQuant Commander）。獨立進程，這裡只用 iframe 嵌進來。
A5_BRIEF_URL = os.environ.get("A5_BRIEF_URL", "http://127.0.0.1:8130/?embed=1")


def show_commander(*, openai_key=None):
    from winter_agents.a1 import list_editions

    # 兩個檢視：原本的協作對話，和 A5 的晨報（含四輪交鋒與裁決）
    # ?view=brief 直接進晨報（方便嵌入、截圖與分享連結）
    if st.query_params.get("view") == "brief":
        view = "A5 晨報"
    else:
        view = st.radio("檢視", ["協作對話", "A5 晨報"], horizontal=True,
                        label_visibility="collapsed", key="winter_a5_view")
    if view == "A5 晨報":
        st.caption("A5 把新聞與政策面壓成一份晨報：傳導矩陣、四輪交鋒、你逐組裁決。"
                   "這頁嵌的是獨立運行的 A5 服務，需要它在 8130 開著。")
        import streamlit.components.v1 as components
        components.iframe(A5_BRIEF_URL, height=1250, scrolling=True)
        return

    conversations = _api("/api/v1/conversations")
    names = {c["id"]: c["title"] for c in conversations}
    current = st.query_params.get("conversation", "")
    if current not in names:
        current = ""
    with st.sidebar:
        st.session_state.winter_selected_chat = current
        st.selectbox("研究對話", ["", *names],
                     format_func=lambda c: names.get(c, "建立新對話"), key="winter_selected_chat",
                     on_change=_select_conversation)
    with st.popover("研報版本與派工", icon=":material/tune:"):
        editions = list_editions()
        labels = {r["id"]:f"{r['week_end']} · {r['title']} · {r['id'][-6:]}" for r in editions}
        if selected := st.session_state.pop("winter_requested_edition", None):
            if selected in labels:
                st.session_state.winter_edition = selected
        report_id = st.selectbox("A1 封存研報", ["", *labels], key="winter_edition",
                                 format_func=lambda k: labels.get(k, "自動（投資諮詢使用完整研判）"))
        route = st.selectbox("交給", ["auto","a1","a3","a1_a3"],
                             format_func={"auto":"A5 自動派工","a1":"A1 研報","a3":"A3 回測","a1_a3":"A1 研報後交 A3 回測"}.get)
        paid = st.checkbox("請 A1 用已設定的 OpenAI 連線重新撰寫所選研報", value=False,
                           disabled=not report_id or route=="a3")
        paid = bool(paid and report_id and route!="a3")
        cap = DEFAULT_NATIVE_CAP_USD
        if paid:
            cap = st.number_input("本輪模型費用上限（美元）", min_value=0.05, max_value=3.0, value=0.80, step=0.05,
                                  key="winter_weekly_cap")
            st.caption("按送出後會使用該版本的封存證據撰稿。")
        elif not report_id and route != "a3":
            cap = st.number_input("本輪模型費用上限（美元）", min_value=0.10, max_value=15.0,
                                  value=DEFAULT_NATIVE_CAP_USD, step=0.10, key="winter_native_cap")
    if not report_id and route != "a3":
        if route == "auto":
            st.caption(f"A5 會根據問題和本段對話派工。模型派工與 A1 完整投資研判共用本輪 US${cap:g} 上限。")
        else:
            st.caption(f"A1 使用 Earlywinter 完整投資研判。本輪模型費用上限 US${cap:g}。")
        if not openai_key:
            st.caption("完整研判需要 OpenAI 連線，可在本分頁的「設定 → AI 與研究」設定。")
    jobs = _messages(current) if current else {}
    active = [j for j in jobs.values() if j["status"] in ("queued", "running")]
    if active:
        @st.fragment(run_every=1.0)
        def progress():
            for item in active:
                job = _api("/api/v1/jobs/" + item["id"])
                if job["status"] not in ("queued", "running"):
                    st.rerun()
                events = _api(f"/api/v1/jobs/{job['id']}/events")
                last = events[-1] if events else {}
                st.info(_activity_title(job))
                if last:
                    st.caption(f"{last['agent']} · {last['message']}")
        progress()
    if not current:
        st.caption("例如「最近有哪些值得跟進的投資方向？」或「中芯國際目前的估值是否合理？」")
    prompt = st.chat_input("問 A5，或請它回測剛才的投資假設",
                           disabled=bool(active), key="winter_a5_prompt")
    if prompt:
        options = {"report_id":report_id} if report_id else {}
        if paid:
            options.update(research_mode="weekly_research", allow_paid=True, max_usd=cap)
        elif not report_id and route != "a3" and cap != DEFAULT_NATIVE_CAP_USD:
            options["max_usd"] = cap
        draft = {"question":prompt, "route":("a1" if paid and route=="auto" else route),
                 "request_id":uuid4().hex, "options":options}
        st.session_state["winter_pending"] = draft
        _send(current, draft, openai_key)
    elif draft := st.session_state.get("winter_pending"):
        if st.button("重送上一則問題", icon=":material/refresh:"):
            _send(draft.get("conversation_id") or current, draft, openai_key)
