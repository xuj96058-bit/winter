"""Browse saved local reports and delete exact, version-checked selections.

All mutations of editor/navigation state happen in callbacks (or in the
explicit pre-render show_report hook), before widgets in other tabs render.
"""
from __future__ import annotations

from .ui_language import tr

from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlsplit

import streamlit as st

from .research_export import export_markdown
from .research_store import ResearchConflictError, ResearchStore, ResearchStoreError


def show_report(report_id):
    """Select a saved report before navigation widgets render; never call rerun."""
    st.session_state["report_gallery_selected"] = report_id
    st.session_state["report_gallery_query"] = ""
    st.session_state["report_gallery_active_query"] = ""
    st.session_state["report_gallery_page"] = 0
    st.session_state["main_navigation"] = "報告展示"
    st.session_state.pop("report_detail_tool", None)


def _navigate_editor(report_id=None, *, generate=False):
    st.session_state["main_navigation"] = "研究報告"
    st.session_state["research_report_view"] = "生成新報告" if generate else "報告庫與編輯"
    if report_id is not None:
        st.session_state["research_active_report"] = report_id


def _close_report():
    st.session_state.pop("report_gallery_selected", None)
    st.session_state.pop("report_detail_tool", None)


def _apply_search():
    st.session_state["report_gallery_active_query"] = st.session_state.get("report_gallery_query", "").strip()
    st.session_state["report_gallery_page"] = 0
    st.session_state.pop("report_gallery_selected", None)
    _clear_checks()


def _reset_page():
    st.session_state["report_gallery_page"] = 0
    _clear_checks()


def _move_page(delta):
    st.session_state["report_gallery_page"] = max(0, st.session_state.get("report_gallery_page", 0) + delta)
    _clear_checks()


def _clear_checks():
    for key in list(st.session_state):
        if key.startswith("report_gallery_check_"):
            st.session_state.pop(key, None)


def _select_page(identifiers, selected):
    for identifier in identifiers:
        st.session_state["report_gallery_check_" + identifier] = selected


def _stage_delete(reports):
    if st.session_state.get("report_gallery_delete_plan"):
        st.session_state["report_gallery_flash"] = ("info", tr('請先確認或取消目前的刪除清單，再選擇其他報告。', 'Confirm or cancel the pending deletion before selecting other reports.'))
        return
    # Store only the exact visible identity, title and version, never live queries.
    st.session_state["report_gallery_delete_plan"] = [
        {"id": report["id"], "title": report["title"], "version": report["version"]}
        for report in reports]


def _cancel_delete():
    st.session_state.pop("report_gallery_delete_plan", None)


def _clean_deleted_session(identifiers):
    deleted = set(identifiers)
    for identifier in deleted:
        for prefix in ("research_editor_base_", "research_editor_title_", "research_editor_body_",
                       "research_edit_note_", "research_revision_", "research_restore_"):
            st.session_state.pop(prefix + identifier, None)
    drafts = st.session_state.get("research_editor_drafts")
    if isinstance(drafts, dict):
        st.session_state["research_editor_drafts"] = {
            identifier: value for identifier, value in drafts.items() if identifier not in deleted}
    for key in ("research_active_report", "report_gallery_selected", "pending_report_display"):
        if st.session_state.get(key) in deleted:
            st.session_state.pop(key, None)
    pdf = st.session_state.get("research_pdf")
    if isinstance(pdf, dict) and pdf.get("id") in deleted:
        st.session_state.pop("research_pdf", None)
    daily_id = st.session_state.get("daily_essay_report_id")
    if daily_id in deleted or ("daily_essay" in st.session_state and not daily_id):
        st.session_state.pop("daily_essay", None)
        st.session_state.pop("daily_essay_report_id", None)
    _clear_checks()
    st.session_state.pop("report_gallery_delete_plan", None)
    st.session_state["report_gallery_page"] = 0


