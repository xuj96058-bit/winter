"""Explicit whole-book learning controls with read-only progress polling."""
from __future__ import annotations

from early_winter.workbench.i18n import output_language, tr
from .knowledge_market_labels import display_label

import sqlite3

import streamlit as st

from .chat import ChatError


STATE_LABELS = {"running": "學習中", "paused": "已停止，可繼續", "failed": "更新未完成",
                "complete": "本次學習已完成", "interrupted": "程序中斷，可繼續", "cancelled": "任務已停止"}
SOURCE_KINDS = {"source_excerpt", "user_added"}
WRITE_ERRORS = (ValueError, OSError, sqlite3.Error, ChatError)


def _coverage(store, source_id, include_derived):
    detail = store.source_detail(source_id)
    active = [row for row in detail["memories"] if row.get("status") == "active"]
    original = [row for row in active if row.get("kind") in SOURCE_KINDS]
    scope = active if include_derived else original
    ready = lambda rows: sum(row.get("learning", {}).get("status") == "ready" for row in rows)
    return {"source": detail["source"], "original_total": len(original), "original_ready": ready(original),
            "total": len(scope), "ready": ready(scope), "pending": len(scope) - ready(scope),
            "derived_total": len(active) - len(original)}


def _job_details(job):
    st.write(tr("任務狀態：", "Task status: ") + display_label(STATE_LABELS.get(job.get("status"), str(job.get("status", "—")))))
    phase = {"memories": tr("逐條更新理解", "Updating individual memories"), "summary": tr("整合書籍摘要", "Compiling book summary")}.get(job.get("phase"), job.get("phase", ""))
    if phase:
        st.caption(tr("目前步驟：", "Current step: ") + str(phase))
    if job.get("current_memory_id") is not None and job.get("status") == "running":
        st.caption(tr(f"目前處理記憶 #{job['current_memory_id']}", f"Processing memory #{job['current_memory_id']}"))
    total = max(int(job.get("total_count") or 0), 0)
    current_ready = max(int(job.get("ready_count") or 0), 0)
    complete = max(int(job.get("completed_count") or 0), 0)
    progress = min(current_ready / total, 1.) if total else (1. if job.get("status") == "complete" else 0.)
    st.progress(progress, text=tr(f"本次範圍已有 {current_ready}／{total} 條最新理解", f'{current_ready} of {total} memories in scope have current interpretations') + (tr(" · 正在整合摘要", " · Compiling summary") if job.get("phase") == "summary" and job.get("status") == "running" else ""))
    st.caption(tr(f"本任務已更新 {complete} 條記憶；啟動時有 {job.get('initial_pending_count', 0)} 條待更新。", f"Updated {complete} memories. {job.get('initial_pending_count', 0)} were pending when this task started."))
    provider = {"openai": "OpenAI", "deepseek": "DeepSeek", "anthropic": "Anthropic"}.get(job.get("provider"), job.get("provider", "未記錄"))
    st.caption(tr(f"本次模型：{provider} · {job.get('model', '未記錄')}", f"Model: {provider} · {job.get('model', '未記錄')}"))
    st.caption(tr(f"模型請求：完成 {job.get('calls_completed', 0)} · 失敗 {job.get('calls_failed', 0)} · "
               f"已保留 {job.get('calls_reserved', 0)}／上限 {job.get('max_calls', '—')} · 剩餘 {job.get('remaining_calls', '—')}", f"Model requests: {job.get('calls_completed', 0)} completed · {job.get('calls_failed', 0)} failed · {job.get('calls_reserved', 0)} reserved of {job.get('max_calls', '—')} · {job.get('remaining_calls', '—')} remaining"))
    usage = job.get("usage") or {}
    st.caption(tr(f"用量：輸入 {usage.get('prompt_tokens', 0):,}、輸出 {usage.get('completion_tokens', 0):,}、"
               f"合計 {usage.get('total_tokens', 0):,} tokens。實際費用以服務商帳單為準。", f"Token usage: {usage.get('prompt_tokens', 0):,} input, {usage.get('completion_tokens', 0):,} output, {usage.get('total_tokens', 0):,} total. See the provider's bill for actual charges."))
    if job.get("error"):
        st.warning(str(job["error"]))
    if job.get("status") == "interrupted":
        st.info(tr("先前程序已停止。已完成的理解仍保留，按繼續後只處理目前待更新項目。", "The previous process stopped. Completed interpretations were retained. Resume to process only the outstanding items."))
    if job.get("status") == "cancelled" and job.get("source_status") != "deleted":
        st.info(tr("來源或任務狀態已變更；繼續時會重新核對最新記憶，先前已保存的理解仍可查看。", "The source or task changed. Resuming will check the latest memories. Saved interpretations remain available."))


