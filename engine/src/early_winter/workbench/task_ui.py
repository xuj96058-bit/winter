"""Explicit research tasks in the existing conversation workspace.

Rendering and refreshing only read task state. Credentials are handed to the
worker on an explicit start/resume and never enter the displayed task record.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import sqlite3

import streamlit as st

from .i18n import output_language, tr

from .providers import PROVIDERS, provider_environment_key
from .rag_controls import retrieval_choice


_ZONE = timezone(timedelta(hours=8))
_STATUS = {
    "queued": ("等待執行", "Queued"), "running": ("研究中", "Research in progress"), "complete": ("已完成", "Completed"),
    "completed": ("已完成", "Completed"), "partial": ("已保存部分研究", "Partial research saved"), "paused": ("已停止", "Stopped"),
    "cancelled": ("已停止", "Stopped"), "interrupted": ("執行已中斷", "Interrupted"), "failed": ("未完成", "Incomplete"),
    "stale": ("來源已變更", "Sources changed"), "budget_exhausted": ("已達研究上限", "Research limit reached"), "incomplete": ("研究尚未完成", "Research incomplete"),
}
_TOOLS = {
    "search_knowledge": ("搜尋知識庫", "Search the knowledge base"), "search_saved_news": ("查找已保存新聞", "Find saved news"),
    "search_external_evidence": ("搜尋補充證據", "Search for additional evidence"), "read_source": ("閱讀來源", "Read the source"),
    "search_financial_news": ("查詢金融新聞", "Look up financial news"),
    "run_method_checks": ("執行方法檢查", "Check research methods"), "save_research_result": ("保存研究草稿", "Save the research draft"),
    "model": ("決定下一步", "Choose the next step"), "plan_next_action": ("決定下一步", "Choose the next step"),
    "planning": ("規劃研究", "Plan the research"), "final": ("整理研究結果", "Summarize results"),
}
_SAFE_ERRORS = {
    "source_changed": ("引用的來源或理解已變更，這次研究已停止。請用目前資料建立新任務。", "Research stopped because a cited source or its interpretation changed. Start a new task with the current material."),
    "stale": ("引用的來源已變更或移除，舊內容已撤下。請建立新任務。", "A cited source changed or was removed, so its old content was withdrawn. Start a new task."),
    "budget_exhausted": ("本次研究已達設定上限；已完成的步驟保留。", "The research limit was reached. Completed steps were saved."),
    "timeout": ("本次研究已達時間上限；已完成的步驟保留。", "The time limit was reached. Completed steps were saved."),
    "interrupted": ("執行程序已中斷；可查看完成部分，或在可續跑時手動繼續。", "The task was interrupted. Review completed steps or resume if available."),
    "model_error": ("模型請求未完成。請在「設定 → AI 與研究」檢查連線及模型，再查看是否可以續跑。", "The model request did not complete. Check the connection and model under Settings → AI and research, then check whether the task can resume."),
    "tool_error": ("工具未完成本次操作，已保留現有結果與資料缺口。", "The tool could not finish. Existing results and evidence gaps were saved."),
    "cancelled": ("已停止後續步驟。進行中的請求可能仍會完成並計費，系統不會啟動下一步。", "Further steps have stopped. Requests already in progress may still complete and incur charges."),
    "paused": ("已停止後續步驟。進行中的請求可能仍會完成並計費，系統不會啟動下一步。", "Further steps have stopped. Requests already in progress may still complete and incur charges."),
    "uncertain_request": ("上一個遠端請求的結果未確認，無法直接續跑。請查看已完成的紀錄，避免重複發送同一請求。", "The outcome of the last remote request is unknown. Review completed steps before sending it again."),
    "draft_required": ("模型尚未交付通過引用檢查的草稿；可查看已完成的執行步驟。", "The model has not delivered a draft that passes citation checks. You can review the completed steps."),
    "no_progress": ("重複動作沒有新增資料，研究已停止並保留完成部分。", "Repeated actions produced no new material. Research stopped and completed work was saved."),
    "search_budget": ("已達本次補證搜尋上限，研究會使用現有資料並保留缺口。", "The additional search limit was reached. Research will use available material and record the remaining gaps."),
}


def _label(labels, code, fallback):
    pair = labels.get(code)
    return tr(*pair) if pair else fallback


def _runner():
    from . import task_runner
    return task_runner


def _safe_error(code):
    # Do not render arbitrary exception text, remote response bodies or keys.
    st.warning(_label(_SAFE_ERRORS, code, tr("這次操作未完成，請查看任務狀態並確認連線或資料範圍。", "The operation did not complete. Check the task status, connection and selected sources.")))


def _search_key(provider_id, api_key):
    from .news_controls import effective_news_search_key
    return effective_news_search_key(provider_id, api_key, environment_key=provider_environment_key)


def _show_result(task):
    result = task.get("result")
    if not isinstance(result, dict) or task.get("status") == "stale":
        return
    st.subheader(str(result.get("title") or tr("研究草稿", "Research draft")), anchor=False)
    st.caption(tr("研究草稿保留引用與資料缺口；請連同來源核對結論。", "The draft includes citations and evidence gaps. Check the conclusions against the sources."))
    if isinstance(result.get("text"), str):
        st.markdown(result["text"])
    gaps = result.get("gaps") or []
    if gaps:
        with st.expander(tr("尚待解決的問題", "Open questions"), expanded=True):
            for gap in gaps:
                st.text(str(gap))
    citations = result.get("sources") or result.get("citations") or []
    if citations:
        with st.expander(tr("本次引用", "Sources cited")):
            for citation in citations:
                if isinstance(citation, dict):
                    st.text(str(citation.get("id") or citation.get("evidence_id") or tr("來源", "Source")))
                    if citation.get("title"):
                        st.text(str(citation["title"]))
                    if citation.get("text"):
                        st.text(str(citation["text"]))
                    kind = citation.get("kind") or citation.get("content_scope")
                    if kind:
                        st.caption({"original": tr("原文", "Original text"), "search_summary": tr("搜尋摘要，未獨立核實", "Search summary, not independently verified"), "news_summary": tr("新聞摘要／片段", "News summary or excerpt"),
                            "understanding": tr("已保存理解", "Saved interpretation"), "saved_understanding": tr("已保存理解", "Saved interpretation"),
                            "news": tr("已保存新聞", "Saved news"), "knowledge": tr("知識庫資料", "Knowledge base material")}.get(kind, str(kind)))
                    if citation.get("url"):
                        st.text(str(citation["url"]))
                    if citation.get("publication_status") == "unknown":
                        st.caption(tr("原文發布時間未確認；摘要取得：", "Original publication time unconfirmed. Summary retrieved: ") + str(citation.get("retrieved_at") or tr("日期未知", "Unknown date")))
                    elif citation.get("original_published_at") or citation.get("published_at"):
                        st.caption(tr("發布時間：", "Published: ") + str(citation.get("original_published_at") or citation["published_at"]))
                else:
                    st.text(str(citation))
    exported = json.dumps({"task_id": task["id"], "status": task.get("status"),
                           "result": result}, ensure_ascii=False, indent=2)
    st.download_button(tr("下載研究草稿", "Download research draft"), data=exported,
        file_name="earlywinter-research.json", mime="application/json",
        key="research_task_download_" + task["id"], icon=":material/download:")


def _task_detail(knowledge, identifier, *, provider_id, model, api_key, ready):
    runner = _runner()
    task = runner.get_task(knowledge, identifier)
    if not task:
        st.info(tr("這項研究任務目前無法讀取。", "This research task is unavailable."))
        return
    status = task.get("status", "failed")
    with st.container(border=True):
        st.subheader(_label(_STATUS, status, tr("研究紀錄", "Research record")), anchor=False)
        if status != "stale" and task.get("objective"):
            st.text(task["objective"])
        with st.container(horizontal=True, horizontal_alignment="distribute"):
            st.metric(tr("已用研究請求", "Research requests used"), f"{task.get('steps_used', 0)} / {task.get('max_steps', 12)}")
            st.metric(tr("補證搜尋", "Additional searches"), f"{task.get('search_calls', 0)} / {task.get('max_search_calls', 2)}")
        label = PROVIDERS.get(task.get("provider"))
        st.caption(tr(f"研究模型：{label.label if label else task.get('provider', '')} · {task.get('model', '')}", f"Research model: {label.label if label else task.get('provider', '')} · {task.get('model', '')}"))
        if task.get("created_at"):
            st.caption(tr("建立時間：", "Created: ") + str(task["created_at"]))
        if task.get("error_code"):
            _safe_error(task["error_code"])
        with st.container(horizontal=True):
            st.button(tr("更新進度", "Refresh progress"), key="research_task_refresh", icon=":material/refresh:")
            if status in {"running", "queued"}:
                if st.button(tr("停止研究", "Stop research"), key="research_task_cancel", icon=":material/stop:"):
                    runner.cancel_task(knowledge, identifier)
                    st.rerun()
            resumable = task.get("resumable", status in {"paused", "cancelled", "interrupted"})
            if resumable:
                matching_model = (provider_id == task.get("provider") and model == task.get("model"))
                needs_search = bool(task.get("search_enabled"))
                lookup_key = _search_key(provider_id, api_key)
                enabled = ready and matching_model and (not needs_search or bool(lookup_key))
                if st.button(tr("繼續研究", "Resume research"), key="research_task_resume", disabled=not enabled,
                             icon=":material/play_arrow:"):
                    runner.resume_task(knowledge, identifier, api_key=api_key,
                                       search_api_key=lookup_key)
                    st.rerun()
                if not matching_model:
                    st.caption(tr("繼續前，請在「設定 → AI 與研究」選回這項任務使用的服務商與模型。", "Before resuming, select the task's original provider and model under Settings → AI and research."))
                elif needs_search and not lookup_key:
                    st.caption(tr("繼續前，請在下方補證設定填入 xAI Key。", "Before resuming, enter an xAI key in the evidence search settings."))
        events = [] if status == "stale" else task.get("events") or []
        if events:
            with st.expander(tr("實際執行步驟", "Execution history"), expanded=status in {"running", "failed", "partial"}):
                for event in events:
                    name = event.get("name") or event.get("kind", "model")
                    status_text = _label(_STATUS, event.get("status"), {
                        "done": tr("已完成", "Completed"), "success": tr("已完成", "Completed"), "reserved": tr("執行中", "Running"),
                        "succeeded": tr("已完成", "Completed"), "error": tr("未完成", "Incomplete"), "pending": tr("等待結果", "Awaiting results"),
                        "cached": tr("使用本次保存結果", "Used the result saved in this task"), "unavailable": tr("本次不可用", "Unavailable"), "unknown": tr("結果未確認", "Outcome unconfirmed"),
                    }.get(event.get("status"), str(event.get("status", ""))))
                    st.text(f"{event.get('step', '')} · {_label(_TOOLS, name, tr('研究步驟', 'Research step'))} · {status_text}")
                    if event.get("summary"):
                        st.caption(str(event["summary"]))
        else:
            st.caption(tr("尚未有已記錄的工具執行步驟。", "No tool executions have been recorded yet."))
        _show_result(task)


def render_research_tasks(knowledge, *, provider_id, model, api_key, ready,
                          news_db_path=None, chat_store=None):
    """Render task input/history; only button handlers can schedule work."""
    if "agent_conversation_mode" in st.session_state:
        from winter_agents.visual_research_upgrade import reading_shortcut
        reading_shortcut()
    runner = _runner()
    st.caption(tr("提出研究目標，讓 Earlywinter 選擇工具查資料、補證、檢查方法，並保存研究草稿。", "Set a research objective. Earlywinter will choose tools, gather evidence, check methods and save a draft."))
    tasks = runner.list_tasks(knowledge)
    by_id = {task["id"]: task for task in tasks}
    scope = st.session_state.get("chat_research_scope") if chat_store is not None else None
    scope = scope or {}
    identity = (scope.get("chat_id"), scope.get("weekly_report_id"), scope.get("as_of"), tuple(scope.get("source_ids", ())),
                scope.get("experiment"), scope.get("retrieval_mode"), scope.get("include_relations"))
    if scope and identity != st.session_state.get("research_task_form_origin"):
        st.session_state["research_task_form_origin"] = identity
        previous = by_id.get(st.session_state.get("research_task_selection"), {})
        if previous.get("chat_id") != scope.get("chat_id"):
            st.session_state["research_task_selection"] = "new"
        st.session_state["research_task_sources"] = list(scope.get("source_ids", ()))
        st.session_state["research_task_link_chat"] = True
        st.session_state["research_task_retrieval"] = scope.get("retrieval_mode") or "auto"
        # Managed book questions and answers remain in their revocable conversation.
        from .conversation import context_metadata
        history = chat_store.get_messages(scope["chat_id"]) if scope["chat_id"] != "new" else []
        if scope.get("weekly_report_id"):
            from .weekly_bridge import archived_chat_history
            history = archived_chat_history([row for row in history if
                context_metadata(row).get("weekly_report_id") == scope["weekly_report_id"]])
        latest = next((row for row in reversed(history) if row["role"] == "user"), None)
        st.session_state["research_task_objective"] = (latest["content"][:4000] if latest and
            not any(key in context_metadata(latest) for key in ("book_chat", "book_learning_job")) else "")
    if pending := st.session_state.pop("research_task_next", None):
        st.session_state["research_task_selection"] = pending
    selected = st.session_state.get("research_task_selection", "new")
    if selected != "new" and selected not in by_id:
        try:
            older = runner.get_task(knowledge, selected)
            if older:
                by_id[selected] = older
        except (ValueError, KeyError):
            pass
    if selected not in {"new", *by_id}:
        st.session_state["research_task_selection"] = "new"
    labels = {identifier: (
        f"{_label(_STATUS, task.get('status'), tr('研究紀錄', 'Research record'))} · "
        + (str(task.get("objective") or tr("研究任務", "Research task"))[:65] if task.get("status") != "stale" else tr("來源已變更的研究", "Research with changed sources")))
        for identifier, task in by_id.items()}
    labels["new"] = tr("建立新研究", "New research task")
    identifier = st.selectbox(tr("研究任務", "Research task"), ["new", *by_id],
        format_func=labels.get,
        key="research_task_selection", persist_state="session")

    linked = bool(identifier == "new" and scope and st.checkbox(tr("沿用目前對話的研究範圍", "Use the current conversation's research scope"),
                  key="research_task_link_chat", persist_state="session",
                  help=tr("保留與原對話的連結、附件、已選知識來源及資料截止時間。", "Keep the link to the conversation, its attachments, selected knowledge sources and data cutoff.")))
    report_id = scope.get("weekly_report_id") if linked else None
    experiment_selection = scope.get("experiment") if linked else None
    inherited_cutoff = scope.get("as_of") if linked else None
    report = None
    if report_id:
        from ..weekly_archive import load_report
        from .chat_task_bridge import report_cutoff
        report = load_report(report_id)
        if not report:
            st.warning(tr("原週報版本已無法讀取。請回到對話重新選擇週報，或取消沿用對話範圍。", "The original weekly report is unavailable. Select a report in the conversation or turn off the option to use its scope."))
            return
        inherited_cutoff = report_cutoff(report)
        st.caption(tr(f"已附上 {report['week_end']} 週報 · {report['title']} · 版本 {report_id[-6:]}", f"Attached weekly report for {report['week_end']} · {report['title']} · Version {report_id[-6:]}"))
    if inherited_cutoff:
        st.caption(tr(f"沿用原對話的資料截止時間：{inherited_cutoff}。", f"Using the conversation's data cutoff: {inherited_cutoff}."))

    # Search credentials are also available for explicit resume. They never
    # enter task configuration, exports, cache keys or displayed task metadata.
    with st.expander(tr("補證搜尋設定", "Evidence search settings"), expanded=False):
        financial_news_enabled = st.checkbox(tr("需要時查詢金融新聞", "Look up financial news when needed"), value=True,
            key="research_task_financial_news_enabled",
            help=tr("模型可查已保存新聞、Yahoo Finance 與已配置搜尋；沒有搜尋 Key 時仍可用 Yahoo 與本機新聞。", "The model can search saved news, Yahoo Finance and configured search services. Yahoo Finance and local news are available without a search key."))
        enabled_search = st.checkbox(tr("允許按資料缺口搜尋補證", "Search for additional evidence to fill gaps"), value=False,
            key="research_task_search_enabled", disabled=bool(inherited_cutoff)) and not inherited_cutoff
        from .news_controls import render_news_search_credential
        render_news_search_credential(provider_id, api_key, widget_key="research_task_search_key",
            environment_key=provider_environment_key)
        if enabled_search or (identifier != "new" and by_id[identifier].get("search_enabled")):
            include_x = st.checkbox(tr("同時搜尋 X", "Include X in searches"), value=False, key="research_task_include_x")
            st.caption(tr("搜尋摘要會保留其資料類型；只有取得原文後，才按原文使用。", "Search summaries are labelled as summaries. Original text is used only when retrieved."))
        else:
            include_x = False
    lookup_key = _search_key(provider_id, api_key)
    if identifier != "new":
        linked_chat = by_id[identifier].get("chat_id")
        if linked_chat and chat_store is not None and any(chat["id"] == linked_chat for chat in chat_store.list_chats()):
            from .chat_task_bridge import return_to_chat
            st.button(tr("返回原對話", "Return to original conversation"), icon=":material/forum:", key="research_task_back_to_chat",
                      on_click=return_to_chat, args=(linked_chat,))
        try:
            _task_detail(knowledge, identifier, provider_id=provider_id, model=model,
                         api_key=api_key, ready=ready)
        except (ValueError, OSError, sqlite3.Error):
            _safe_error("read_failed")
        return

    sources = {source["id"]: source["title"]
               for source in knowledge.list_sources(include_deleted=False)}
    current_book = st.session_state.get("chat_book_id")
    defaults = [current_book] if current_book in sources else list(sources)[:8]
    st.session_state.setdefault("research_task_sources", defaults)
    current_sources = st.session_state["research_task_sources"]
    filtered_sources = [source for source in current_sources if source in sources][:8]
    if current_sources != filtered_sources:
        st.session_state["research_task_sources"] = filtered_sources
    chosen = st.multiselect(tr("本次可使用的知識來源", "Knowledge sources for this task"), list(sources),
        format_func=sources.get, max_selections=8, key="research_task_sources")
    st.caption(tr("只向模型提供本次選定來源的相關片段。可清空選擇，只研究已保存新聞與外部資料。", "Only relevant excerpts from the selected sources are sent to the model. Clear the selection to research saved news and external material only."))
    retrieval_mode = retrieval_choice("research_task_retrieval")
    as_of = inherited_cutoff
    with st.expander(tr("研究範圍與上限", "Research scope and limits"), expanded=False):
        historical = not inherited_cutoff and st.checkbox(tr("指定資料截止時間", "Set a data cutoff"), value=False, key="research_task_historical")
        if historical:
            now = datetime.now(_ZONE)
            day = st.date_input(tr("截止日期（香港時間）", "Cutoff date (Hong Kong time)"), value=now.date(), max_value=now.date(), key="research_task_date")
            moment = st.time_input(tr("截止時間（香港時間）", "Cutoff time (Hong Kong time)"), value=now.time().replace(tzinfo=None, microsecond=0),
                                   key="research_task_time")
            as_of = datetime.combine(day, moment, _ZONE).isoformat()
            st.caption(tr("只能使用符合截止時間的資料；搜尋結果沒有可核對日期時，會保留限制。", "Only material available by the cutoff can be used. Unverifiable search result dates are recorded as a limitation."))
        max_steps = st.number_input(tr("最多研究請求", "Maximum research requests"), min_value=3, max_value=24, value=12,
            step=1, key="research_task_max_steps", help=tr("模型規劃與補證搜尋共用此上限。", "Model planning and additional searches share this limit."))
        max_search_calls = st.number_input(tr("最多補證搜尋次數", "Maximum additional searches"), min_value=0, max_value=2,
            value=2, step=1, key="research_task_max_search", disabled=not (enabled_search or financial_news_enabled))
        minutes = st.number_input(tr("最長研究時間（分鐘）", "Maximum research time (minutes)"), min_value=1, max_value=30,
                                  value=10, step=1, key="research_task_minutes")
        st.caption(tr("步數與時間限制用於控制研究範圍；費用依模型與搜尋服務的實際用量計算。", "Step and time limits control the scope. Charges depend on actual model and search service usage."))
    if experiment_selection and not as_of:
        st.caption(tr(f"已附上策略實驗 · {experiment_selection['label']} · {len(experiment_selection['case_ids'])} 個方案", f"Attached strategy experiment · {experiment_selection['label']} · {len(experiment_selection['case_ids'])} cases"))
    if not ready:
        st.info(tr("請在「設定 → AI 與研究」選擇服務商、模型及 Key，再開始研究。既有研究紀錄仍可閱讀。", "Select a provider, model and key under Settings → AI and research to start. Existing research records remain available."))
    if enabled_search and not lookup_key:
        st.info(tr("已開啟外部補證，請填入 xAI Key，或關閉補證後使用本機資料。", "Enter an xAI key for external evidence searches, or turn them off to use local material."))
    with st.form("research_task_new_form"):
        objective = st.text_area(tr("研究目標", "Research objective"), height=150, max_chars=4000,
            key="research_task_objective",
            placeholder=tr("例如：分析某公司增加資本開支的消息，參考我的分析師方法，核對資金來源、現金流影響與反證，保存研究草稿。", "For example, analyse a company's increase in capital spending. Use my analyst methods to check its funding, cash flow impact and counterevidence, then save a draft."))
        submit = st.form_submit_button(tr("開始研究", "Start research"), type="primary", icon=":material/play_arrow:",
            disabled=not ready or (enabled_search and not lookup_key))
    if submit:
        if not objective.strip():
            st.warning(tr("請先輸入研究目標。", "Enter a research objective first."))
            return
        if as_of is not None and datetime.fromisoformat(as_of) > datetime.now(_ZONE):
            st.warning(tr("資料截止時間不能晚於現在。", "The data cutoff cannot be in the future."))
            return
        try:
            chat_id = scope.get("chat_id") if linked else None
            if chat_id == "new":
                chat_id = chat_store.create_chat(tr(f"{report['week_end']} 週報研究", f"Weekly report research for {report['week_end']}") if report else tr("深度研究", "Deep research"))
                scope = {**scope, "chat_id": chat_id}
                st.session_state.update(chat_research_scope=scope, chat_selection=chat_id)
                if report:
                    chat_store.add_message(chat_id, "assistant", tr("已附上本期封存週報。", "This archived weekly report is attached."), "local",
                                           context=json.dumps({"weekly_report_id": report_id}))
            task = runner.start_task(knowledge, objective.strip(), provider_id=provider_id,
                model=model, api_key=api_key, source_ids=chosen, news_db_path=news_db_path,
                search_enabled=enabled_search, financial_news_enabled=financial_news_enabled,
                search_api_key=lookup_key if (enabled_search or financial_news_enabled) else "",
                include_x=include_x if enabled_search else False, retrieval_mode=retrieval_mode,
                as_of=as_of, max_steps=int(max_steps),
                max_search_calls=int(max_search_calls) if (enabled_search or financial_news_enabled) else 0,
                timeout_seconds=int(minutes) * 60, chat_id=chat_id, weekly_report_id=report_id, output_language=output_language(),
                experiment_selection=experiment_selection if not as_of else None,
                include_relations=scope.get("include_relations", True) if linked else True)
            st.session_state["research_task_next"] = task["id"]
            st.rerun()
        except (ValueError, OSError, sqlite3.Error):
            _safe_error("start_failed")
