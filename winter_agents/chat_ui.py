"""Assistant conversations and department handoffs in the Winter workbench."""
from collections import Counter
from functools import partial
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urldefrag, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import streamlit as st

from .native_research import MODEL as DEFAULT_RESEARCH_MODEL

try:
    from early_winter.workbench.i18n import output_language, tr
except ModuleNotFoundError as error:
    # Standalone agent tests and the gateway import this module from the release root.
    if error.name != "early_winter":
        raise
    from engine.src.early_winter.workbench.i18n import output_language, tr

BASE = os.environ.get("WINTER_COMMANDER_URL", "http://127.0.0.1:8766")
DEFAULT_NATIVE_CAP_USD = 3.0
RESEARCH_ROUTES = {"auto", "a1", "a1_a3"}
VISUAL_COMPOSER = True
VISUAL_RESEARCH = True
VISUAL_OCR_INDEX = True
VISUAL_CPU_OCR = True
STRATEGY_EDITS = True
INTRADAY_RESEARCH = True
STATE = {"queued":("等待中", "Queued"), "running":("進行中", "In progress"), "completed":("已完成", "Completed"), "failed":("未完成", "Incomplete"), "interrupted":("已中斷", "Interrupted")}
MODE_LABELS = {"company_research": ("個股資料研判", "Company analysis"), "market_outlook": ("市場方向摘要", "Market outlook"),
               "stock_discovery": ("本機個股研究", "Local stock research"),
               "archive": ("封存週報分析", "Archived weekly report analysis"), "weekly_research": ("指定週報撰稿", "Selected weekly report draft"),
               "investment_research": ("Earlywinter 完整投資研判", "Full Earlywinter investment analysis")}
INTENT_LABELS = {
    "visual_reading": ("圖文研究", "Document and image review"),
    "sources": ("助手查閱已保存的來源", "Assistant retrieved saved sources"), "result": ("助手查閱結果", "Assistant retrieved results"),
    "clarify": ("助手釐清問題", "Assistant requested clarification"), "order": ("助手回覆委託要求", "Assistant responded to the order request"),
    "chat": ("助手直接回覆", "Assistant replied directly"), "risk_status": ("助手查閱風控紀錄", "Assistant retrieved risk records"),
    "execution_status": ("助手查閱執行紀錄", "Assistant retrieved execution records"), "backtest_metrics": ("助手查閱回測結果", "Assistant retrieved backtest results"),
}
ROUTE_LABELS = {
    "news": ("助手 → 新聞收集部 → 新聞收集經理", "Assistant → News collection → News collection manager"),
    "risk": ("助手 → 風控部 → 風控經理", "Assistant → Risk control → Risk manager"),
    "execution": ("助手 → 模擬交易執行部 → 執行經理", "Assistant → Paper trading execution → Execution manager"),
    "a1": ("助手 → 投資分析部 → 投資分析經理", "Assistant → Investment analysis → Investment analysis manager"),
    "a3": ("助手 → 策略開發部 → 策略開發經理", "Assistant → Strategy development → Strategy development manager"),
    "a1_a3": ("助手 → 投資分析部 → 投資分析經理 → 策略開發部 → 策略開發經理", "Assistant → Investment analysis → Investment analysis manager → Strategy development → Strategy development manager"),
    "chat": ("助手直接回覆", "Assistant replied directly"),
}
ROLES = {
    "A5": ("助手", "Assistant"), "News": ("新聞收集經理", "News collection manager"),
    "A1": ("投資分析經理", "Investment analysis manager"), "A3": ("策略開發經理", "Strategy development manager"),
    "Risk": ("風控經理", "Risk manager"), "Execution": ("執行經理", "Execution manager"),
}
DEPARTMENT_ROUTES = {"news": "news", "research": "a1", "strategy": "a3", "risk": "risk", "execution": "execution"}


def _label(labels, code, fallback=""):
    pair = labels.get(code)
    return tr(*pair) if pair else fallback


def _event_line(event):
    if event.get("stage") == "dispatched" and event.get("department") in DEPARTMENT_ROUTES:
        label = _label(ROUTE_LABELS, DEPARTMENT_ROUTES[event["department"]])
        details = event.get("details") or {}
        if event["department"] == "research" and details.get("news_job_id"):
            count = details.get("news_source_count")
            if count == 0:
                return label + " · " + tr("新聞收集部未找到相符的本機來源", "News collection found no matching local sources")
            if isinstance(count, int) and count > 0:
                return label + " · " + tr(f"收到新聞收集部提供的 {count} 份待核對來源",
                                          f"Received {count} sources from news collection for verification")
        return label
    if event.get("stage") == "analyst_dispatched" and event.get("details", {}).get("analyst_name"):
        name = event["details"]["analyst_name"]
        followup = event["details"].get("reassessment")
        return (_label(ROLES, "A1") + " → " + tr(f"{name} 風格分析師", f"{name} persona") +
                (" · " + tr("補查後重評", "Reassessment") if followup else ""))
    actor = _label(ROLES, event.get("agent"), event.get("agent_label") or event.get("agent", ""))
    message = _role_text(event["message"])
    return f"{actor} · {message}" if not message.casefold().startswith(actor.casefold()) else message


def _role_text(message):
    # Legacy routing prose may mention an agent. Preserve IDs such as A1-abc123.
    return re.sub(r"(?<![A-Za-z0-9_-])(A1|A3|A5)(?![A-Za-z0-9_-])",
                  lambda match: _label(ROLES, match[1]), str(message or ""))