def _confirm_delete():
    plan = st.session_state.get("report_gallery_delete_plan", [])
    if not plan:
        return
    if not _valid_plan(plan):
        st.session_state.pop("report_gallery_delete_plan", None)
        st.session_state["report_gallery_flash"] = ("warning", tr('刪除清單無效，沒有刪除任何報告。請重新選取。', 'Invalid selection. No reports were deleted. Select the reports again.'))
        return
    try:
        with ResearchStore() as store:
            count = store.delete_reports(expected_versions={row["id"]: row["version"] for row in plan})
    except ResearchConflictError:
        st.session_state["report_gallery_flash"] = ("warning", tr('清單內有報告已更新，本次完全未刪除。請取消後重新選取並核對版本。', 'A selected report was updated. No reports were deleted. Cancel, reselect and check versions.'))
        return
    except ResearchStoreError:
        st.session_state["report_gallery_flash"] = ("warning", tr('刪除未完成，本次沒有刪除任何報告。部分報告可能已移除，或本機資料庫暫時無法寫入；請取消後重新選取。', 'Deletion failed. No reports were removed. Cancel and reselect after checking the library.'))
        return
    _clean_deleted_session(row["id"] for row in plan)
    st.session_state["report_gallery_flash"] = ("success", f"已永久刪除 {count} 份本機報告、來源快照與全部歷史版本。")


def _valid_plan(plan):
    if not isinstance(plan, list) or not 1 <= len(plan) <= 100:
        return False
    identifiers = set()
    for row in plan:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip()
                or not isinstance(row.get("title"), str) or not isinstance(row.get("version"), int)
                or isinstance(row["version"], bool) or row["version"] < 1 or row["id"] in identifiers):
            return False
        identifiers.add(row["id"])
    return True


def _report_type(report):
    metadata = report.get("metadata") or {}
    if metadata.get("report_scope") == "chat_draft":
        return "AI 對話草稿"
    if metadata.get("daily_selection"):
        return "市場日報"
    if metadata.get("report_scope") == "imported" or report.get("provider") == "import":
        return "匯入報告"
    return {"gap": "資料缺口簡報", "research": "研究報告", "argumentative": "議論文研究報告"}.get(
        metadata.get("report_mode"), "研究報告")


def _display_time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return "時間未提供"