def show_learning_panel(store, source_id, connection, *, key_prefix="book-learning", blocked_reason=None):
    """Render controls and return the initial job snapshot; never start on rerun.

    ``connection`` is the existing (provider, model, key, ready) workbench tuple.
    Only the clicked start/resume handlers pass the in-memory key to the worker.
    The fragment polls status while a job is active and refreshes the whole page
    when it finishes, so the surrounding book summary and memory cards catch up.
    ``blocked_reason`` disables new learning while retaining stop/status controls.
    """
    from . import book_learning

    initial = book_learning.get_learning(store, source_id)
    active_at_entry = bool(initial and initial.get("status") == "running")
    prefix = f"{key_prefix}-{source_id}"

    @st.fragment(run_every="2s" if active_at_entry else None, key=f"{prefix}-poll")
    def render():
        job = book_learning.get_learning(store, source_id)
        active = bool(job and job.get("status") == "running")
        # Rebuild the outer book page once when the background job leaves its
        # running state. The next full run constructs a non-polling fragment.
        if active_at_entry and not active:
            st.rerun()
        ready_connection = bool(len(connection) >= 4 and connection[3] and connection[2])
        can_learn = ready_connection and not blocked_reason
        with st.container(border=True):
            st.subheader(tr("整本書學習", "Study an entire book"), anchor=False)
            st.write(tr("依序更新本書尚未完成的理解，最後重新整理書籍摘要；已完成且仍有效的記憶會跳過。", "Update outstanding interpretations in sequence, then refresh the book summary. Memories with current interpretations are skipped."))
            scope_key = f"{prefix}-include-derived"
            unfinished = bool(job and job.get("status") in {"running", "paused", "failed", "interrupted", "cancelled"})
            if unfinished:
                include_derived = bool(job.get("include_derived"))
                st.caption(tr("本次範圍：", "Scope: ") + (tr("原始記憶與衍生研究記憶", "Original and derived research memories") if include_derived else tr("來源摘錄與使用者新增記憶", "Source excerpts and user additions")))
            else:
                include_derived = st.checkbox(tr("同時學習衍生研究記憶", "Include derived research memories"), value=False, key=scope_key,
                                             help=tr("預設只處理來源摘錄與使用者新增記憶。勾選後也會包含仍有效的研究假設和實驗回饋。", "By default, learning uses source excerpts and user additions. Enable this to include active research hypotheses and experiment feedback."))
            coverage = _coverage(store, source_id, include_derived)
            if coverage["source"].get("status") == "deleted":
                st.warning(tr("來源已刪除，無法開始或繼續學習。", "The source has been deleted. Learning cannot start or resume."))
                return
            with st.container(horizontal=True):
                st.metric(tr("原始記憶理解", "Original memories interpreted"), f"{coverage['original_ready']}／{coverage['original_total']}", border=True)
                st.metric(tr("本次範圍待更新", "Pending in this scope"), str(coverage["pending"]), border=True)
            st.caption(tr(f"原始記憶包括來源摘錄與使用者補充；另有 {coverage['derived_total']} 條有效衍生研究記憶。", f"Original memories include excerpts and user additions. There are also {coverage['derived_total']} active derived research memories."))
            if job:
                _job_details(job)
            else:
                st.caption(tr("尚未啟動整本學習任務。", "No whole-book learning task has been started."))
            st.caption(tr(f"新任務最多 {coverage['pending']} 次記憶理解請求，另預留最多 16 次摘要整合請求；"
                       "只有按開始或繼續才會呼叫模型。重新整理進度不會送出模型請求。", f"New tasks allow up to {coverage['pending']} interpretation requests and up to 16 summary requests. Only starting or resuming calls the model. Checking progress is free."))
            if blocked_reason:
                st.info(blocked_reason)
            elif not ready_connection:
                st.info(tr("先在「設定 → AI 與研究」配置連線，即可開始或繼續；查看進度與停止任務不需要 Key。", "Configure a connection under Settings → AI and research to start or resume. Viewing progress and stopping a task do not require a key."))
            if active:
                st.caption(tr("背景學習進行中，進度每 2 秒更新；可繼續瀏覽其他工作區。", "Learning in the background. Progress updates every two seconds while you browse other workspaces."))
            notice = st.session_state.pop(f"{prefix}-notice", None)
            if notice:
                st.success(notice)
            with st.container(horizontal=True):
                start = st.button(tr("開始整本學習", "Start studying the book"), key=f"{prefix}-start", type="primary", icon=":material/auto_stories:",
                                  disabled=unfinished or not can_learn or coverage["total"] == 0)
                resume = st.button(tr("繼續整本學習", "Resume studying the book"), key=f"{prefix}-resume", icon=":material/play_arrow:",
                                   disabled=not can_learn or not bool(job and job.get("can_resume")))
                stop = st.button(tr("停止整本學習", "Stop studying the book"), key=f"{prefix}-stop", icon=":material/stop:",
                                 disabled=not bool(job and job.get("can_stop")))
                refresh = st.button(tr("重新整理學習進度", "Refresh learning progress"), key=f"{prefix}-refresh", icon=":material/refresh:")
            try:
                if start and can_learn:
                    book_learning.start_learning(store, source_id, connection[0], connection[1], connection[2],
                                                 include_derived=include_derived, output_language=output_language())
                    st.session_state[f"{prefix}-notice"] = tr("整本學習已開始；已完成的理解會持續保存在本機。", "Book learning started. Completed interpretations are saved locally.")
                    st.rerun()
                if resume and can_learn:
                    book_learning.resume_learning(store, job["job_id"], connection[0], connection[1], connection[2], output_language=output_language())
                    st.session_state[f"{prefix}-notice"] = tr("已繼續學習目前待更新的內容。", "Resumed learning the pending items.")
                    st.rerun()
                if stop:
                    book_learning.stop_learning(store, job["job_id"])
                    st.session_state[f"{prefix}-notice"] = tr("已要求停止；已完成的理解會保留。", "Stop requested. Completed interpretations are retained.")
                    st.rerun()
                if refresh:
                    st.rerun()
            except WRITE_ERRORS as error:
                st.error(str(error))
            if (job and not active and job.get("remaining_calls") == 0
                    and job.get("status") in {"paused", "failed", "interrupted", "cancelled"}
                    and job.get("source_status") != "deleted"):
                with st.expander(tr("調整請求上限後繼續", "Adjust request limit and resume")):
                    st.caption(tr("目前請求額度已用完。增加總上限可能產生額外模型費用；儲存設定不會自動執行，請按下方按鈕繼續。", "The request allowance is exhausted. Raising it may incur additional charges. To continue, apply the new limit below."))
                    reserved = int(job.get("calls_reserved", 0))
                    cap = st.number_input(tr("新的總請求上限", "New total request limit"), min_value=reserved + 1,
                                          value=reserved + coverage["pending"] + 16, step=1, key=f"{prefix}-new-cap")
                    if st.button(tr("套用新上限並繼續", "Apply new limit and resume"), key=f"{prefix}-extend", disabled=not can_learn) and can_learn:
                        try:
                            book_learning.resume_learning(store, job["job_id"], connection[0], connection[1], connection[2], max_calls=int(cap), output_language=output_language())
                            st.rerun()
                        except WRITE_ERRORS as error:
                            st.error(str(error))

    render()
    return initial