def _api(path, payload=None, research_key=None, strategy_key=None):
    request = Request(BASE + path, data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type":"application/json"})
    if research_key or strategy_key:
        base = urlsplit(BASE)
        if (base.scheme != "http" or base.hostname != "127.0.0.1" or base.username or base.password
                or base.path or base.query or base.fragment or path != "/api/v1/jobs"):
            raise ValueError(tr("工作階段的研究連線只可用於本機 Winter 派工。", "This session's research connection can only be used to dispatch jobs to Winter locally."))
        if research_key:
            request.add_unredirected_header("X-Winter-Research-Key", research_key)
        if strategy_key:
            request.add_unredirected_header("X-Winter-Strategy-Key", strategy_key)
    try:
        # A5 can spend 12 s choosing a route before it acknowledges a queued
        # job. Keep ordinary reads short, but allow dispatch to acknowledge it.
        timeout = 10
        if payload is not None and path == "/api/v1/departments/qlib-scenarios":
            timeout = 320
        elif payload is not None and path == "/api/v1/news-signal-replay":
            # CPU OCR and cloud research each handle their own per-batch deadlines.
            timeout = None if payload.get("use_model") else 90
        elif payload is not None and path.startswith("/api/v1/departments/paper/"):
            timeout = 85
        elif payload is not None and path == "/api/v1/jobs":
            timeout = 30
        with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.load(exc)["error"]
        except (ValueError, KeyError):
            detail = f"HTTP {exc.code}"
        raise ValueError(str(detail)) from exc


def _conversation_labels(conversations):
    labels = {row["id"]: row["title"] for row in conversations}
    counts = Counter([*labels.values(), tr("建立新對話", "New conversation")])
    used = set(counts)
    for row in conversations:
        title = row["title"]
        if counts[title] == 1:
            continue
        cid = row["id"]
        created = row.get("created_at", "")[:16].replace("T", " ")
        detail = " · ".join(filter(None, (created, cid.removeprefix("chat-")[:8])))
        label = f"{title}（{detail}）"
        # Streamlit restores options by their displayed label. Even a literal
        # conversation title must not collide with a generated label.
        while label in used:
            label = f"{label} · {cid}"
        used.add(label)
        labels[cid] = label
    return labels


def _select_conversation():
    chosen = st.session_state.winter_selected_chat
    st.session_state.pop("winter_followup_result", None)
    st.session_state.pop("winter_followup_archive", None)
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
            return tr("助手派工未完成", "The assistant could not assign the task")
        return tr("助手等待判斷派工", "Assistant is waiting to assign the task") if routing["source"] == "pending" else tr("助手正在判斷派工", "Assistant is choosing a department")
    label = _label(ROUTE_LABELS, job["route"], tr("助手派工", "Assistant task assignment"))
    if "departments" in job and job["route"] != "chat":
        actual = [DEPARTMENT_ROUTES[d] for d in job["departments"] if d in DEPARTMENT_ROUTES]
        if actual:
            label = " → ".join([_label(ROLES, "A5"),
                                *(_label(ROUTE_LABELS, route).split(" → ", 1)[1] for route in actual)])
        else:
            label = tr("助手派工", "Assistant task assignment")
    if job["route"] == "chat":
        label = _label(INTENT_LABELS, routing.get("intent"), label)
    state = _label(STATE, status, status)
    result = job.get("result") or {}
    draft = result.get("strategy_draft") or {}
    clarification = result.get("clarification") or {}
    if status == "completed" and (routing.get("intent") == "clarify" or
                                  (routing.get("intent") == "disclosure_comparison" and clarification.get("status") == "clarify")):
        state = tr("等待你補充", "Awaiting your reply")
    elif status == "completed" and (routing.get("intent") == "strategy_draft" or
                                    (routing.get("intent") == "disclosure_comparison" and draft)):
        draft_status = draft.get("status")
        if draft_status == "clarify":
            state = tr("等待你補充條件", "Awaiting your clarification")
        elif draft_status == "ready":
            state = tr("草稿已備妥", "Draft ready")
        else:
            state = tr("已整理策略草稿", "Strategy draft prepared")
    elif status == "completed" and job["route"] in ("risk", "execution"):
        state = tr("已轉交", "Handed off")
    return f"{label} · {state}"


def _activity(job):
    routing = job.get("routing") or {}
    with st.expander(tr("任務紀錄 · ", "Task history · ") + _activity_title(job)):
        source = {"rule": tr("派工規則", "Routing rule"), "model": tr("模型語意判斷", "Model-based routing"), "fallback": tr("備用派工規則", "Fallback routing rule")}.get(routing.get("source"))
        if source:
            st.text(" · ".join(filter(None, (source, _role_text(routing.get("reason"))))))
        cost = routing.get("cost_usd")
        if isinstance(cost, (int, float)) and (cost > 0 or routing.get("source") == "model"):
            details = tr(f"助手派工費用估算上限 US${cost:.4f}", f"Estimated routing cost up to US${cost:.4f}")
            if isinstance(routing.get("cap_usd"), (int, float)):
                details += tr(f"，本輪總上限 US${routing['cap_usd']:g}", f", within the US${routing['cap_usd']:g} limit for this request")
            st.caption(details)
        for event in _api(f"/api/v1/jobs/{job['id']}/events"):
            st.write(_event_line(event))
        st.caption(tr(f"任務 {job['id']} · 追蹤 {job.get('trace_id', '')}", f"Task {job['id']} · Trace {job.get('trace_id', '')}"))


def _source_documents(sources):
    """Count one official document URL per publication time, retaining every evidence receipt."""
    groups = {}
    for index, source in enumerate(sources):
        scope = source.get("document_scope")
        url = source.get("url")
        observed = (source.get("published_at"), source.get("available_at"))
        key = (index,)
        if (scope in ("official_document_excerpt", "official_filing_financials")
                and isinstance(url, str) and url.startswith(("https://", "http://")) and any(observed)):
            key = (url, *observed)
        groups.setdefault(key, []).append(source)
    return list(groups.values())


def _show_document(group, item_id):
    source = group[0]
    title = source.get("title") or source["id"]
    if len(group) > 1 and source.get("filing_label"):
        title = tr("美國證交會申報", "SEC filing")
        if source.get("filed_on"):
            title += " · " + source["filed_on"]
    url = source.get("url") or ""
    if urlsplit(url).scheme in ("https", "http"):
        st.link_button(title, url, icon=":material/open_in_new:", key=f"source-{item_id}-{source['id']}")
    else:
        st.write(title)
    ids = ", ".join(row["id"] for row in group)
    scope = source.get("document_scope")
    if scope == "provider_filing_directory":
        st.caption(" · ".join(filter(None, (ids, tr("Yahoo Finance MCP 申報目錄快照", "Yahoo Finance MCP filing directory snapshot"),
                                             source.get("date")))))
        for link in source.get("filing_links", []):
            label = f"{link['form']} · {tr('申報日', 'Filed')} {link['filed_on']}"
            st.markdown(f"[{label}]({link['url']})")
    elif scope == "official_filing_financials":
        providers = list(dict.fromkeys(row["filing_provider"] for row in group if row.get("filing_provider")))
        filed = source.get("filed_on")
        date_label = tr("申報日 ", "Filed ") + filed if filed else None
        st.caption(" · ".join(filter(None, [ids, tr("SEC 申報數據", "SEC filing data"), *providers, date_label])))
    elif scope == "user_document_excerpt":
        st.caption(" · ".join(filter(None, [ids, tr("使用者分享的 PDF", "User-shared PDF"), source.get("date")])))
    else:
        st.caption(" · ".join(str(x) for x in (ids, source.get("date")) if x))
    pdf_pages = {}
    for row in group:
        for page in row.get("pdf_pages", []):
            key = (page["doc_id"], page["page"])
            pdf_pages.setdefault(key, {})[row["id"]] = page
    for (doc_id, number), passages in pdf_pages.items():
        from early_winter.document_library import read_page_pdf

        refs = ", ".join(passages)
        label = tr(f"原始 PDF 第 {number} 頁", f"Original PDF page {number}") + f" · {refs}"
        key = f"pdf-page-{item_id}-{source['id']}-{doc_id}-{number}"
        if urlsplit(url).scheme in ("http", "https"):
            st.link_button(label, f"{urldefrag(url).url}#page={number}", key=key + "-publisher")
            label = tr(f"下載保存的第 {number} 頁", f"Download saved page {number}")
        filename = re.sub(r"[^\w.-]+", "-", title, flags=re.UNICODE).strip("-")[:100] or doc_id[:12]
        st.download_button(label, partial(read_page_pdf, doc_id, number),
                           file_name=f"{filename.removesuffix('.pdf')}-p{number}.pdf", mime="application/pdf",
                           key=key, on_click="ignore")
        for excerpt in dict.fromkeys(page["excerpt"] for page in passages.values()):
            st.text(excerpt)
        for warning in dict.fromkeys(w for page in passages.values() for w in page.get("warnings", [])):
            st.caption(warning)
    versions, details = {}, {}
    for row in group:
        digest = row.get("document_sha256")
        versions.setdefault(digest, []).append(row["id"])
        if row.get("filing_detail"):
            key = ("calculation", row.get("filing_label", ""), row["filing_detail"])
            details.setdefault(key, []).append(row["id"])
        for literal in row.get("financial_table_rows", []):
            details.setdefault(("table", "", literal), []).append(row["id"])
    if len(versions) > 1:
        for digest, receipt_ids in versions.items():
            version = f"SHA-256 {digest[:12]}" if digest else tr("無文件雜湊", "Document hash unavailable")
            st.caption(f"{tr('文件快照', 'Document snapshot')} · {version} · {', '.join(receipt_ids)}")
    for (kind, label, detail), receipt_ids in details.items():
        if len(group) > 1 or label:
            st.caption(" · ".join(x for x in (label, ", ".join(dict.fromkeys(receipt_ids))) if x))
        if kind == "calculation":
            st.markdown(detail)
        else:
            st.text(detail)


def _open_handoff(workspace, version_id):
    st.session_state["workspace"] = workspace
    if version_id:
        st.session_state["department_requested_version"] = version_id
        st.session_state["department_handoff_page"] = workspace
    else:
        st.session_state.pop("department_requested_version", None)
        st.session_state.pop("department_handoff_page", None)


def _open_factor(factor_id, report_id=None):
    st.session_state.pop("vibe_daily_factor_origin", None)
    st.session_state.pop("vibe_factor_return_brief", None)
    st.session_state.update(workspace="Vibe 因子研究",
                            winter_factor_request=None if report_id else factor_id)
    if report_id:
        st.session_state.update(zoo_view="history", zoo_history_id=report_id)


def _confirm_strategy(cid, draft_id):
    request = {"question": tr("確認並回測", "Confirm and backtest"), "route": "auto",
               "options": {"confirm_draft_id": draft_id, "output_language": output_language(), "allow_paid": False},
               "request_id": "confirm-" + draft_id}
    st.session_state["winter_pending"] = request
    _send(cid, request)


def _trade_audit(artifact):
    full = artifact["full"]
    labels = {"buy": tr("買入", "Buy"), "sell": tr("賣出", "Sell")}
    with st.expander(tr("核對全期訊號與逐筆成交", "Inspect full-period signals and fills")):
        from .strategy_rules import describe_condition
        spec = artifact["rule_spec"]
        st.write(tr("買入", "Buy") + " · " + describe_condition(spec["entry"], output_language()))
        st.write(tr("賣出", "Sell") + " · " + describe_condition(spec["exit"], output_language()))
        signals = full["signals"]
        fills = full["fills"]
        st.caption(tr(f"全期有 {len(signals)} 個訊號，{len(fills)} 筆模擬成交。金額以美元計。",
                      f"{len(signals)} signals and {len(fills)} simulated fills in the full period. Amounts are in USD."))
        if signals:
            fields = {"previous_date": ("上次收市日", "Previous close date"), "previous_fast": ("上期快線", "Previous fast SMA"),
                      "previous_slow": ("上期慢線", "Previous slow SMA"), "fast": ("當期快線", "Fast SMA"), "slow": ("當期慢線", "Slow SMA"),
                      "previous_pivot_date": ("前一轉折日", "Previous pivot date"), "previous_pivot_close": ("前一轉折價", "Previous pivot close"),
                      "previous_histogram": ("前一轉折柱值", "Previous histogram"), "pivot_date": ("本次轉折日", "Pivot date"),
                      "pivot_close": ("本次轉折價", "Pivot close"), "histogram": ("本次轉折柱值", "Histogram"),
                      "from": ("比較起點", "Lookback date"), "excess_pp": ("超額回報（百分點）", "Excess return (pp)"),
                      "threshold_pp": ("門檻（百分點）", "Threshold (pp)")}
            rows = [{tr("訊號日", "Signal date"): s["date"], tr("方向", "Side"): labels.get(s["side"], s["side"]),
                     **{tr(*label): s["details"][key] for key, label in fields.items() if key in s["details"]},
                     **s["details"].get("operands", {})} for s in signals]
            st.dataframe(rows, hide_index=True)
        if fills:
            reasons = {"stop_loss": tr("止蝕", "Stop loss"), "take_profit": tr("止盈", "Take profit"),
                       "trailing_stop": tr("移動止蝕", "Trailing stop"),
                       "max_holding_days": tr("持有上限", "Holding limit"), "signal": tr("訊號", "Signal")}
            rows = [{tr("決策時間", "Decision time"): f["decision_at"],
                     tr("成交時間", "Fill time"): (f["executed_at"][:10] + tr(" 盤中", " intraday")
                                              if f.get("time_precision") == "session" else f["executed_at"]),
                     tr("方向", "Side"): labels.get(f["side"].lower(), f["side"]), tr("股數", "Shares"): f["shares"],
                     tr("模擬成交價", "Fill price"): f["execution_price"],
                     tr("觸發原因", "Trigger"): reasons.get(f.get("exit_reason") or "signal", ""),
                     tr("觸發價格", "Trigger price"): f.get("trigger_price")} for f in fills]
            st.dataframe(rows, hide_index=True, alt=tr("逐筆成交與觸發原因", "Simulated fills and their triggers"))


def _show_report_origin(source, selected_idea=None):
    with st.expander(tr("來源研報", "Source report")):
        st.text(source["title"])
        st.text(tr("資料截至 ", "Data as of ") + source["as_of"])
        st.text(tr("研報版本 ", "Report revision ") + source["revision_id"])
        conditions = source.get("trade_conditions") or {}
        ideas = source.get("ideas") or []
        if selected_idea is None and len(ideas) == 1:
            selected_idea = 1
        if isinstance(selected_idea, int) and 1 <= selected_idea <= len(ideas):
            idea = ideas[selected_idea - 1]
            st.text(tr("研報建議", "Report recommendation") + f" {selected_idea} · " +
                    " · ".join(x for x in (idea.get("instrument"), idea.get("direction")) if x))
            conditions = idea
        for key, label in (("entry", tr("研報的參與條件", "Report entry condition")),
                           ("exit", tr("研報的改判條件", "Report invalidation condition"))):
            if conditions.get(key):
                st.text(f"{label} · {conditions[key]}")
        for reference in source.get("evidence", []):
            st.text(" · ".join(str(reference[key]) for key in ("id", "title") if reference.get(key)))


def _portfolio_audit(artifact, message_id):
    import pandas as pd
    names = {"ranked_top3": tr("每週首三名", "Weekly top three"),
             "equal_hold": tr("全體等權買入持有", "Buy and hold all eleven"),
             "equal_weekly": tr("全體每週等權", "Weekly equal weight, all eleven")}
    runs = artifact["strategies"]
    values = {label: {day["date"]: day["nav"] for day in runs[key]["nav"]} for key, label in names.items()}
    nav = pd.DataFrame(values).rename_axis("date").reset_index()
    st.line_chart(nav, x="date", y=list(names.values()), y_label=tr("淨資產（美元）", "Net assets (USD)"),
                  alt=tr("三個組合的每日扣成本淨值", "Daily net asset values after costs for the three portfolios"))
    from .vibe_ranking_ui import show_ranking
    show_ranking(artifact, key=f"vibe-chat-{message_id}")
    from .gs_quant_ui import show_risk
    show_risk(artifact, key=f"gs-chat-{message_id}")
    with st.expander(tr("查看每週排名與成交", "Inspect weekly rankings and fills")):
        weeks = {row["signal_date"]: row for row in artifact["rankings"]}
        if not weeks:
            return
        selected = st.selectbox(tr("訊號日", "Signal date"), sorted(weeks, reverse=True), key=f"qlib-week-{message_id}")
        week = weeks[selected]
        st.caption(tr("成交日", "Execution date") + " · " + (week["trade_date"] or "—"))
        st.dataframe([{tr("排名", "Rank"): rank, "ETF": entry["symbol"],
                       tr("20 日升幅 %", "20-session return %"): round(entry["score"] * 100, 3),
                       tr("獲選", "Selected"): entry["symbol"] in week["selected"]}
                      for rank, entry in enumerate(week["ranking"], 1)], hide_index=True,
                     alt=tr("所選週的板塊動能排名", "Sector momentum rankings in the selected week"))
        portfolio = st.selectbox(tr("查看成交的組合", "Portfolio fills"), list(names),
                                 format_func=names.get, key=f"qlib-fills-{message_id}")
        fills = [row for row in runs[portfolio]["fills"] if row["signal_date"] == selected]
        if fills:
            st.dataframe([{tr("日期", "Date"): row["date"], "ETF": row["symbol"],
                           tr("方向", "Side"): tr("買入", "Buy") if row["side"].lower() == "buy" else tr("賣出", "Sell"),
                           tr("股數", "Shares"): row["shares"], tr("成交價", "Fill price"): row["price"],
                           tr("佣金", "Commission"): row["commission"], tr("滑價金額", "Slippage"): row["slippage"]}
                          for row in fills], hide_index=True,
                         alt=tr("所選週與組合的逐筆成交和成本", "Fills and costs for the selected week and portfolio"))
        else:
            st.caption(tr("該組合這一週沒有成交。", "This portfolio had no fills that week."))


def _comparison_detail(step, artifact, question, current_draft):
    from .result_sources_ui import show_department_sources
    st.caption(question)
    st.markdown(artifact.get("markdown") or artifact.get("summary") or "")
    show_department_sources(artifact, f"comparison-{step}-{artifact.get('id', '')}")
    if step == "report" and artifact.get("revision_id"):
        st.caption(tr("研報版本 ", "Report revision ") + artifact["revision_id"])
    if step == "draft" and artifact.get("report_context"):
        _show_report_origin(artifact["report_context"], artifact.get("report_idea"))
        if current_draft:
            st.caption(tr("回到原任務後，可輸入「觀察期改為 10 個交易日」或「用過去三年」。",
                          "Return to this task and reply, for example, “window 10 trading sessions” or “sample period 2020 to 2025”."))
    with st.expander(tr("版本與資料", "Version and data")):
        st.json(artifact, expanded=False)
    if st.button(tr("返回原任務", "Return to task"), icon=":material/arrow_back:"):
        st.rerun()


def _strategy_library_link(artifact, key):
    from .strategy_department_page import open_library_item
    identifier = artifact.get("draft_job_id") or artifact.get("draft_id")
    if identifier:
        st.button(tr("在策略庫查看這版草稿", "View this draft in the strategy library"),
                  key=f"library-draft-{key}", icon=":material/assignment:",
                  on_click=open_library_item, args=(identifier,))


def _comparison_task(job, origin, *, current_draft=False):
    """Keep each disclosure handoff bound to its saved task and draft revision."""
    result = job["result"]
    original = origin["result"]
    news, report = original.get("news") or {}, original.get("a1") or {}
    draft = result.get("strategy_draft") or {}
    clarification = result.get("clarification") or {}
    departments = (("news", tr("新聞收集部", "News collection")),
                   ("report", tr("投資分析部", "Investment analysis")),
                   ("draft", tr("策略開發部", "Strategy development")))
    labels = {"news": tr("公告來源", "Announcement sources"), "report": tr("比較結論", "Comparison findings"),
              "draft": tr("策略草稿", "Strategy draft") + (f" v{draft['revision']}" if draft.get("revision") else "")}
    artifacts = {"news": news, "report": report, "draft": draft}
    title = " · ".join(filter(None, [tr("公告比較", "Announcement comparison"), " / ".join(news.get("symbols") or [])]))
    st.markdown(f"**{title}**")
    if report.get("summary") and job["id"] == origin["id"]:
        st.markdown(report["summary"])
    if clarification.get("summary"):
        st.info(clarification["summary"])
    elif current_draft and draft.get("open_questions"):
        st.info(draft["open_questions"][0]["prompt"])

    with st.container(horizontal=True):
        for step, department in departments:
            if artifacts[step] and (step != "news" or news.get("evidence")):
                if st.button(labels[step], key=f"disclosure-{job['id']}-{step}", help=department):
                    question = (origin.get("routing") or {}).get("original_question") or origin["question"]
                    detail = st.dialog(department + " · " + labels[step], width="large")(_comparison_detail)
                    detail(step, artifacts[step], question, current_draft)
        if draft.get("type") == "strategy_draft":
            _strategy_library_link(draft, "comparison-" + job["id"])
    _activity(job)


def _messages(cid, cap=DEFAULT_NATIVE_CAP_USD, jobs=None):
    from .portfolio_draft import METHOD
    if jobs is None:
        jobs = {j["id"]:j for j in _api(f"/api/v1/conversations/{cid}/jobs")}
    messages = _api(f"/api/v1/conversations/{cid}/messages")
    busy = any(j["status"] in ("queued", "running") for j in jobs.values())
    latest = next(iter(jobs.values()), {})
    seen = set()
    for item in messages:
        job = jobs.get(item.get("job_id")) or {}
        comparison = (job.get("routing") or {}).get("intent") == "disclosure_comparison"
        result = job.get("result") or {}
        draft = result.get("strategy_draft") or {}
        origin = job if comparison else jobs.get(job.get("report_job_id")) or {}
        report_revision = ((origin.get("result") or {}).get("a1") or {}).get("revision_id")
        event_revision = (draft.get("report_basis") == "event_study" and
                          (origin.get("routing") or {}).get("intent") == "disclosure_comparison" and
                          report_revision and (draft.get("report_context") or {}).get("revision_id") == report_revision)
        if (item["role"] != "user" and job.get("status") == "completed" and
                ((comparison and not draft and result.get("news")) or event_revision)):
            if job["id"] not in seen:
                with st.chat_message("assistant"):
                    current_draft = job["id"] in (latest.get("id"), (latest.get("routing") or {}).get("draft_job_id"))
                    _comparison_task(job, origin, current_draft=current_draft)
                seen.add(job["id"])
            continue
        with st.chat_message("user" if item["role"] == "user" else "assistant"):
            artifact = item.get("artifact") or {}
            if item["role"] != "user":
                label = _label(MODE_LABELS, artifact.get("source_mode"))
                if artifact.get("source_mode") == "investment_research" and artifact.get("research_model"):
                    label = f"{label} · {artifact['research_model']}"
                if artifact.get("type") == "assistant_chat":
                    if artifact.get("answer_model"):
                        label = artifact["answer_model"]
                    elif artifact.get("source_mode") == "model_chat":
                        label = tr("OpenAI 對話回覆", "OpenAI chat reply")
                    elif artifact.get("source_mode") == "assistant_rules":
                        label = tr("助手功能說明", "Assistant capabilities")
                actor = _label(ROLES, item.get("agent") or "A5", item.get("agent_label") or item.get("agent", ""))
                st.caption(" · ".join(x for x in [actor, label] if x))
            body = artifact.get("markdown") or item["content"]
            if artifact.get("type") == "visual_reading":
                from .visual_ui import visual_reading_ui
                visual_reading_ui(artifact, job)
            elif item["role"] == "user" and (job.get("request_id") or "").startswith("XR-"):
                st.text(body)
            else:
                st.markdown(_role_text(body) if item["role"] != "user" and not artifact else body)
            if artifact and artifact.get("type") != "visual_reading":
                if artifact.get("lab"):
                    from .lab_ui import display
                    display(artifact,item["id"],tr)
                from .result_sources_ui import show_calculation, show_department_sources, show_report_action
                show_report_action(artifact, item["id"])
                show_calculation(artifact)
                show_department_sources(artifact, item["id"])
                if comparison and artifact.get("type") == "report" and artifact.get("revision_id"):
                    st.caption(tr("研報版本 ", "Report revision ") + artifact["revision_id"])
                if artifact.get("type") == "comparison_question" and artifact.get("evidence_ids"):
                    st.caption(tr("相關證據 ", "Related evidence ") + ", ".join(artifact["evidence_ids"]))
                if artifact.get("type") == "blend_pool_input":
                    from .strategy_idea_ui import stage_idea
                    st.button(tr("核對股票池及行情", "Check stock pool and quotes"),key=f"blend-pool-{item['id']}",
                              on_click=stage_idea,args=(artifact["idea"],),kwargs=artifact["universe"])
                if artifact.get("type") in ("blend_idea_draft", "strategy_draft"):
                    _strategy_library_link(artifact, item["id"])
                    if artifact.get("visual_source_job_id"):
                        if receipt := artifact.get("receipt"):
                            st.caption(tr("文字改稿", "Text revision") + f" · {receipt['model']} · US${receipt['cost_usd']:.6f}")
                        from .intraday_ui import panel as intraday_panel
                        from .strategy_rsi.navigation import draft_button
                        draft_button(artifact,"chat-"+str(item["id"]))
                        intraday_panel(artifact,"a3-chat-"+str(item["id"]))
                        st.download_button(tr("下載策略草稿", "Download strategy draft"), body.encode("utf-8-sig"),
                                           file_name=f"Winter-strategy-v{artifact['revision']}.md", mime="text/markdown",
                                           key=f"visual-design-{item['id']}", on_click="ignore")
                if artifact.get("type") == "vibe_paper_navigation":
                    from .vibe_paper_ui import show_chat_handoffs
                    show_chat_handoffs(artifact, item["id"])
                if artifact.get("type") == "vibe_news_brief":
                    from .vibe_daily_ui import _goto
                    st.button(tr("到新聞收集部查看簡報", "Open brief in News collection"), key=f"daily-news-{item['id']}",
                              on_click=_goto, args=("news",artifact.get("brief_id")), icon=":material/article:")
                if artifact.get("type") == "vibe_factor":
                    st.button(tr("在策略開發部查看因子", "Inspect factor in Strategy development"),
                              key=f"vibe-factor-{item['id']}", on_click=_open_factor,
                              args=(artifact.get("factor_id"), artifact.get("report_id")), icon=":material/analytics:")
                if artifact.get("report_context"):
                    _show_report_origin(artifact["report_context"], artifact.get("report_idea"))
                if artifact.get("type") == "strategy_draft" and artifact.get("spec"):
                    spec = artifact["spec"]
                    sides = [(label, spec[side]["expr"]) for side, label in
                             (("entry", tr("買入", "Buy")), ("exit", tr("賣出", "Sell")))
                             if side in spec and spec[side]["kind"] == "expression"]
                    if sides:
                        with st.expander(tr("查看經理寫成的回測公式", "Inspect the manager’s executable formulas")):
                            for label, formula in sides:
                                st.caption(label)
                                st.code(formula, language=None)
                            for clause in artifact.get("clause_coverage", []):
                                roles = {"entry": tr("買入", "Entry"), "exit": tr("賣出", "Exit"),
                                         "both": tr("買賣", "Entry and exit"), "settings": tr("設定", "Settings"),
                                         "superseded": tr("已由讀者修改", "Revised by reader")}
                                st.text(f"{roles[clause['applies_to']]} · {clause['quote']}")
                if artifact.get("draft_source") == "model" and (usage := artifact.get("model_usage")):
                    st.caption(tr("OpenAI 協助起草", "Drafted with OpenAI") + " · " + usage["model"])
                if (artifact.get("type") == "strategy_draft" and artifact.get("status") == "clarify"
                        and artifact.get("draft_source") != "model" and any(
                            q.get("slot") == "definition" for q in artifact.get("open_questions", []))):
                    st.caption(tr("可直接回答經理的問題。若要用 OpenAI 協助理解自由描述，可在「設定」選擇 OpenAI 並輸入本次連線的金鑰，再送出條件。",
                                  "Reply directly, or enter your session key under Settings → OpenAI and resend the conditions for model-assisted drafting."))
                if artifact.get("type") == "strategy_draft" and artifact.get("status") == "ready" and item.get("can_confirm"):
                    if st.button(tr("確認這版條件並回測", "Confirm these rules and backtest"), type="primary",
                                 key="confirm-rule-" + artifact["draft_job_id"], disabled=busy):
                        _confirm_strategy(cid, artifact["draft_job_id"])
                if artifact.get("type") in ("qlib_comparison", "qlib_comparison_pair"):
                    ids = artifact.get("comparison_ids") or [artifact.get("comparison_id")]
                    for index, comparison_id in enumerate(ids):
                        if isinstance(comparison_id, str) and re.fullmatch(r"QC-[a-f0-9]{64}", comparison_id):
                            label = tr("在策略開發部查看這次比較", "Open this comparison in Strategy Development")
                            if len(ids) == 2:
                                label = (tr("查看上一個策略的紀錄", "Open the earlier strategy") if index == 0
                                         else tr("查看新策略的紀錄", "Open the newer strategy"))
                            st.link_button(label, f"{BASE}/?view=qlib-scenarios&comparison={comparison_id}",
                                           icon=":material/open_in_new:", key=f"qlib-comparison-{item['id']}-{index}")
                if artifact.get("strategy_version") == "custom_rules_v1":
                    _trade_audit(artifact)
                if artifact.get("strategy_version") in ("custom_rules_v1", "sector_rotation_v1"):
                    with st.expander(tr("匯出這次回測", "Export this backtest")):
                        import pandas as pd
                        tag = artifact["id"]
                        st.download_button(tr("下載規則與完整回測紀錄", "Download rules and full backtest"),
                                           json.dumps(artifact, ensure_ascii=False, indent=2).encode("utf-8"),
                                           f"Winter-{tag}.json", "application/json", key=f"bt-json-{item['id']}", on_click="ignore")
                        if artifact["full"].get("fills"):
                            st.download_button(tr("下載全期成交明細", "Download full-period fills"),
                                               pd.DataFrame(artifact["full"]["fills"]).to_csv(index=False).encode("utf-8-sig"),
                                               f"Winter-{tag}-fills.csv", "text/csv", key=f"bt-csv-{item['id']}", on_click="ignore")
                if artifact.get("strategy_version") == "sector_rotation_v1":
                    import pandas as pd
                    study = artifact["full"]
                    st.line_chart(pd.DataFrame(study["nav"]), x="date", y="nav",
                                  y_label=tr("淨資產（美元）", "Net asset value (USD)"), alt=tr("板塊輪動淨值", "Sector rotation NAV"))
                    with st.expander(tr("查看歷次調倉", "Inspect rebalances")):
                        st.dataframe(study["selections"], hide_index=True, alt=tr("信號日、成交日及持股", "Signals, dates and holdings"))
                elif artifact.get("strategy_version") == METHOD:
                    _portfolio_audit(artifact, item["id"])
                if artifact.get("type") == "department_handoff" and artifact.get("workspace") in ("策略審批", "策略執行"):
                    workspace = artifact["workspace"]
                    st.button(tr("開啟風控部", "Open risk control") if workspace == "策略審批" else
                              tr("開啟模擬交易執行部", "Open paper trading execution"),
                              key=f"department-handoff-{item['id']}", on_click=_open_handoff,
                              args=(workspace, artifact.get("version_id") or (
                                  artifact["versions"][0]["id"] if len(artifact.get("versions") or []) == 1 else None)))
                holdout = artifact.get("holdout", {})
                if holdout.get("nav") and artifact.get("strategy_version") != "sector_rotation_v1":
                    import pandas as pd
                    benchmark = artifact.get("benchmark") or "SPY"
                    nav = pd.DataFrame(holdout["nav"]).rename(columns={"strategy":tr("策略", "Strategy"), "benchmark":benchmark})
                    st.line_chart(nav, x="date", y=[tr("策略", "Strategy"),benchmark], x_label=tr("後段留出期間", "Holdout period"),
                                  y_label=tr("淨資產（美元）", "Net asset value (USD)"))
                sources = [s for s in artifact.get("evidence", []) if isinstance(s, dict)]
                if sources:
                    documents = _source_documents(sources)
                    with st.expander(tr(f"原始來源（{len(documents)}）", f"Original sources ({len(documents)})")):
                        for group in documents:
                            _show_document(group, item["id"])
                if (not comparison and artifact.get("type") == "report" and item.get("job_id") and artifact.get("id")
                        and artifact.get("revision_id") and artifact.get("status") not in
                        ("incomplete", "insufficient_evidence", "failed")):
                    if st.button(tr("依這份研報擬定策略", "Draft a strategy from this report"),
                                 key=f"draft-report-{item['id']}", disabled=busy):
                        question = tr("把這個投資想法變成一個可以回測的策略",
                                      "Turn this investment idea into a backtestable strategy")
                        draft = {"question": question, "route": "auto", "request_id": uuid4().hex,
                                 "options": {"report_job_id": item["job_id"], "output_language": output_language(),
                                             "max_usd": cap}}
                        st.session_state["winter_pending"] = draft
                        _send(cid, draft)
                if not comparison and artifact.get("type") == "report" and artifact.get("hypothesis"):
                    if st.button(tr("回測這份研報的價格假設", "Backtest this report's price hypothesis"), key=f"test-report-{item['id']}", icon=":material/timeline:"):
                        draft = {"question":tr("回測這一版研報的價格假設", "Backtest the price hypothesis in this version of the report."), "route":"a3",
                                 "options":{"report_job_id":item["job_id"], "output_language":output_language()}, "request_id":uuid4().hex}
                        st.session_state["winter_pending"] = draft
                        _send(cid, draft)
                with st.expander(tr("版本與資料", "Version and data")):
                    st.json(artifact, expanded=False)
            if item["role"] != "user" and job and job["id"] not in seen:
                _activity(job)
                seen.add(job["id"])
    return jobs


def _strategy_session_key(route, options):
    if (not options.get("lab_cloud") and options.get("research_provider", "openai") == "openai"
            and route in ("auto", "a3", "a1_a3") and not options.get("confirm_draft_id")
            and options.get("allow_paid") is True and st.session_state.get("ai_provider") == "openai"):
        return st.session_state.get("ai_api_key", "").strip()
    return None


def _send(cid, draft, research_key=None):
    if not cid:
        cid = _api("/api/v1/conversations", {"title":draft["question"][:65]})["id"]
        st.query_params["conversation"] = cid
    draft["conversation_id"] = cid
    options = draft.get("options", {})
    uses_connection = (
        (draft.get("route", "auto") in RESEARCH_ROUTES
         or (draft.get("route") == "a3" and (options.get("lab_cloud") is True or options.get("autonomous_research") is True))
         or (draft.get("route") == "chat" and options.get("visual_cloud") is True))
        and options.get("research_provider", "openai") == "openai"
        and options.get("allow_paid") is True
        and (not options.get("report_id") or options.get("research_mode") == "weekly_research")
    )
    if (options.get("lab_cloud") or options.get("visual_cloud")) and (not uses_connection or not research_key):
        st.error(tr("本題缺少有效的雲端研究授權或連線，請檢查設定後重新送出。",
                    "This study needs permission and a valid cloud connection. Check settings and resubmit."))
        return
    keys = {"research_key": research_key if uses_connection else None}
    if strategy_key := _strategy_session_key(draft.get("route", "auto"), options):
        keys["strategy_key"] = strategy_key
    job = _api("/api/v1/jobs", draft, **keys)
    if (draft.get("request_id") or "").startswith("XR-"):
        from . import vibe_source_review
        vibe_source_review.remember(draft["request_id"], job)
        st.session_state.pop("source_review_staged", None)
    else:
        st.session_state.pop("winter_pending", None)
        st.session_state.pop("winter_followup_result", None)
        st.session_state.pop("winter_followup_archive", None)
    st.rerun()


def _compose_example(prompt):
    # Streamlit consumes pre-filled text separately from chat submission.
    st.session_state["winter_a5_prompt"] = prompt


def _suggestions():
    examples = (
        ("newspaper", tr("市場動態", "Markets"),
         tr("最近有哪些值得跟進的市場消息？", "Which recent market stories deserve a closer look?")),
        ("monitoring", tr("策略回測", "Backtesting"),
         tr("回測 XLE，雙均線(5,20)，金叉買入，死叉賣出，止蝕 5%，止盈 10%。",
            "Backtest XLE. Buy when RSI(14) < 30, sell when RSI(14) > 70, stop loss 5%, take profit 10%.")),
        ("shield", tr("風控檢查", "Risk review"),
         tr("目前有哪些模擬策略仍待風控審批？", "Which paper strategies are awaiting risk review?")),
    )
    with st.container(key="winter-examples", gap="xsmall"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown(tr("**常用提問**", "**Suggested questions**"))
            st.caption(tr("點選填入，編輯後再送出", "Choose a draft, edit it and send when ready"))
        with st.container(key="winter-questions", horizontal=True, gap="small"):
            for i, (icon, label, question) in enumerate(examples):
                st.button(f"**{label}**  \n{question}", key=f"winter-prompt-{i}", width="stretch",
                          icon=f":material/{icon}:", on_click=_compose_example, args=(question,))


def show_commander(*, openai_key=None, research_model=None, autonomous=False, attachment_store=None, toolbar=None):
    from early_winter.workbench.research_api import RATES
    from winter_agents.a1 import list_editions

    configured_model = research_model if research_model in RATES else None
    if not configured_model:
        research_model = DEFAULT_RESEARCH_MODEL
    conversations = _api("/api/v1/conversations")
    names = _conversation_labels(conversations)
    current = st.query_params.get("conversation", "")
    if current not in names:
        current = ""
    jobs = {j["id"]: j for j in _api(f"/api/v1/conversations/{current}/jobs")} if current else {}
    with st.sidebar:
        st.session_state.winter_selected_chat = current
        conversation_options = {"": tr("建立新對話", "New conversation"), **names}
        st.selectbox(tr("研究對話", "Research conversations"), ["", *names],
                     format_func=conversation_options.get, key="winter_selected_chat",
                     on_change=_select_conversation)
    consent_epoch = st.session_state.get("winter_consent_epoch", 0)
    options_host = toolbar if toolbar is not None else st
    with options_host.popover(tr("研報版本與派工", "Routing"), icon=":material/tune:"):
        editions = list_editions()
        labels = {r["id"]:f"{r['week_end']} · {r['title']} · {r['id'][-6:]}" for r in editions}
        if selected := st.session_state.pop("winter_requested_edition", None):
            if selected in labels:
                st.session_state.winter_edition = selected
        edition_options = {"": tr("自動（投資諮詢使用完整研判）", "Automatic (full analysis for investment questions)"), **labels}
        route_names = {"auto": tr("助手按問題派工", "Assistant chooses the department"),
                       "news": tr("新聞收集部", "News collection"), "a1": tr("投資分析部", "Investment analysis"),
                       "a3": tr("策略開發部", "Strategy development"), "risk": tr("風控部", "Risk control"),
                       "execution": tr("模擬交易執行部", "Paper trading execution"),
                       "a1_a3": tr("投資分析後交策略開發部回測", "Investment analysis followed by a local backtest")}
        route = st.selectbox(tr("交給", "Assign to"), list(route_names), key="winter_agent_route", format_func=route_names.get)
        st.caption(tr(f"研究模型 · OpenAI API · {research_model}", f"Research model · OpenAI API · {research_model}"))
        report_id = st.selectbox(tr("封存研報", "Archived report"), list(edition_options), key="winter_edition",
                                 disabled=route in ("news", "risk", "execution"), format_func=edition_options.get)
        if route in ("news", "risk", "execution"):
            report_id = ""
        paid = False
        if report_id and route in RESEARCH_ROUTES:
            paid = st.checkbox(tr("請投資分析經理使用已設定的 OpenAI 連線重寫所選研報", "Ask the research manager to redraft the selected report using the configured OpenAI connection"), value=False,
                               key=f"winter_redraft_report_{current}_{report_id}_{route}_{consent_epoch}")
        if autonomous:
            from .research_budget import task_limit
            cap = task_limit()
            paid = bool(paid and cap > 0 and openai_key)
        else:
            cap = DEFAULT_NATIVE_CAP_USD
        if paid and not autonomous:
            cap = st.number_input(tr("本輪模型費用上限（美元）", "Model spending limit for this request (USD)"), min_value=0.05, max_value=3.0, value=0.80, step=0.05,
                                  key="winter_weekly_cap")
            st.caption(tr("按送出後會使用該版本的封存證據撰稿。", "Submitting will create a draft using this version's archived evidence."))
        elif not autonomous and not report_id and route in RESEARCH_ROUTES:
            cap = st.number_input(tr("本輪模型費用上限（美元）", "Model spending limit for this request (USD)"), min_value=0.10, max_value=15.0,
                                  value=DEFAULT_NATIVE_CAP_USD, step=0.10, key="winter_native_cap")
    # Consent belongs to one submission. Rotate the widget key after sending,
    # including when an explicit resend is needed after a transport error.
    paid_turn = False
    if (not report_id and openai_key and cap > 0
            and route in ("auto", "a1", "a3", "a1_a3")):
        paid_turn = st.checkbox(
            tr(f"允許本題使用 {research_model}（派工、研究及策略合計上限 US${cap:g}）。"
               "實驗室僅傳研究想法、選定頁面的必要片段、公式及去識別的開發與驗證指標。完整 PDF、CSV 和最終盲測資料留在本機。",
               f"Authorize {research_model} for this question only (routing, research and drafting up to US${cap:g}). "
               "The lab sends only the idea, necessary excerpts from selected pages, formulas and de-identified training and validation metrics. "
               "Full PDFs, CSV files and final holdout data stay local."),
            value=False, key=f"winter_paid_turn_v2_{current or 'new'}_{route}_{consent_epoch}_{research_model}_{cap:g}")
        if attachment_store is not None:
            st.caption(tr("勾選後，圖文研究會把問題、附件各頁圖文及 OCR 辨識文字分批送到 OpenAI，可能包含隱藏投影片、講者備註與裁切前圖片。"
                          "可指定頁碼，追問會沿用相關附件。原始 PPTX 和 PDF 檔留在本機。",
                          "When enabled, visual research sends your question, page content and OCR text to OpenAI in batches. "
                          "This may include hidden slides, speaker notes and uncropped images. Specify a page range to narrow the scope. "
                          "Follow-ups can reuse relevant attachments. Original PPTX and PDF files remain local."))
    if not autonomous and not report_id and route in RESEARCH_ROUTES:
        if route == "auto":
            st.caption(tr(f"助手按問題和對話紀錄派工。若交由投資分析部研判，研究模型為 {research_model}。模型派工與投資分析共用本輪 US${cap:g} 上限。", f"The assistant assigns work based on your question and this conversation. If it requests investment analysis, the research model is {research_model}. Routing and research share a US${cap:g} limit."))
        else:
            st.caption(tr(f"投資分析部將使用 {research_model} 進行完整研判，本輪模型費用上限 US${cap:g}。", f"Investment analysis will use {research_model} for the full review, with a US${cap:g} spending limit."))
        if not openai_key:
            st.caption(tr("完整研判需要 OpenAI 連線，可在本分頁的「設定 → AI 與研究」設定。", "Full analysis requires an OpenAI connection. Set it up under Settings → AI and research in this tab."))
    if current:
        _messages(current, cap, jobs)
    followup = st.session_state.get("winter_followup_result")
    if followup and followup[0] == current and followup[1] in jobs:
        st.caption(tr("接續已選成果", "Following up on this result") + " · " + jobs[followup[1]]["question"] + " · " + followup[1])
    archived = st.session_state.get("winter_followup_archive")
    if archived:
        st.caption(tr("接續封存成果", "Following up on the archived result") + " · " + archived[1])
    active = [j for j in jobs.values() if j["status"] in ("queued", "running")]
    if (current and jobs and not (active or archived or followup or report_id) and route in ("auto", "a3")
            and attachment_store is not None and not st.session_state.get("winter_pending")):
        from .visual_strategy_ui import actions
        actions(_api, _send, current, jobs, attachment_store)
    if st.session_state.get("source_review_staged"):
        from .vibe_source_review_ui import show_staged
        show_staged(route, report_id, cap, output_language(), openai_key, active, research_model=research_model)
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
                    st.caption(_event_line(last))
        progress()
    welcome = not (current or archived or active or st.session_state.get("winter_pending")
                   or st.session_state.get("source_review_staged")) and toolbar is not None
    file_options = {}
    files, selected_visual = [], []
    if attachment_store is not None:
        from early_winter import task_documents
        files = task_documents.list_files(attachment_store, current)
        if files:
            with st.expander(tr("本題附件原文", "Original files for this conversation")):
                pictures = {d:n for d,n in files if n.lower().endswith(
                    tuple("." + fmt for fmt in (*task_documents.VISUAL_TYPES, "pdf")))}
                if pictures:
                    selected_visual = st.multiselect(
                        tr("指定本題要看的圖片或頁面（選填）", "Choose files to read visually (optional)"),
                        list(pictures), format_func=lambda k: pictures[k], max_selections=8,
                        key=f"visual_pick_{current}_{consent_epoch}",
                        help=tr("送出時可指定頁碼。新上傳的文件優先。", "Specify pages in your question. New uploads take priority."))
                for digest, name in files:
                    st.download_button(name, partial(task_documents.read_original, attachment_store, current, digest),
                                       file_name=name, key=f"task-original-{current}-{digest}", on_click="ignore")
        file_options = dict(accept_file="multiple", file_type=list(task_documents.FORMATS), max_upload_size=20)
    entry = st
    if welcome:
        from early_winter.workbench.presentation import welcome_banner
        with st.container(key="winter-compose", gap=None):
            welcome_banner()
            entry = st.container(key="winter-first-input", gap=None)
    submission = entry.chat_input(tr("輸入問題，或附上圖片、PPTX、PDF", "Ask a question or attach an image, PPTX or PDF") if welcome else
                                  tr("問助手，或追問剛才的研究與回測", "Ask the assistant or follow up on research and backtests"),
                                  disabled=bool(active), key="winter_a5_prompt", **file_options)
    if attachment_store is not None:
        if paid_turn:
            st.caption(tr("雲端圖文研究已開啟 · 預設分析整份，最多 100 頁，先核對預算。也可問「比較第 9 至 20 頁的圖」。",
                          "Cloud review enabled · Entire document by default, up to 100 pages, subject to budget. Try “Compare charts on pages 9–20.”"))
        else:
            st.caption(tr("本機 CPU 免費擷取原文與 OCR，預設讀取整份，單次最多 100 頁。可指定頁碼。圖表分析請勾選本題付費使用 OpenAI。",
                          "Free CPU text extraction and OCR cover the full document by default, up to 100 pages per request. You can specify pages. Enable paid OpenAI analysis for charts."))
    if autonomous and route == "auto" and attachment_store and not submission and not active:
        from .strategy_rsi.navigation import stage as stage_strategy_research
        st.button(tr("自主研究策略 · A / B / C","Autonomous strategy research · A / B / C"),
                  key="sr-chat-quick",type="tertiary",icon=":material/science:",on_click=stage_strategy_research)
        from .lab_ui import examples
        examples(tr)
        with st.expander(tr("用 PDF 或文字自動回測", "Backtest a PDF or a written strategy"), icon=":material/query_stats:"):
            st.write(tr("直接送出一份 PDF，助手會抽取交易規則或因子，並在本機回測和核對回撤。掃描頁請先檢查辨識文字。只想閱讀時請寫「摘要」。",
                        "Send a PDF to extract rules or a factor, simulate and check drawdowns. Verify OCR on scanned pages. Ask for a summary to read only."))
            st.caption(tr("可指定頁碼。你寫的設定優先於文件。只要策略時，請寫「只要草稿」。",
                          "You can specify pages. Your settings override the document. Write “draft only” to skip the backtest."))
            st.code(tr("按第 2 頁回測，初始資金 5 萬美元，倉位 40%，止蝕 5%，止盈 10%。",
                       "Backtest page 2, initial cash USD 50000, allocation 40%, stop loss 5%, take profit 10%."), language=None)
            st.code(tr("回測 AAPL，RSI(14) 低於 30 買入，高於 70 賣出，最多持有 20 天，基準 QQQ。",
                       "Backtest AAPL, buy when RSI(14) < 30, sell when RSI(14) > 70, benchmark QQQ."), language=None)
            st.code(tr("幫我設計 XLE 趨勢策略，初始資金 5 萬美元，止蝕 5%，止盈 12%。",
                       "Design a trend-following strategy for XLE, initial capital 50000, stop loss 5%, take profit 12%."), language=None)
            st.caption(tr("單一標的按日線計算，可設定日期、本金、倉位、成本及風控。查看回測報告中的實際交易日及出場原因。此功能不會啟動交易員。",
                          "Single-symbol tests use daily bars. Set dates, cash, sizing, fees and exits. Check sessions and fills in the report. This does not activate traders."))
    if welcome and not submission:
        _suggestions()
        if names:
            with st.container(key="winter-recent", gap="xxsmall"):
                st.markdown(tr("**最近對話**", "**Recent conversations**"))
                for cid, label in list(names.items())[:3]:
                    title = " ".join(label.split())[:86] or tr("未命名對話", "Untitled conversation")
                    title = "".join("\\" + ch if ch in "\\[]*_~`$<>" else ch for ch in title)
                    st.button(title, key="winter-recent-" + cid, type="tertiary", width="stretch",
                              icon=":material/history:", on_click=_resume_chat, args=(cid,))
    prompt = submission if isinstance(submission, str) else getattr(submission, "text", "")
    pdf_digest = None
    lab_files = []
    uploads = getattr(submission, "files", [])
    if autonomous and route in ("auto","a3") and prompt and not uploads and not report_id:
        from .strategy_rsi import navigation as strategy_navigation
        if handoff := strategy_navigation.route(prompt,jobs):
            st.session_state["winter_consent_epoch"] = consent_epoch + 1
            strategy_navigation.stage(**handoff)
            st.rerun()
            return
    if prompt or uploads:
        from .lab_ui import research_options
        # Keep an unchecked widget stable while showing validation errors so
        # the user's first click after a missing-consent warning takes effect.
        if paid_turn or paid or selected_visual:
            st.session_state["winter_consent_epoch"] = consent_epoch + 1
        if attachment_store is not None:
            from . import visual_chat
            try:
                visual = visual_chat.choose_files(prompt, uploads, files, jobs, selected_visual)
            except ValueError as exc:
                st.error(str(exc))
                return
            if visual and (uploads or selected_visual or (route == "auto" and not report_id and not archived and not followup)):
                from .visual_ui import send_visual
                send_visual(_api, _send, current, attachment_store, prompt, uploads, visual,
                            paid=paid_turn, model=configured_model, cap=cap, key=openai_key if paid_turn else None)
                return
            if (current and not (uploads or selected_visual or report_id or archived) and route in ("auto", "a3")):
                from . import visual_strategy, visual_strategy_ui
                selected = followup[1] if followup and followup[0] == current else None
                if visual_strategy.selection(jobs, prompt, selected):
                    opts = dict(output_language=output_language(), allow_paid=paid_turn,
                                autonomous_research=True, max_usd=cap)
                    if selected:
                        opts["continue_result_id"] = selected
                    if paid_turn and configured_model:
                        opts.update(research_model=configured_model, research_provider="openai")
                    revision = dict(question=prompt, route=route, options=opts, request_id=uuid4().hex)
                    visual_strategy_ui.send(_api, _send, attachment_store, current, revision, openai_key if paid_turn else None)
                    return
        try:
            research_overrides = research_options(
                prompt, tr, route=route, has_pdf=any(f.name.lower().endswith(".pdf") for f in uploads),
                has_csv=any(f.name.lower().endswith(".csv") for f in uploads), report_id=report_id,
                paid_turn=paid_turn and autonomous, local_research=False, model=configured_model,
                connected=bool(openai_key), cap=cap)
        except ValueError as exc:
            st.error(str(exc))
            return
    if uploads:
        try:
            documents = task_documents.prepare(uploads)
            if autonomous and route in ("auto", "a3") and not report_id:
                from .strategy_intake import pdf_request
                from .lab_request import requested
                pdfs = [digest for name, digest, *_ in documents if name.casefold().endswith(".pdf")]
                if requested(prompt):
                    lab_files = [digest for name,digest,*_ in documents if name.casefold().endswith(".csv")]
                    if len(pdfs)+len(lab_files) != len(documents):
                        raise ValueError(tr("研究實驗室只接受 PDF 和 CSV。","Attach PDF and CSV files only."))
                if pdfs and (not prompt.strip() or pdf_request(prompt, attached=True) or requested(prompt)):
                    if len(pdfs) != 1:
                        raise ValueError(tr("每次請上傳一份策略 PDF，以免混用規則。", "Attach a single strategy PDF per backtest."))
                    pdf_digest = pdfs[0]
                    prompt = prompt.strip() or tr("請根據這份 PDF 生成策略並回測", "Generate a strategy from this PDF and backtest")
                elif pdfs and re.search(r"摘要|總結|总结|概括|summari[sz]e", prompt, re.I) and not re.search(
                        r"附件|文件|PDF|attachment|document", prompt, re.I):
                    prompt = tr("這份 PDF　", "Attached PDF · ") + prompt.strip()
            prompt = prompt.strip() or tr("請摘要這次上傳的附件。", "Summarize the attached files.")
            if not current:
                current = _api("/api/v1/conversations", {"title": prompt[:65]})["id"]
                st.query_params["conversation"] = current
            task_documents.save(attachment_store, current, documents)
        except (ValueError, OSError) as exc:
            st.error(str(exc))
            return
    if prompt:
        options = {"output_language": output_language(), "allow_paid": paid_turn}
        if autonomous and route == "auto":
            options["autonomous_research"] = True
        if pdf_digest:
            options.update(strategy_pdf=pdf_digest, allow_paid=False)
        if lab_files:
            options.update(lab_files=lab_files,allow_paid=False)
        if not pdf_digest and not lab_files and followup and followup[0] == current and followup[1] in jobs:
            options["continue_result_id"] = followup[1]
        elif not pdf_digest and not lab_files and archived:
            options["continue_archive_id"] = archived[0]
        if report_id:
            options["report_id"] = report_id
        if paid:
            options.update(research_mode="weekly_research", allow_paid=True, max_usd=cap)
        elif not report_id and route in RESEARCH_ROUTES:
            options["research_model"] = research_model
            if cap != DEFAULT_NATIVE_CAP_USD:
                options["max_usd"] = cap
        if any((j.get("options") or {}).get("research_provider") for j in jobs.values()):
            options["research_provider"] = "openai"
        options.update(research_overrides)
        draft = {"question":prompt, "route":("a1" if paid and route=="auto" else route),
                 "request_id":uuid4().hex, "options":options}
        st.session_state["winter_pending"] = draft
        _send(current, draft, openai_key)
    elif draft := st.session_state.get("winter_pending"):
        previous = draft.get("options", {})
        if (previous.get("lab_cloud") or previous.get("visual_cloud")) and (not paid_turn or previous.get("research_model") != configured_model
                                          or previous.get("max_usd", 0) > cap):
            st.caption(tr("重送雲端研究前，請確認原模型及預算並重新勾選本題授權。",
                          "Check the original model and budget, then authorize this cloud study again to resend."))
            return
        resend = (tr("允許付費並重送上一則問題", "Allow paid calls and resend the previous question")
                  if draft.get("options", {}).get("allow_paid") is True
                  else tr("重送上一則問題", "Resend the previous question"))
        if st.button(resend, icon=":material/refresh:"):
            st.session_state["winter_consent_epoch"] = consent_epoch + 1
            _send(draft.get("conversation_id") or current, draft, openai_key)


def _resume_chat(cid):
    st.session_state.winter_selected_chat = cid
    _select_conversation()
