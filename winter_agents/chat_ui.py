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


#: A5 服務（PrismQuant Commander）。只取數據，用 Winter 自己的界面渲染。
A5_BASE = os.environ.get("A5_BASE_URL", "http://127.0.0.1:8130")

#: A5 每次生成晨報時會把分歧寫成這份快照。讀文件比調接口穩：
#: Streamlit 進程常帶著 HTTP_PROXY，本機請求會被帶進代理然後卡住。
A5_CONFLICTS_FILE = os.environ.get(
    "A5_CONFLICTS_FILE",
    "D:/WorkBuddy檔案/prismquant-a5-commander/data/conflicts.json")


def _a5(path, payload=None):
    """取 A5 的數據。

    分歧優先讀快照文件（A5 每次生成時寫好），讀不到才退回 HTTP。
    這樣即使 A5 服務沒開、或代理把本機請求吃掉，這一頁照樣能打開。
    """
    if path == "/api/v1/conflicts" and payload is None:
        try:
            with open(A5_CONFLICTS_FILE, encoding="utf-8") as fh:
                return json.load(fh), ""
        except Exception:
            pass          # 沒有快照 → 走下面的 HTTP

    import http.client
    from urllib.parse import urlsplit
    parts = urlsplit(A5_BASE)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 80
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn = http.client.HTTPConnection(host, port, timeout=20)
        conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        if resp.status >= 400:
            return None, f"HTTP {resp.status}: {raw[:120]}"
        return json.loads(raw), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:120]}"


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


#: A5 服務（PrismQuant Commander）。只取數據，用 Winter 自己的界面渲染。
A5_BASE = os.environ.get("A5_BASE_URL", "http://127.0.0.1:8130")

#: A5 每次生成晨報時會把分歧寫成這份快照。讀文件比調接口穩：
#: Streamlit 進程常帶著 HTTP_PROXY，本機請求會被帶進代理然後卡住。
A5_CONFLICTS_FILE = os.environ.get(
    "A5_CONFLICTS_FILE",
    "D:/WorkBuddy檔案/prismquant-a5-commander/data/conflicts.json")


def _a5(path, payload=None):
    """呼叫 A5 的端點。失敗回 (None, 錯誤字串)，由呼叫方決定怎麼顯示。"""
    import json as _json
    from urllib.request import ProxyHandler, Request, build_opener
    opener = build_opener(ProxyHandler({}))
    url = A5_BASE + path
    try:
        if payload is None:
            req = Request(url)
        else:
            req = Request(url, data=_json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"})
        with opener.open(req, timeout=20) as resp:
            return _json.loads(resp.read().decode("utf-8")), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:120]}"


def _round_html(r):
    """一輪發言：左邊編號，右邊帶色條的卡片。A1 藍、A2 紫。"""
    who = "A1 新聞面" if r.get("who") == "a1" else "A2 政策面"
    accent, bg = ("#2563eb", "rgba(37,99,235,.045)") if r.get("who") == "a1" \
        else ("#7c3aed", "rgba(124,58,237,.045)")
    return f"""<div style="display:grid;grid-template-columns:40px 1fr;gap:12px;align-items:start">
  <div style="font:600 10.5px/1.6 ui-monospace,Menlo,monospace;color:#b0b8c4;
              text-align:right;padding-top:15px;letter-spacing:.06em">{r.get("no") or ""}</div>
  <div style="border-left:2px solid {accent};background:{bg};
              border-radius:0 10px 10px 0;padding:12px 15px">
    <div style="font:500 10px/1.4 ui-monospace,Menlo,monospace;color:{accent};
                letter-spacing:.07em;margin-bottom:7px">{who}　·　{r.get("label") or ""}</div>
    <div style="font-size:13.5px;line-height:1.85;color:#334155">{r.get("text") or ""}</div>
  </div>
</div>"""


def _conflict_html(c, idx):
    rounds = "".join(_round_html(r) for r in (c.get("rounds") or []))
    return f"""<div style="border:1px solid #e4e8ef;border-radius:18px;background:#fff;
                    padding:24px 26px 22px;margin:4px 0 2px;
                    box-shadow:0 1px 2px rgba(16,24,40,.04),0 18px 40px -34px rgba(16,24,40,.3)">
  <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:16px">
    <span style="font:600 10.5px/1 ui-monospace,Menlo,monospace;color:#b0b8c4;letter-spacing:.1em">{idx:02d}</span>
    <span style="font-size:17.5px;font-weight:600;color:#0e131b;letter-spacing:-.01em">{c.get("topic") or ""}</span>
    <span style="font-size:10px;padding:3px 9px;border-radius:6px;background:#fdf8ef;
                 color:#8a6420;border:1px solid #eedfc4">方向相反</span>
  </div>
  {rounds}
  <div style="margin-top:18px;padding:14px 16px;border-radius:11px;background:#fdfaf3;
              border-left:2px solid #d9b978">
    <div style="font:600 10px/1.4 ui-monospace,Menlo,monospace;color:#8a6420;
                letter-spacing:.08em;margin-bottom:5px">系統裁決</div>
    <div style="font-size:12.5px;line-height:1.8;color:#4a3f28">{c.get("resolution") or "—"}</div>
    <div style="font:600 10px/1.4 ui-monospace,Menlo,monospace;color:#8a6420;
                letter-spacing:.08em;margin:12px 0 5px">作廢條件</div>
    <div style="font-size:12.5px;line-height:1.8;color:#4a3f28">{c.get("breaks_if") or "—"}</div>
  </div>
</div>"""