def _excerpt(body, limit=180):
    lines = [line.strip() for line in str(body or "").splitlines()
             if line.strip() and not re.match(r"^\s*(?:#{1,6}\s|```|[-=_]{3,}\s*$)", line)]
    text = " ".join(lines)
    text = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`>]+", "", text)
    return text[:limit].rstrip() + ("…" if len(text) > limit else "")


def _valid_link(value):
    try:
        parts = urlsplit(str(value or ""))
        return bool(parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password)
    except ValueError:
        return False


def _delete_confirmation():
    plan = st.session_state.get("report_gallery_delete_plan", [])
    if not plan:
        return
    if not _valid_plan(plan):
        st.warning(tr('刪除清單無效，請取消後重新選取；沒有刪除任何報告。', 'Invalid selection. Cancel and select the reports again. No reports were deleted.'))
        st.button(tr('取消刪除', 'Cancel deletion'), key="report_gallery_cancel_delete", on_click=_cancel_delete)
        return
    with st.container(border=True):
        st.subheader(tr('確認永久刪除', 'Confirm permanent deletion'))
        st.warning(tr('以下報告會從本機報告庫永久刪除，包括來源快照及全部歷史版本，無法在程式內還原。', 'These reports, their source snapshots and all versions will be permanently removed from the local library. This cannot be undone in the app.'))
        for row in plan:
            st.write(f"{row['title']} · v{row['version']}")
        st.caption(tr('已下載至其他位置的檔案不受影響。新聞庫與圖表庫的原始資料仍會保留。', 'Files already downloaded elsewhere and original news and chart library data are retained.'))
        with st.container(horizontal=True):
            st.button(tr('永久刪除以上 {0} 份報告', 'Permanently delete these {0} reports').format(len(plan)), key="report_gallery_confirm_delete",
                      type="primary", on_click=_confirm_delete)
            st.button(tr('取消刪除', 'Cancel deletion'), key="report_gallery_cancel_delete", on_click=_cancel_delete)


def _details(store, report, render_origin=None, render_tools=None):
    identifier = report["id"]
    with st.container(border=True):
        st.subheader(report["title"])
        st.caption(tr('{0} · 已保存 v{1} · 資料截至 {2} · 更新 {3}（香港時間）', '{0} · Saved v{1} · Data as of {2} · Updated {3} (Hong Kong time)').format(_report_type(report), report['version'], report.get('as_of') or tr('未提供', 'Unavailable'), _display_time(report.get('updated_at'))))
        metadata = report.get("metadata") or {}
        if render_origin and metadata.get("report_scope") == "chat_draft":
            render_origin(report)
        if metadata.get("report_mode") == "gap":
            st.warning(tr('這是資料缺口簡報，必要證據尚未齊備。', 'This brief documents data gaps. Required evidence is still missing.'))
        reviewed = metadata.get("reviewed_version")
        if reviewed and reviewed != report["version"]:
            st.caption(tr('AI 審稿基於 v{0}；目前版本有後續修改，仍須人工核對。', 'The AI review covers v{0}. Later edits need manual verification.').format(reviewed))
        elif metadata.get("review_status") in {"pending", "draft", "review_failed", "needs_review"}:
            st.caption(tr('此報告仍有待審稿或核對項目，可前往編輯頁查看。', 'Some review items are pending. Open the editor for details.'))
        with st.container(horizontal=True):
            st.button(tr('編輯這份報告', 'Edit this report'), key="report_gallery_detail_edit", on_click=_navigate_editor, args=(identifier,))
            st.button(tr('關閉閱讀', 'Close reader'), key="report_gallery_close", on_click=_close_report)
            st.button(tr('刪除這份報告', 'Delete this report'), key="report_gallery_detail_delete", on_click=_stage_delete, args=([report],))
        if render_tools and render_tools(report):
            return
        from .chartbook_ui import render_report_body
        render_report_body(report["body"])
        with st.expander(tr('來源快照（{0} 份）', 'Source snapshots ({0})').format(len(report.get('sources') or []))):
            if not report.get("sources"):
                st.caption(tr('這份報告沒有保存獨立來源快照。', 'This report has no separate source snapshots.'))
            for index, source in enumerate(report.get("sources") or [], 1):
                st.markdown(f"**[{source.get('id') or index}] {source.get('title') or '未提供標題'}**")
                st.caption(f"{source.get('publisher') or source.get('source_name') or '發布者未提供'} · "
                           f"{source.get('publication_date') or source.get('published_at') or '日期未提供'} · "
                           f"{source.get('content_scope') or source.get('source_type') or '範圍未標示'}")
                st.text(str(source.get("content") or source.get("summary") or "來源沒有保存文字內容。"))
                if _valid_link(source.get("url")):
                    st.link_button(tr('核對來源 {0}', 'Check source {0}').format(index), source["url"])
        revisions = store.list_revisions(identifier)
        export = {**report, "revisions": revisions}
        stem = f"research-{identifier}-v{report['version']}"
        with st.container(horizontal=True):
            st.download_button(tr('下載 Markdown', 'Download Markdown'), export_markdown(report), file_name=stem + ".md",
                               mime="text/markdown", key="report_gallery_download_md")
            st.download_button(tr('下載 JSON', 'Download JSON'), json.dumps(export, ensure_ascii=False, indent=2).encode("utf-8"),
                               file_name=stem + ".json", mime="application/json", key="report_gallery_download_json")
        st.caption(tr('下載目前保存的正文；JSON 同時包含原稿、來源快照與歷史版本。', 'Download the currently saved text. JSON also includes the original draft, source snapshots and version history.'))


def render_report_gallery(*, render_origin=None, render_tools=None):
    st.subheader(tr('已保存研報', 'Saved reports') if render_tools else tr('報告展示', 'Report gallery'))
    st.caption(tr('所有已保存報告會自動出現在這裡；閱讀、搜尋與下載不會呼叫 AI。', 'All saved reports appear here. Reading, searching and downloading use no AI calls.'))
    st.session_state.setdefault("report_gallery_page", 0)
    st.session_state.setdefault("report_gallery_active_query", "")
    flash = st.session_state.pop("report_gallery_flash", None)
    if flash:
        getattr(st, flash[0])(flash[1])
    if not (render_tools and st.session_state.get("report_gallery_selected")):
        with st.container(horizontal=True):
            st.button(tr('生成新報告', 'Generate new report'), key="report_gallery_new", on_click=_navigate_editor, kwargs={"generate": True})
            st.button(tr('匯入已有報告', 'Import existing report'), key="report_gallery_import", on_click=_navigate_editor)
    _delete_confirmation()
    try:
        with ResearchStore() as store:
            selected = st.session_state.get("report_gallery_selected")
            if selected:
                report = store.get_report(selected)
                if report is not None:
                    _details(store, report, render_origin, render_tools)
                    if render_tools:
                        return
                else:
                    _close_report()
                    st.info(tr('這份報告已不在本機報告庫，可從下方選擇其他報告。', 'This report is no longer in the local library. Select another report below.'))
            with st.container(key="report_gallery_search_form", border=True):
                st.text_input(tr('搜尋報告標題、主題或正文', 'Search report titles, topics or text'), key="report_gallery_query", placeholder=tr('例如：AI 資本開支', 'e.g. AI capital expenditure'), persist_state="session")
                st.button(tr('搜尋報告', 'Search reports'), key="report_gallery_search_submit", on_click=_apply_search)
            page_size = st.selectbox(tr('每頁報告數', 'Reports per page'), [6, 12], index=1, key="report_gallery_page_size", on_change=_reset_page, persist_state="session")
            page = st.session_state["report_gallery_page"]
            query = st.session_state["report_gallery_active_query"]
            result = store.search_reports(query=query, limit=page_size, offset=page * page_size)
            pages = max(1, (result["total"] + page_size - 1) // page_size)
            if page >= pages:
                page = pages - 1
                st.session_state["report_gallery_page"] = page
                result = store.search_reports(query=query, limit=page_size, offset=page * page_size)
            nav = st.columns([1, 3, 1], vertical_alignment="bottom")
            nav[0].button(tr('上一頁報告', 'Previous report page'), key="report_gallery_previous", disabled=page == 0, on_click=_move_page, args=(-1,))
            nav[1].caption(tr('共 {0} 份報告 · 第 {1}／{2} 頁 · 按最近更新排序', '{0} reports · Page {1} of {2} · Recently updated first').format(result['total'], page + 1, pages))
            nav[2].button(tr('下一頁報告', 'Next report page'), key="report_gallery_next", disabled=page + 1 >= pages, on_click=_move_page, args=(1,))
            reports = result["items"]
            if not reports:
                st.info(tr('沒有符合搜尋條件的報告。', 'No reports match your search.') if query else tr('尚未保存報告。可使用上方按鈕生成新報告或匯入已有報告。', 'No saved reports yet. Generate a new report or import an existing one above.'))
                return
            identifiers = [report["id"] for report in reports]
            with st.container(horizontal=True):
                st.button(tr('選取本頁全部', 'Select all on this page'), key="report_gallery_select_all", on_click=_select_page, args=(identifiers, True))
                st.button(tr('清除本頁選取', 'Clear selection on this page'), key="report_gallery_clear_selection", on_click=_select_page, args=(identifiers, False))
            for offset in range(0, len(reports), 3):
                columns = st.columns(3)
                for column, report in zip(columns, reports[offset:offset + 3]):
                    identifier = report["id"]
                    with column.container(border=True, height="stretch"):
                        st.caption(f"{_report_type(report)} · v{report['version']}")
                        st.markdown("**" + report["title"] + "**")
                        st.caption(tr('更新 {0} · 資料截至 {1}', 'Updated {0} · Data as of {1}').format(_display_time(report.get('updated_at')), report.get('as_of') or tr('未提供', 'Unavailable')))
                        st.write(_excerpt(report.get("body")) or tr('報告正文尚未填寫。', 'Report body is empty.'))
                        st.space("stretch")
                        st.checkbox(tr('選取此報告', 'Select report'), key="report_gallery_check_" + identifier, persist_state="session")
                        with st.container(horizontal=True):
                            st.button(tr('閱讀', 'Read'), key="report_gallery_read_" + identifier, on_click=show_report, args=(identifier,))
                            st.button(tr('編輯', 'Edit'), key="report_gallery_edit_" + identifier, on_click=_navigate_editor, args=(identifier,))
                            st.button(tr('刪除', 'Delete'), key="report_gallery_delete_" + identifier, on_click=_stage_delete, args=([report],))
            chosen = [report for report in reports if st.session_state.get("report_gallery_check_" + report["id"], False)]
            st.button(tr('刪除選取報告（{0} 份）', 'Delete selected reports ({0})').format(len(chosen)), key="report_gallery_delete_selected", disabled=not chosen,
                      on_click=_stage_delete, args=(chosen,))
    except ResearchStoreError:
        st.warning(tr('暫時無法讀取本機報告庫，請稍後重試；現有報告沒有被修改。', 'The local report library is temporarily unavailable. Try again later. Existing reports are intact.'))
