"""Hand an exact saved conversation turn to the versioned, editable market report library."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3

import streamlit as st

from .i18n import tr

from ..weekly_archive import load_report
from .conversation import context_metadata
from .store import WorkbenchStore


def draft_message_context(context, response):
    """Keep compact receipts for the news actually delivered alongside the answer."""
    rows = response.get("news_sources") or []
    if not rows and response.get("output_language") != "en":
        return context
    data = json.loads(context) if context else {}
    if response.get("output_language") == "en":
        data["output_language"] = "en"
    data["chat_news_sources"] = [
        {key: str(row[key])[:limit] for key, limit in (
            ("id", 80), ("source_id", 200), ("title", 250), ("url", 2000), ("provider", 100),
            ("original_published_at", 80), ("published_at", 80), ("available_at", 80),
            ("retrieved_at", 80), ("publication_status", 80), ("content_scope", 120), ("text", 1400),
        ) if row.get(key) is not None}
        for row in rows[:6]
    ]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _weekly_sources(report, answer, english=False):
    """Link the archived edition and snapshot any original evidence IDs named in the answer."""
    rows = [{"id": report["id"], "title": report["title"], "published_at": report["week_end"],
             "content_scope": "Archived weekly report" if english else "封存週報",
             "summary": f"Weekly edition {report['id']}" if english else f"週報版本 {report['id']}"}]
    for item in report.get("evidence", []):
        key = str(item.get("id") or "")
        if not key or not re.search(r"(?<![\w.:-])" + re.escape(key) + r"(?![\w.:-])", answer, re.ASCII):
            continue
        row = {"id": key, "title": item.get("title") or item.get("label") or key,
               "url": item.get("url") or item.get("source_url") or "",
               "published_at": item.get("published_at") or item.get("end_date") or "",
               "summary": item.get("summary") or "", "content_scope": "Archived evidence" if english else "封存週報中的引用"}
        if "change" in item:
            row["summary"] = (f"{item.get('start_date', '')} {item.get('previous', '')} → "
                              f"{item.get('end_date', '')} {item.get('value', '')} {item.get('unit', '')}")
        rows.append(row)
    return rows


def save_chat_market_draft(workbench, reports, chat_id, message_id):
    exchange = workbench.get_exchange(chat_id, message_id)
    if not exchange:
        raise ValueError("找不到原對話的問題或回覆，請重新開啟對話。")
    question, message = exchange
    context = context_metadata(message)
    english = context.get("output_language") == "en"
    if (message["provider"] == "local" or "book_chat" in context
            or "book_chat" in context_metadata(question)):
        raise ValueError("書籍對話由知識庫管理。請從原來源查看引用。")

    answer = message["content"]
    prompt = question["content"]
    origin = {"chat_id": chat_id, "message_id": message_id, "question_id": question["id"],
              "answered_at": message["created_at"]}
    sources = []
    as_of = ""
    material = []
    if edition := context.get("weekly_report_id"):
        report = load_report(edition)
        if not report or edition != context_metadata(question).get("weekly_report_id"):
            raise ValueError("無法核對這一輪對話所用的週報版本。")
        sources.extend(_weekly_sources(report, answer, english))
        origin.update(weekly_report_id=edition, weekly_cutoff=report["week_end"])
        material.append(f"Archived report: {report['title']} · Cutoff {report['week_end']} · Edition {edition}"
                        if english else f"封存週報《{report['title']}》，截稿 {report['week_end']}，版本 {edition}。")
        # Older weekly replies persisted their news receipts inside their body.
        if context.get("chat_news_sources") or context.get("weekly_scope") == "supplemented" or "本次新聞來源：" in answer:
            material.append("Additional sources were used. Check each source date." if english else "本輪曾補查週報以外的資料，請依各來源日期核對。")
        elif context.get("weekly_scope") == "archived":
            as_of = report["week_end"]
        else:
            material.append("The report cutoff was recorded, but the scope of supplementary research is unknown."
                            if english else "這是較早保存的對話，週報截稿日已記錄，該輪的補查範圍未記錄。")
    if experiment := context.get("experiment_id"):
        origin["experiment_id"] = experiment
        case_ids = [str(c["id"]) for c in context.get("cases", []) if isinstance(c, dict) and c.get("id")]
        origin["case_ids"] = case_ids
        sources.append({"id": experiment, "title": context.get("label") or experiment, "content_scope": "附上的實驗摘要",
                        "summary": json.dumps({k: context[k] for k in ("period", "cases", "limitations") if k in context},
                                              ensure_ascii=False), "source_name": context.get("source", "")})
        if english:
            material.append(f"Experiment {experiment}" + (f", variants {', '.join(case_ids)}" if case_ids else ""))
        else:
            material.append(f"實驗 {experiment}" + (f"，方案 {'、'.join(case_ids)}" if case_ids else "") + "。")
    for item in context.get("chat_news_sources") or []:
        sources.append({**item, "summary": item.get("text") or "", "publisher": item.get("provider") or ""})
    body = f"## 研究問題\n\n{prompt}\n\n## 對話判斷（待核對）\n\n{answer}"
    if english:
        body = f"## Research question\n\n{prompt}\n\n## Assessment from the conversation (unreviewed)\n\n{answer}"
    if material:
        body += ("\n\n## Research evidence\n\n" if english else "\n\n## 研究依據\n\n") + "\n".join("- " + line for line in material)
    title = " ".join(prompt.split())[:90] or ("AI research conversation" if english else "AI 對話研究草稿")
    return reports.create_report(
        topic=title, title=title, body=body, as_of=as_of, sources=sources,
        provider=message["provider"], model=message["model"],
        metadata={"report_scope": "chat_draft", "review_status": "draft", "chat_origin": origin,
                  "output_language": "en" if english else "zh-Hant"},
        origin_key=f"workbench-chat:{chat_id}:{message_id}",
    )


def _workbench():
    default = Path(__file__).resolve().parents[3] / ".local" / "workbench.sqlite3"
    return WorkbenchStore(os.environ.get("EARLY_WINTER_WORKBENCH_DB") or default)


def render_save_chat_draft(chat_id, message, report=None, *, store=None):
    if (message.get("role") != "assistant" or message.get("provider") == "local"
            or message.get("book_message") or "book_chat" in context_metadata(message)):
        return
    if not st.button(tr("存為研究草稿", "Save as research draft"), icon=":material/note_add:", key=f"market_draft_{message['id']}"):
        return
    from early_winter_news.research_store import ResearchStore, ResearchStoreError
    try:
        with ResearchStore() as reports:
            saved = save_chat_market_draft(store or _workbench(), reports, chat_id, message["id"])
    except (ValueError, OSError, sqlite3.Error, ResearchStoreError) as exc:
        st.warning(str(exc) if isinstance(exc, ValueError) else tr("無法保存草稿，請檢查本機報告庫後重試。", "Could not save the draft. Check the local report library and try again."))
        return
    st.session_state.update(pending_report_display=saved["id"],
                            report_gallery_flash=("success", tr("已開啟這則回覆的研究草稿。", "Opened the research draft for this reply.")))
    st.rerun()


def _open_original_chat(chat_id):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="對話", next_chat=chat_id)


def open_archived_week(edition):
    st.session_state.update(workspace="每週市場研報", weekly_next_edition=edition)


def render_chat_draft_origin(report):
    origin = (report.get("metadata") or {}).get("chat_origin") or {}
    chat_id, message_id = origin.get("chat_id"), origin.get("message_id")
    if not isinstance(chat_id, str) or not isinstance(message_id, int):
        return
    st.caption(tr("AI 對話草稿 · 引用與研究問題取自保存時的對話。", "AI conversation draft · Citations and the research question come from the conversation as saved."))
    available = _workbench().get_exchange(chat_id, message_id) is not None
    with st.container(horizontal=True):
        st.button(tr("返回原對話", "Return to original conversation"), disabled=not available, key="market_draft_open_chat",
                  help=None if available else tr("原對話已移除。", "The original conversation was removed."), on_click=_open_original_chat, args=(chat_id,))
        if edition := origin.get("weekly_report_id"):
            st.button(tr("查看封存週報", "View archived weekly report"), disabled=load_report(edition) is None, key="market_draft_open_week",
                      on_click=open_archived_week, args=(edition,))
