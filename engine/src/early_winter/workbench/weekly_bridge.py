"""Open a dated research snapshot in chat or prefill an opportunity investigation."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

import streamlit as st

from .i18n import output_language, tr

from ..weekly_archive import format_weekly_context, list_reports, load_report
from . import chat
from .conversation import connection_fingerprint, context_metadata


def open_weekly_chat(report_id):
    st.session_state.pop("next_chat", None)
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="對話",
                            chat_selection="new", weekly_chat_report=report_id)


def open_weekly_opportunities(report_id):
    st.session_state.update(workspace="板塊機會", sector_view="啟動研究", weekly_sector_report=report_id)


def _choose_report(widget_key):
    versions = {item["id"]: item for item in list_reports(limit=100)}
    selected = st.session_state.get(widget_key)
    # A deep link may point to an older retained version outside the first page.
    if selected and selected not in versions:
        older = load_report(selected)
        if older:
            versions[selected] = older
        else:
            st.session_state.pop(widget_key, None)
            st.warning(tr("選取的週報版本已無法讀取。", "The selected weekly report version is unavailable."))
    if not versions:
        return None

    no_report = tr("不附週報", "No weekly report")

    def label(report_id):
        if not report_id:
            return no_report
        row = versions[report_id]
        return f"{row['week_end']} · {row['title']} · {report_id[-6:]}"

    return st.selectbox(tr("研究週報（選填）", "Weekly research report (optional)"), ["", *versions], format_func=label, key=widget_key)


def weekly_question_context(report, question):
    """Retrieve cited IDs, market names and release keywords from the selected edition."""
    requested = set(re.findall(r"[A-Z0-9^.=:_-]*[A-Z][A-Z0-9^.=:_-]*", question.upper()))
    stop_words = {"IS", "IN", "TO", "THE", "AND", "ARE", "WITH", "WHAT", "WERE", "FOR", "ABOUT", "WEEK", "ETF"}
    keywords = {token for token in requested - stop_words if len(token) > 1}
    question_lower = question.casefold()
    aliases = {"恒指": "恒生指數", "恆指": "恒生指數", "日股": "日經", "金價": "黃金", "油價": "原油",
               "美元日圓": "美元兌日圓", "美債": "美國國債", "CPI": "消費物價指數", "PPI": "生產物價指數",
               "EPS": "盈利", "估值": "市盈率", "P/E": "市盈率", "FCF": "自由現金流", "沃勒": "Waller"}
    query_names = question_lower + " " + " ".join(name.casefold() for term, name in aliases.items()
                                                  if term.casefold() in question_lower)
    named_pairs = {"黃金", "原油", "日經", "恆生", "恒生", "能源", "利差", "歐元", "日圓", "美債",
                   "美股", "國債", "公用", "金融", "工業", "通訊", "醫療", "科技", "物價", "盈利", "估值", "利率"}
    focused = []
    for item in report.get("evidence", []):
        codes = {str(item[k]).upper() for k in ("id", "symbol") if item.get(k)}
        label = str(item.get("label") or item.get("title") or "")
        title_words = set(re.findall(r"[A-Z]+", label.upper()))
        body_words = set(re.findall(r"[A-Z]+", str(item.get("summary") or "").upper()))
        name_match = 0
        for word in re.findall(r"[\u3400-\u9fff]+", label):
            match = SequenceMatcher(None, word, query_names, autojunk=False).find_longest_match()
            if match.size >= 3 or word[match.a:match.a + match.size] in named_pairs:
                name_match = max(name_match, match.size)
        translated = sum(name.casefold() in label.casefold() for term, name in aliases.items() if term.casefold() in question_lower)
        strength = (bool(requested & codes), bool(keywords & title_words) or bool(translated), len(keywords & body_words), name_match)
        if any(strength):
            focused.append((strength, item))
    if not focused:
        return format_weekly_context(report)
    focused.sort(key=lambda match: match[0], reverse=True)
    selected = {**report, "summary": "", "themes": [], "studies": [], "weekly_editorial": {},
                "opportunities": [], "evidence": [item for score, item in focused]}
    return (format_weekly_context(report, max_chars=9000) + "\n本次問題點名的週報來源\n"
            + format_weekly_context(selected, max_chars=5000))


def archived_chat_history(history):
    """Keep archive-only turns for the next frozen-date question, retaining the full transcript on screen."""
    archived, pending = [], []
    legacy_mixed = False
    for message in history:
        pending.append(message)
        if message["role"] != "assistant":
            continue
        metadata = context_metadata(message)
        scope = metadata.get("weekly_scope")
        if scope in {"archived", "supplemented"}:
            legacy_mixed = scope == "supplemented"
        elif metadata.get("chat_news_sources") or "本次新聞來源：" in message["content"]:
            # Old clients sent all earlier answers. Their later unmarked turns could reuse these facts.
            legacy_mixed = True
        if not legacy_mixed:
            archived.extend(pending)
        pending.clear()
    return archived + pending


def _chat_sources(report, history):
    from ..weekly_research import _url
    from .chat_market_drafts import open_archived_week

    with st.popover(tr("週報與原始來源", "Weekly report and original sources"), icon=":material/source:", key="weekly_chat_sources",
                    on_change="rerun") as sources:
        if not sources.open:
            return
        st.caption(tr(f"截稿 {report['week_end']} · 封存版本 {report['id']}", f"Cutoff {report['week_end']} · Archived version {report['id']}"))
        st.button(tr("開啟這一版週報", "Open this weekly report version"), key="weekly_chat_open_edition",
                  on_click=open_archived_week, args=(report["id"],))
        rows = [{tr("編號", "ID"): item.get("id"), tr("來源", "Source"): item.get("title") or item.get("label"),
                 tr("發布或觀測日期", "Publication or observation date"): item.get("published_at") or item.get("end_date"),
                 tr("原文", "Original"): _url(item.get("url") or item.get("source_url") or "") or None}
                for item in report.get("evidence", ())]
        columns = {tr("原文", "Original"): st.column_config.LinkColumn(display_text=tr("原始連結", "Original link"))}
        if rows:
            st.dataframe(rows, hide_index=True, column_config=columns, alt=tr("該版週報封存證據及當時原始連結", "Archived evidence and original links for this report version"))
        news_rows = []
        for message in history:
            for item in context_metadata(message).get("chat_news_sources", []):
                news_rows.append({tr("回覆編號", "Reply ID"): message["id"], tr("來源", "Source"): item.get("title"),
                                  tr("原文發布", "Originally published"): item.get("original_published_at"),
                                  tr("取得時間", "Retrieved"): item.get("retrieved_at") or item.get("available_at"),
                                  tr("原文", "Original"): _url(item.get("url", "")) or None})
        if news_rows:
            st.caption(tr("個別追問另外補查的資料", "Supplementary research for follow-up questions"))
            st.dataframe(news_rows, hide_index=True, column_config=columns, alt=tr("各次追問補查的來源及日期", "Sources and dates for each follow-up"))
        with st.expander(tr("閱讀封存正文", "Read the archived report")):
            st.markdown(report["markdown"])


def render_weekly_chat(store, chat_id, provider_id, model, api_key, ready, *, attachments=None):
    """Bind multi-turn discussion to an immutable report ID stored with every turn."""
    from .chat_market_drafts import draft_message_context, render_save_chat_draft

    history = store.get_messages(chat_id) if chat_id != "new" else []
    if chat_id == "new":
        if attachments is None:
            report_id = _choose_report("weekly_chat_report")
        else:
            with attachments:
                report_id = _choose_report("weekly_chat_report")
    else:
        report_id = next((context_metadata(m).get("weekly_report_id") for m in reversed(history)
                          if context_metadata(m).get("weekly_report_id")), None)
    if not report_id:
        return False
    report = load_report(report_id)
    history = [m for m in history if context_metadata(m).get("weekly_report_id") == report_id]
    if report:
        if attachments is not None and chat_id != "new":
            attachments.caption(tr(f"這段對話引用 {report['week_end']} 的《{report['title']}》，封存版本 {report_id[-6:]}。", f"This conversation uses “{report['title']}” for {report['week_end']}, archived version {report_id[-6:]}."))
        st.subheader(report["title"], anchor=False)
        st.caption(tr(f"週報截至 {report['week_end']} · 封存版本 {report_id[-6:]}", f"Weekly report through {report['week_end']} · Archived version {report_id[-6:]}"))
        _chat_sources(report, history)
    for message in history:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if context_metadata(message).get("weekly_scope") == "supplemented":
                st.caption(tr("此回覆涵蓋週報以外的補查脈絡，可在「週報與原始來源」核對日期。", "This reply includes research beyond the archived report. Check the dates under Weekly report and original sources."))
            if report:
                render_save_chat_draft(chat_id, message, report, store=store)
    if not report:
        st.warning(tr("原週報版本已無法讀取。你仍可查閱對話紀錄。", "The original report version is unavailable. You can still read the conversation."))
        return True
    add_news = st.toggle(tr("追問時可補查當前金融新聞", "Include current financial news in follow-ups"), value=False, key=f"weekly_chat_news_{report_id}",
                        help=tr("預設使用週報截稿時的封存資料。開啟後，符合條件的問題可查較新的新聞。", "By default, follow-ups use evidence archived at the report cutoff. Enable this to check newer news for eligible questions."))
    if not ready:
        st.info(tr("在「設定 → AI 與研究」選擇模型並設定 API Key，即可送出問題。", "Choose a model and enter an API key under Settings → AI and research to send a question."))
    question = st.chat_input(tr("追問本週主線、反證或候選機會…", "Ask about the week's main themes, counterevidence or investment candidates…"), key="chat_prompt", max_chars=12000,
                             disabled=not ready, submit_mode="disable")
    retry = bool(not question and history and history[-1]["role"] == "user"
                 and st.button(tr("重新送出上一則問題", "Resend previous question"), key="weekly_retry_chat", disabled=not ready))
    if not ready or not (retry or question):
        return True
    if chat_id == "new":
        chat_id = store.create_chat(tr(f"{report['week_end']} 週報 · {question[:55]}", f"Weekly report for {report['week_end']} · {question[:55]}"))
    metadata = json.dumps({"weekly_report_id": report_id})
    archived = archived_chat_history(history)
    messages = [{"role": m["role"], "content": m["content"]} for m in (history if add_news else archived)]
    if question:
        store.add_message(chat_id, "user", question, context=metadata)
        messages.append({"role": "user", "content": question})
    context = {"weekly_report": weekly_question_context(report, messages[-1]["content"])}
    try:
        from .chat_news import complete_chat_with_news
        from early_winter_news import news_store
        with st.spinner(tr("正在核對週報證據…", "Checking the weekly report's evidence…")):
            response = complete_chat_with_news(provider_id, model, api_key, messages, context,
                news_db_path=news_store.DEFAULT_DB_PATH, enabled=add_news, investment_tracking=False, output_language=output_language())
        supplemented = bool(response.get("news_sources")) or (add_news and len(archived) != len(history))
        scope = json.dumps({"weekly_report_id": report_id, "weekly_scope": "supplemented" if supplemented else "archived"})
        store.add_message(chat_id, "assistant", response["text"], response["provider"], response["model"],
                          draft_message_context(scope, response))
        st.session_state["ai_verified_connection"] = connection_fingerprint(provider_id, model, api_key)
    except chat.ChatError as error:
        st.session_state["chat_error"] = str(error)
    st.session_state["next_chat"] = chat_id
    st.rerun()


def opportunity_question(report, idea):
    """Carry the chosen lead and its actual supporting observations into the existing research form."""
    lines = [f"跟進截至 {report['week_end']} 的週報《{report['title']}》候選：{idea['title']}",
             "依據下列歷史線索，使用目前可取得的證據比較候選與替代標的、定價、催化劑及撤銷條件。"
             "清楚交代最新查證日期和相對週報的變化。",
             f"封存版本：{report['id']}"]
    for label, key in (("標的", "symbol"), ("基準", "benchmark"), ("當週推論", "thesis"),
                       ("當時定價依據", "pricing"), ("期限", "horizon"),
                       ("催化或驗證", "catalyst"), ("撤銷條件", "invalidation")):
        if idea.get(key):
            lines.append(f"{label}：{idea[key]}")
    from ..weekly_article import source_refs
    sources = {item["id"]: item for item in report.get("evidence", [])}
    for ref in source_refs(idea.get("evidence_ids", []), sources):
        item = sources[ref]
        if "change" in item:
            fact = (f"{item.get('label', '')} {item.get('start_date', '')} {item.get('previous', '')} → "
                    f"{item.get('end_date', '')} {item.get('value', '')} {item.get('unit', '')}"
                    f"（變動 {item['change']} {item.get('change_unit', '')}）")
        else:
            excerpt = str(item.get("summary", ""))[:190]
            fact = f"{item.get('published_at', '')} {item.get('title', '')} {excerpt}"
        lines.append(f"[{item['id']}] {fact} {item.get('source_url') or item.get('url') or ''}")
    text = "\n".join(lines)
    if len(text) > 2000:
        text = text[:1960].rsplit("\n", 1)[0] + "\n其餘證據請查原週報。"
    return text


def _prefill(question):
    st.session_state["sector_agent_question"] = question
    st.session_state["weekly_prefilled_text"] = question


def _clear_old_prefill(current_text=None):
    previous = st.session_state.get("weekly_prefilled_text")
    if previous and previous != current_text:
        if st.session_state.get("sector_agent_question") == previous:
            st.session_state.pop("sector_agent_question", None)
        st.session_state.pop("weekly_prefilled_text", None)


def render_weekly_opportunities():
    report_id = _choose_report("weekly_sector_report")
    if not report_id:
        _clear_old_prefill()
        return
    report = load_report(report_id)
    if not report:
        _clear_old_prefill()
        st.warning(tr("無法讀取所選週報版本。", "Could not read the selected report version."))
        return
    ideas = report.get("opportunities", [])
    if not ideas:
        _clear_old_prefill()
        st.info(tr(f"{report['week_end']} 週報沒有達到比較條件的候選。", f"No candidates in the weekly report for {report['week_end']} met the comparison criteria."))
        return
    index = st.selectbox(tr("週報候選", "Weekly report candidates"), range(len(ideas)), format_func=lambda i: ideas[i]["title"],
                         key=f"weekly_opportunity_{report_id}")
    idea = ideas[index]
    question = opportunity_question(report, idea)
    _clear_old_prefill(question)
    with st.expander(tr("查看候選的比較依據與原始來源", "View the comparison and original sources for this candidate"), expanded=True):
        st.text(question)
    st.button(tr("帶入研究問題", "Use as research question"), key="weekly_prefill", on_click=_prefill, args=(question,))
