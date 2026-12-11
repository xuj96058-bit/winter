"""Paste-and-analyze event briefs, with explicit paid actions and saved history."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import streamlit as st

from .analysis_errors import analysis_error_message
from .collector import save_event
from .event_analysis import MAX_SOURCE_CHARS, WORKFLOW_VERSION, analyze_event, brief_to_analysis
from .event_store import EventStore
from .llm_providers import provider_environment_key
from .persona import limitation, timestamp


_STAGES = {"planning": "整理論點與資料缺口", "searching": "補查資料", "writing": "撰寫短篇研判",
           "reviewing": "核對證據與反方解釋", "saving": "保存研判", "ready": "分析完成",
           "buffett_review": "正在用巴菲特風格核對公司基本面"}


def _safe_url(value):
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme in {"https", "http"} and parsed.hostname
                and parsed.username is None and parsed.password is None):
            return value
    except ValueError:
        pass
    return None


def _hk_time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return "時間未提供時區"
        return stamp.astimezone(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M 香港時間")
    except (ValueError, TypeError):
        return "時間未知"


def _statement(value, source_ids):
    if not isinstance(value, dict) or not value.get("text"):
        return
    identifiers = [identifier for identifier in value.get("source_ids", []) if identifier in source_ids]
    suffix = " " + " ".join(f"[{identifier}]" for identifier in identifiers) if identifiers else ""
    st.text(str(value["text"]) + suffix)


def _source_label(source, url):
    """Use retained provenance, never a publisher invented by the model."""
    if source.get("content_scope") == "provided_text" or source.get("source_type") == "manual":
        return "所附原文 · " + urlsplit(url).hostname
    publisher = str(source.get("publisher") or source.get("source_name") or "").strip()
    if publisher in {"", "未提供出版者", "使用者提供", "手動貼上的新聞"}:
        publisher = urlsplit(url).hostname
    # Link-button labels support Markdown; source metadata must stay inert.
    label = re.sub(r"([\\`*_{}\[\]<>!])", r"\\\1", " ".join(publisher.split())[:48])
    if source.get("content_scope") == "search_summary":
        label += " · 搜尋摘要"
    return label


def _brief_sources(summary, sources):
    by_id = {source.get("id"): source for source in sources}
    identifiers = list(dict.fromkeys(summary.get("source_ids") or []))
    cited = [by_id[identifier] for identifier in identifiers if identifier in by_id]
    if not cited:
        st.caption("來源：這段快訊未附可追溯的來源引用。")
        return
    labels = []
    links = []
    seen_urls = set()
    for source in cited:
        url = _safe_url(source.get("url"))
        if url:
            if url not in seen_urls:
                links.append((_source_label(source, url), url))
                seen_urls.add(url)
        elif source.get("content_scope") == "provided_text" or source.get("source_type") == "manual":
            labels.append("貼上文字（未附原文連結）")
        else:
            labels.append("保存的來源文字（未附原文連結）")
    if labels:
        st.caption("來源：" + "、".join(dict.fromkeys(labels)))
    if links:
        with st.container(horizontal=True, gap="small", vertical_alignment="center"):
            st.caption("來源")
            for label, url in links:
                st.link_button(label, url)
    if any(source.get("content_scope") == "search_summary" for source in cited):
        st.caption("搜尋摘要尚未獨立核對原文。")
    elif any(source.get("content_scope") == "provided_text" or source.get("source_type") == "manual"
             for source in cited):
        st.caption("根據貼上文字分析；所附連結不表示已讀取或核實原文。" if links
                   else "根據貼上文字分析，尚未獨立核對原文。")


def _impact_scores(scores, source_ids):
    """Scores are saved model judgements, never inferred from old confidence."""
    if not scores:
        return
    st.markdown("**可能受影響的公司／產業**")
    for score in scores:
        target, bullish, bearish, reason = st.columns([2, 1.3, 1.3, 4.4], gap="small")
        target.text(str(score.get("target") or "未指定標的"))
        for column, label, field in ((bullish, "利好", "bullish_score"),
                                      (bearish, "利空", "bearish_score")):
            value = score.get(field)
            display = f"{value}/10" if type(value) is int and 0 <= value <= 10 else "待核對"
            column.text(f"{label} {display}")
        with reason:
            _statement(score.get("reason"), source_ids)
    st.caption("分數是這則消息的相對影響強度，不是股價漲跌機率；利好與利空分開評分。")


def render_event_revision(revision, *, historical=False):
    if revision.get("metadata", {}).get("knowledge_status") == "unavailable":
        st.warning("這次研判依據的方法來源已更新或移除，內容已失效。請使用目前來源重新分析。")
        return
    """Show the brief and scored impacts, with source provenance on demand."""
    brief = revision.get("brief") or {}
    metadata = revision.get("metadata") or {}
    sources = [source for source in revision.get("sources") or [] if isinstance(source, dict)]
    source_ids = {source.get("id") for source in sources if isinstance(source.get("id"), str)}
    summary = brief.get("summary") or {}
    scores = [score for score in brief.get("impact_scores") or [] if isinstance(score, dict)]
    with st.container(border=True, width=850):
        st.caption(_hk_time(revision.get("created_at")))
        version = metadata.get("workflow_version")
        legacy = not isinstance(version, int) or version < WORKFLOW_VERSION
        if legacy:
            st.caption("這是舊版保存內容，未提供利好／利空評分；按「分析」可重新生成新版快訊。"
                       if not scores else "這是舊版保存內容；按「分析」可重新生成新版快訊。")
        if historical:
            st.caption("歷史判斷快照，並非已證實事實；請對照當時證據及後續更新。")
        # Plain text preserves old saved snapshots without activating model links.
        st.text(summary.get("text") or brief.get("headline") or "這個版本未保存快訊摘要。")
        _impact_scores(scores, source_ids)
        if not scores and not legacy:
            st.caption("這個版本未提供可顯示的標的評分。")
        displayed_ids = list(summary.get("source_ids") or [])
        for score in scores:
            displayed_ids.extend((score.get("reason") or {}).get("source_ids") or [])
        _brief_sources({"source_ids": displayed_ids}, sources)
        status = metadata.get("review_status", "pending")
        if status == "passed":
            st.caption("模型審稿完成 · 不代表已獨立核實")
        elif status == "needs_review":
            st.caption("分析仍有待核對項目")
        elif status in {"failed", "review_failed"}:
            st.warning("審稿未完成，目前顯示的是已保存初稿。")
        else:
            st.caption("初稿 · 尚未完成審稿")
    persona_review = metadata.get("persona_review", {})
    if persona_review.get("company"):
        with st.expander("巴菲特風格 · 公司基本面覆核"):
            st.text(persona_review["company"] + " · " + persona_review["question"])
            if persona_review.get("status") == "reviewed":
                _statement({"text": persona_review["reasoning"], "source_ids": persona_review["evidence_ids"]}, source_ids)
                application = brief.get("persona_application") or {}
                label = {"adopted": "採納", "qualified": "部分採納", "rejected": "未採納"}.get(application.get("disposition"))
                if label:
                    _statement({"text": label + " · " + application["reason"], "source_ids": application["source_ids"]}, source_ids)
                st.caption("ai-hedge-fund " + persona_review["upstream_version"] + " · 資料截至 " + _hk_time(persona_review["as_of"]))
                if (persona_review.get("ticker") and metadata.get("review_status") in {"passed", "needs_review"}
                        and application.get("disposition") in {"adopted", "qualified"}):
                    from early_winter.workbench.position_ui import render_position_sizing
                    render_position_sizing(key="news_position_" + str(revision["id"]), persona_review={
                        **persona_review, "disposition": application["disposition"], "application_reason": application["reason"]})
            elif observation := limitation(persona_review, source_ids):
                st.caption("人物保留判斷的理由")
                st.text(observation["reasoning"])
                _brief_sources({"source_ids": observation["evidence_ids"]}, sources)
            else:
                st.caption("本次沒有可採用的人物意見 · " + str(persona_review.get("reason", "")))
    context = revision.get("knowledge_context")
    if context:
        with st.expander("本次參考的方法與套用情況", expanded=True):
            applications = brief.get("method_applications", [])
            st.caption(f"提供 {len(context.get('methods', []))} 條方法片段；模型回報套用 {len(applications)} 項。引用檢查不代表推論已獲證實。")
            methods = {m["id"]: m for m in context.get("methods", [])}
            for application in applications:
                method = methods.get(application.get("method_id"))
                if method:
                    st.text(f"[{method['id']}] 記憶 #{method['memory_id']} · " + "、".join(method.get("source_titles", [])))
                    _statement(application.get("application"), source_ids)
                    st.text("適用限制：" + str(application.get("limitations", "")))
            if not applications:
                st.caption("本次未回報可核對的方法套用；可展開來源片段檢查相關性。")
            render_method_context(context)
    with st.expander("來源", expanded=False):
        for source in sources:
            st.text(f"[{source.get('id', '')}] {source.get('title') or '未提供標題'}")
            st.text("材料：" + str(source.get("content_scope") or "未標示")
                    + " · 發布：" + str(source.get("published_at") or "未知"))
            if source.get("content_scope") == "search_summary":
                st.caption("搜尋模型整理的摘要，尚未獨立核對原文。")
            if source.get("content_truncated"):
                st.caption("這次分析只使用了來源的一部分文字。")
            if url := _safe_url(source.get("url")):
                st.link_button("核對來源 " + str(source.get("id") or ""), url)
        st.download_button("下載這次研判與證據", json.dumps(revision, ensure_ascii=False, indent=2).encode("utf-8"),
                           file_name="event-analysis.json", mime="application/json",
                           key=f"event_download_{revision.get('id')}", on_click="ignore")


def render_method_context(context):
    diagnostics = (context or {}).get("retrieval_diagnostics", {})
    if diagnostics.get("fallback_reason"):
        st.info("本次語意搜尋未能使用，已改用關鍵詞搜尋；來源與時間限制仍然有效。")
    elif diagnostics.get("effective_mode") == "hybrid":
        st.caption("本次搜尋：語意向量與關鍵詞混合檢索。")
    elif diagnostics.get("effective_mode") == "bm25":
        st.caption("本次搜尋：關鍵詞與中英文概念檢索。")
    methods = (context or {}).get("methods", [])
    cases = (context or {}).get("cases", [])
    counterexamples = (context or {}).get("counterexamples", [])
    if not methods and not cases and not counterexamples:
        st.info("本次未取回可用的方法片段。可調整研究問題或方法來源；系統不會聲稱已套用方法。")
        return
    st.caption("以下是實際取回的方法資料；預覽不呼叫模型。原文、已保存理解和本次新聞事實須分別核對。")
    for method in [*methods, *cases, *counterexamples]:
        with st.expander(f"[{method['id']}] 記憶 #{method['memory_id']} · {method.get('title', '')}"):
            st.text("來源：" + "、".join(method.get("source_titles", [])))
            label = {"source_excerpt": "原文片段", "user_added": "使用者筆記",
                     "summary": "已保存摘要（衍生內容）"}.get(method.get("kind"), "研究記憶（衍生內容）")
            if method in cases:
                st.caption("歷史案例：用於比較條件，不作為本次事件已發生的證據。")
            elif method in counterexamples:
                st.caption("反證或失敗經驗：用於檢查假設，仍需核對原始情境。")
            st.text(label + "：" + method.get("source_excerpt", ""))
            for field, label in (("summary", "已保存理解"), ("conditions", "適用條件"),
                                 ("limitations", "限制"), ("research_use", "研究用途")):
                value = method.get("understanding", {}).get(field)
                if value:
                    st.text(label + "：" + value)


def _event_changed():
    st.session_state.pop("event_topic", None)
    st.session_state.pop("event_result", None)


def render_news_analysis_tab(*, provider, model, api_key, analysis_available, db_path=None, knowledge_bridge=None):
    """Keep the existing text area and 分析 action as the primary entry point."""
    news_text = st.text_area("貼上新聞內容", height=200, placeholder="輸入中文或英文新聞…", key="event_news_text", persist_state="session")
    st.caption("直接列出可能受影響的公司／產業、利好與利空評分（各 10 分滿分），以及原因。")
    if len(news_text.strip()) > MAX_SOURCE_CHARS:
        st.warning(f"這則新聞超過 {MAX_SOURCE_CHARS:,} 字元；本次會使用前 {MAX_SOURCE_CHARS:,} 字元，請先保留需要分析的關鍵段落。")
    try:
        with EventStore(db_path) as store:
            view_store = knowledge_bridge.wrap_store(store) if knowledge_bridge else store
            _render_analysis_controls(news_text, store=store, provider=provider, model=model,
                                      api_key=api_key, analysis_available=analysis_available,
                                      knowledge_bridge=knowledge_bridge, view_store=view_store)
    except Exception as exc:
        st.error(analysis_error_message(exc))
    # The standalone news package can run without the wider Winter workbench.
    try:
        from early_winter.workbench.analyst_acceptance import render_costco_acceptance
    except ModuleNotFoundError as exc:
        if exc.name not in {"early_winter", "early_winter.workbench", "early_winter.workbench.analyst_acceptance"}:
            raise
    else:
        render_costco_acceptance(provider, model, api_key, analysis_available, context="news")


def _render_analysis_controls(news_text, *, store, provider, model, api_key, analysis_available,
                              knowledge_bridge=None, view_store=None):
    view_store = view_store or store
    using_methods = bool(knowledge_bridge and knowledge_bridge.source_ids)
    knowledge_as_of = None
    events = store.list_events(limit=50)
    by_id = {event["id"]: event for event in events}
    pending = st.session_state.pop("event_pending_selection", None)
    if pending:
        if pending not in by_id:
            previous = store.get_event(pending)
            if previous:
                by_id[pending] = previous
        if pending in by_id:
            st.session_state["event_selection"] = pending
    if st.session_state.get("event_selection") not in by_id:
        st.session_state["event_selection"] = None
    flash = st.session_state.pop("event_flash", None)
    if flash:
        st.success(flash)
    with st.expander("事件歷史、來源與補證設定"):
        event_id = st.selectbox("事件連結", [None, *by_id],
            format_func=lambda value: "建立新事件" if value is None else by_id[value]["title"],
            key="event_selection", on_change=_event_changed,
            help="同一事件的後續消息選擇已有事件；不同事件請選建立新事件。", persist_state="session")
        default_topic = by_id[event_id]["title"] if event_id else ""
        topic = st.text_input("事件名稱／研究問題（選填）", value=default_topic, key="event_topic", max_chars=300,
                              placeholder="留空時以新聞首行作為事件名稱", persist_state="session")
        source_url = st.text_input("新聞原文連結（選填）", key="event_source_url",
                                   placeholder="https://…", max_chars=2000, persist_state="session").strip()
        published_at = st.text_input("原文發布時間（選填，須含時區）", key="event_published_at",
            placeholder="2025-06-12T16:15:00-04:00", max_chars=64,
            help="未填時，以本次貼上時間記錄材料何時可用。").strip()
        if using_methods:
            st.session_state["event_save_daily"] = False
        save_daily = st.checkbox("同時儲存到日報庫", value=not using_methods, key="event_save_daily",
                                 disabled=using_methods, persist_state="session")
        if using_methods:
            st.caption("引用知識方法的研判保存於事件歷史，並隨方法來源更新或刪除而失效；可在結果中下載。")
            knowledge_as_of = st.text_input("知識截止時間（選填，須含時區）", key="event_knowledge_asof",
                placeholder="例如 2026-11-08T12:00:00+08:00",
                help="留空使用目前有效知識；填寫時只使用截止前可見的目前版本，不還原已被覆寫的舊版本。").strip() or None
        search_enabled = st.checkbox("按資料缺口搜尋補證", value=False, key="event_search_enabled", persist_state="session")
        search_key = ""
        include_x = False
        rounds = 1
        turns = 2
        if search_enabled:
            st.caption("搜尋使用 xAI，另計費；設定限制輪數與輸出長度，不保證固定金額。")
            if provider == "xai":
                search_key = api_key
                st.caption("使用側欄的 xAI API key 搜尋。")
            else:
                entered = st.text_input("補證用 xAI API key", type="password", key="event_search_api_key",
                                        help="只保留於目前工作階段，不會將其他服務商的 key 送往 xAI。", persist_state="session").strip()
                search_key = entered or provider_environment_key("xai")
                if not entered and search_key:
                    st.caption("補證使用本機環境設定的 xAI API key。")
            include_x = st.checkbox("同時搜尋 X 貼文", value=False, key="event_include_x", persist_state="session")
            rounds = st.selectbox("最多補證輪數", [1, 2], key="event_search_rounds", persist_state="session")
            turns = st.selectbox("每輪最多搜尋步數", [1, 2], index=1, key="event_search_turns", persist_state="session")
            if not search_key:
                st.info("請設定 xAI API key，或關閉補證以使用目前提供的資料。")
    allowed = analysis_available and (not search_enabled or bool(search_key))
    if using_methods and st.button("預覽分析師方法（不使用 API）", key="event_preview_methods",
                                   disabled=not news_text.strip()):
        try:
            method_preview = knowledge_bridge.retrieve((topic.strip() + "\n" + news_text.strip())[:12000],
                **({"as_of": knowledge_as_of} if knowledge_as_of else {}))
            render_method_context(method_preview)
        except (ValueError, OSError):
            st.error("無法讀取方法來源，請重新選取後再試。")
    if event_id:
        st.text("本次延續事件：" + by_id[event_id]["title"])
        st.caption("若貼上的是另一件事，請在上方設定選擇「建立新事件」。")
    if st.button("分析", type="primary", disabled=not allowed, key="event_analyze"):
        if not news_text.strip():
            st.info("請先貼上要分析的新聞。")
        elif source_url and not _safe_url(source_url):
            st.error("原文連結須為不含登入資訊的完整 http 或 https 網址。")
        elif rounds not in (1, 2) or turns not in (1, 2) or not allowed:
            st.error("請確認分析與搜尋設定。")
        else:
            resolved_topic = topic.strip() or news_text.strip().splitlines()[0][:120]
            article = {"id": "manual-" + hashlib.sha256(news_text.strip().encode("utf-8")).hexdigest(),
                       "title": resolved_topic, "content": news_text.strip(), "summary": "",
                       "content_scope": "provided_text", "source_type": "manual", "url": source_url,
                       "source_name": "手動貼上的新聞", "source_kind": "manual"}
            progress = st.empty()
            try:
                if published_at:
                    article["published_at"] = timestamp(published_at).isoformat()
                progress.info("開始整理事件及相關歷史…")
                method_context = knowledge_bridge.retrieve(resolved_topic + "\n" + news_text.strip(),
                    **({"as_of": knowledge_as_of} if knowledge_as_of else {})) if using_methods else None
                analysis_store = knowledge_bridge.wrap_store(store, method_context, for_analysis=True) if knowledge_bridge else store
                method_args = {"method_context": method_context} if method_context else {}
                revision = analyze_event([article], topic=resolved_topic, event_id=event_id, store=analysis_store,
                    provider=provider, model=model, api_key=api_key, search_enabled=search_enabled,
                    search_api_key=search_key, include_x=include_x, max_search_rounds=rounds,
                    max_search_turns=turns,
                    on_progress=lambda stage, *_: progress.info(_STAGES.get(stage, "分析進行中…")), **method_args)
                message = "已保存事件研判。"
                if revision.get("metadata", {}).get("cached"):
                    message = "已載入相同資料及設定的研判，沒有重複呼叫模型。"
                if save_daily and not using_methods and not revision.get("metadata", {}).get("knowledge_managed"):
                    try:
                        analysis = brief_to_analysis(revision["brief"])
                        data = analysis.model_dump() if hasattr(analysis, "model_dump") else analysis
                        saved = save_event(news_text.strip(), data, source="web")
                        message += " 已儲存到日報庫。" if saved else " 日報庫已有這則新聞。"
                    except Exception:
                        message += " 事件研判已保存，但日報庫儲存失敗。"
                st.session_state["event_pending_selection"] = revision["event_id"]
                # A cached input can refer to an older version of this event.
                # Keep the actual returned snapshot, not merely the event ID.
                st.session_state["event_result"] = ({"id": revision["id"], "event_id": revision["event_id"]}
                    if revision.get("metadata", {}).get("knowledge_managed") else revision)
                st.session_state["event_flash"] = message
                progress.empty()
                st.rerun()
            except Exception as exc:
                progress.empty()
                st.error(analysis_error_message(exc))
    if event_id:
        revisions = view_store.list_revisions(event_id, limit=20)
        if revisions:
            st.subheader("分析結果")
            selected = st.session_state.get("event_result")
            if isinstance(selected, dict) and hasattr(view_store, "get_revision"):
                selected = view_store.get_revision(selected.get("id"))
            if not isinstance(selected, dict) or selected.get("event_id") != event_id:
                selected = revisions[0]
            st.caption("下方是本次載入的已保存研判；修改新聞後，按「分析」才會產生新版本。")
            render_event_revision(selected, historical=selected["id"] != revisions[0]["id"])
            others = [revision for revision in revisions if revision["id"] != selected["id"]]
            if others:
                with st.expander(f"其他已保存判斷（最近 {len(others)} 次）"):
                    for revision in others:
                        render_event_revision(revision, historical=True)
        else:
            st.info("這個事件還沒有已保存的研判。")
    elif not news_text.strip():
        st.caption("也可以在設定中選擇已有事件，查看保存的判斷與來源。")