def show_conflicts():
    """分歧裁決：兩邊各自立論、互相回應，最後由使用者拍板。"""
    data, err = _a5("/api/v1/conflicts")
    if not data:
        st.error("讀不到分歧數據 —— A5 從沒生成過晨報（快照不存在），或者服務沒開。")
        st.code(f"快照：{A5_CONFLICTS_FILE}\n接口：{A5_BASE}/api/v1/conflicts"
                + (f"\n\n{err}" if err else ""), language="text")
        return

    conflicts = data.get("conflicts") or []
    if not conflicts:
        st.info("這次沒有檢測到方向相反的分歧 —— 新聞面與政策面看法一致。")
        return

    # 頁首
    conf_score = data.get("confidence")
    st.markdown(
        f"""<div style="margin:2px 0 22px">
  <div style="font:500 10px/1.4 ui-monospace,Menlo,monospace;color:#b0b8c4;
              letter-spacing:.16em;text-transform:uppercase;margin-bottom:8px">
    A5 · Conflict Adjudication</div>
  <div style="font-size:15px;line-height:1.7;color:#334155;max-width:720px">
    兩邊說法相反時，系統可以做裁決建議，但該拍板的是看這份報告的人。
    四輪聽完，你逐組表態。</div>
  <div style="display:flex;gap:18px;margin-top:14px;font:500 11px/1.5 ui-monospace,Menlo,monospace;color:#98a2b1">
    <span>主線　<b style="color:#334155;font-weight:600">{data.get("headline") or "—"}</b></span>
    <span>置信度　<b style="color:#334155;font-weight:600">{conf_score if conf_score is not None else "—"}</b></span>
    <span>分歧　<b style="color:#334155;font-weight:600">{len(conflicts)} 組</b></span>
  </div>
</div>""",
        unsafe_allow_html=True,
    )

    picks = st.session_state.setdefault("winter_stance", {})
    known = data.get("stances") or {}
    label = {"a1": "A1 新聞面", "a2": "A2 政策面", "neutral": "兩邊都不站"}

    for i, c in enumerate(conflicts, 1):
        topic = c["topic"]
        st.markdown(_conflict_html(c, i), unsafe_allow_html=True)

        hist = (known.get(topic) or {}).get("side")
        if hist and topic not in picks:
            st.caption(f"你上次站了 **{label.get(hist, hist)}**")
        picked = picks.get(topic)
        if picked:
            st.caption(f"✓ 你的裁決：**{label.get(picked, picked)}**（已寫入記憶）")

        cols = st.columns([1, 1, 1, 2])
        opts = [("a1", "我認同新聞面"), ("a2", "我認同政策面"), ("neutral", "兩邊都不站")]
        for j, (side, text) in enumerate(opts):
            if cols[j].button(text, key=f"st_{topic}_{side}", use_container_width=True,
                              type="primary" if picked == side else "secondary"):
                _a5("/api/v1/stance", {"topic": topic, "side": side})
                picks[topic] = side
                st.rerun()
        st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)

    if len(picks) >= len(conflicts):
        st.markdown("---")
        st.markdown("#### 你的裁決書")
        for c in conflicts:
            mine = picks.get(c["topic"])
            sys_side = "a2" if "政策面" in (c.get("resolution") or "") else (
                "a1" if "新聞面" in (c.get("resolution") or "") else "")
            same = sys_side and mine == sys_side
            st.markdown(f"- **{c['topic']}**　你選 {label.get(mine, mine)}　·　"
                        f"{'✓ 與系統一致' if same else '≠ 與系統不同'}")
        st.caption("立場存在 A5 的語義記憶裡，會隨時間衰減，也可以刪除。"
                   "它影響的是敘述角度，不影響事實判斷。")


def show_commander(*, openai_key=None):
    from winter_agents.a1 import list_editions

    # 兩個檢視：協作對話，和 A5 的分歧裁決（四輪交鋒）
    if st.query_params.get("view") == "conflict":
        view = "分歧裁決"
    else:
        view = st.radio("檢視", ["協作對話", "分歧裁決"], horizontal=True,
                        label_visibility="collapsed", key="winter_a5_view")
    if view == "分歧裁決":
        show_conflicts()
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
