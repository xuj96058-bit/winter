"""Weekly research publication, revision selection and hand-offs."""
from __future__ import annotations

from early_winter.workbench.i18n import output_language, tr

import json
import os
import sqlite3
from datetime import date
from threading import Event, Thread

import pandas as pd
import streamlit as st

from ..weekly_archive import archive_path, closed_friday, list_reports, load_report
from ..weekly_article import edited_blocks
from ..weekly_workflow import (WeeklyResearchError, ai_schedule_settings, current_editorial_job, generate_researched_week,
                               generate_week, schedule_enabled, set_ai_schedule, set_schedule, watch_weekly)
from .providers import provider_environment_key
from .weekly_export import is_weekly_article, weekly_html


@st.cache_resource(show_spinner=False)
def _monitor(path):
    stop = Event()
    thread = Thread(target=watch_weekly, args=(stop,), kwargs={"db_path":path},
                    name="earlywinter-weekly", daemon=True)
    thread.start()
    return thread, stop


def resume_weekly_schedule():
    if os.environ.get("EARLY_WINTER_MANAGED_WEEKLY") == "1":
        return
    path = archive_path()
    if schedule_enabled(db_path=path):
        _monitor(str(path))


def _show_charts(report):
    data = report.get("packet", {}).get("observations", [])
    if not data:
        return
    df = pd.DataFrame(data)
    for unit, label in (("%", tr('價格週變動（%）', 'Weekly price change (%)')), ("bp", tr('收益率及信用利差週變動（基點）', 'Weekly change in yields and credit spreads (basis points)'))):
        rows = df.loc[df["change_unit"].eq(unit)].sort_values("change")
        if not rows.empty:
            st.markdown("**" + label + "**")
            st.bar_chart(rows.set_index("label")[["change"]].rename(columns={"change":label}),
                         horizontal=True, sort=False, height=max(165, 24 * len(rows)), alt=label)
    rows = {r["id"]:r for r in data if r.get("history")}
    if rows:
        key = st.selectbox(tr('歷史走勢', 'Historical performance'), list(rows), format_func=lambda k:rows[k]["label"],
                           key="weekly_history_" + report["id"])
        series = pd.DataFrame(rows[key]["history"]).set_index("date").rename(columns={"value":rows[key]["unit"]})
        st.line_chart(series, alt=rows[key]["label"] + tr('週末觀測值', ' week-ending observations'))


def _select_edition(identifier):
    st.session_state["weekly_next_edition"] = identifier
    st.rerun()


def _show_edited(report):
    for kind, value in edited_blocks(report):
        if kind == "text":
            if value != "# " + report["title"]:
                st.markdown(value)
        else:
            series = pd.DataFrame(value["points"]).set_index("label")[["value"]]
            st.bar_chart(series.rename(columns={"value": value["unit"]}), horizontal=True, sort=False,
                         height=max(160, len(series) * 34 + 65), alt=value["title"])


def _show_investigation(report):
    investigation = report.get("investigation")
    if not investigation:
        return
    with st.expander(tr('研究問題、同期來源與資料缺口', 'Research questions, contemporaneous sources and data gaps'), expanded=report.get("edition_type") == "research",
                     on_change="rerun") as panel:
        if not panel.open:
            return
        for question in investigation.get("questions", []):
            st.write(question)
        captured = set(investigation.get("new_source_ids", []))
        sources = [{"機構": row.get("publisher") or row.get("source"), "日期": row.get("published_at", "")[:10],
                    "文件": row.get("title"), "原文": row.get("source_url") or row.get("url")}
                   for row in report.get("evidence", []) if row.get("id") in captured]
        if sources:
            st.dataframe(sources, hide_index=True, alt=tr('本次研究新增的同期來源', 'Contemporaneous sources added in this investigation'),
                         column_config={"原文": st.column_config.LinkColumn(display_text="開啟原文")})
        for finding in investigation.get("findings", []):
            st.markdown("**" + finding["title"] + "**")
            st.write(finding["summary"])
        for gap in investigation.get("gaps", []):
            st.caption(gap)


def _writing_key(provider_id, api_key):
    selected = api_key if provider_id == "openai" else ""
    server = provider_environment_key("openai")
    with st.expander(tr('週報撰稿連線', 'Weekly report writing connection'), expanded=not (selected or server)):
        entered = st.text_input(tr('週報用 OpenAI API Key（選填）', 'OpenAI API key for weekly reports (optional)'), type="password", max_chars=4096,
                                key="weekly_openai_key", persist_state="session", help=tr('僅在本頁工作階段使用。背景排程使用伺服器環境設定。', 'Used for this page session. Scheduled jobs use server settings.')).strip()
        if entered:
            st.caption(tr('已選用本頁的 OpenAI 金鑰。', 'Using the OpenAI key entered on this page.'))
        elif selected:
            st.caption(tr('已沿用工作台設定的 OpenAI 連線。', 'Using the workbench OpenAI connection.'))
        elif server:
            st.caption(tr('已選用本機環境的 OpenAI 金鑰。', "Using the local environment's OpenAI key."))
        else:
            st.caption(tr('在上方填入金鑰即可撰寫研究主文。數據版可直接生成。', 'Enter a key above to draft the research article. You can generate a data edition directly.'))
    return entered or selected or server


def _write_week(week_end, api_key, focus, maximum, *, network, report=None):
    try:
        label = (tr("分析封存證據、核對引用並排版…", "Analyzing archived evidence and checking citations…") if report else
                 tr("收集行情與同期來源、研究本週問題、核對引用並排版…", "Collecting sources, researching the week and checking citations…"))
        with st.spinner(label):
            updated, ledger = generate_researched_week(
                week_end, api_key=api_key, focus=focus, max_usd=maximum, allow_network=network,
                report=report, archived_only=report is not None, output_language=output_language())
    except WeeklyResearchError as exc:
        stage = {"research": tr("來源研究", "Source research"), "writing": tr("模型撰稿", "Article generation"), "credentials": tr("連線設定", "Model connection")}[exc.stage]
        st.session_state["weekly_warning"] = (
            tr(f"{stage}未完成（{exc.code}）。已開啟最後保存的版本，可查看證據或重新撰稿。", f"{stage} could not finish ({exc.code}). The last saved edition is open for review or another draft."))
        _select_edition(exc.report["id"])
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(str(exc) if isinstance(exc, ValueError) else tr('週報無法保存，請核對本機儲存空間。', 'Could not save the weekly report. Check local storage.'))
    else:
        st.session_state["weekly_receipt"] = tr(f"研報已保存，本機模型用量估算上限 US${ledger['estimated_upper_usd']:.4f}。", f"Report saved. Estimated maximum model cost: US${ledger['estimated_upper_usd']:.4f}.")
        _select_edition(updated["id"])


def render_weekly_schedule():
    with st.container(border=True):
        st.subheader(tr('每週自動生成', 'Weekly schedule'), anchor=False)
        currently = schedule_enabled()
        enabled = st.checkbox(tr('工作台運行時，每週自動保存數據版', 'Automatically save a weekly data edition while the workbench is running'), value=currently, key="weekly_schedule_enabled")
        if enabled != currently:
            set_schedule(enabled, output_language=output_language())
        if enabled:
            resume_weekly_schedule()
        st.caption(tr('香港時間週六 08:00 截稿。工作台啟動器在背景檢查；直接使用 Streamlit 啟動時從首次開啟本頁開始檢查。', 'The deadline is Saturday at 08:00 Hong Kong time. The launcher checks in the background. A direct Streamlit launch starts checking when you first open this page.'))
        ai_enabled, ai_cap = ai_schedule_settings()
        with st.form("weekly_auto_editor"):
            st.caption(tr("儲存時，往後的排程週報將使用繁體中文。", "Saving these settings selects English for future scheduled reports."))
            auto_ai = st.checkbox(tr('數據版完成後，自動研究並撰寫完整週報', 'Research and write a full weekly report after the data edition is ready'), value=ai_enabled)
            cost_cap = st.number_input(tr('每週自動模型費用上限（美元）', 'Weekly model spending limit (USD)'), min_value=0.05, max_value=3.0, value=ai_cap, step=0.05)
            if st.form_submit_button(tr('儲存自動研判設定', 'Save weekly research settings')):
                set_ai_schedule(auto_ai, cost_cap, output_language=output_language())
                ai_enabled = auto_ai
                st.success(tr('每週研判設定已儲存。', 'Weekly research settings saved.'))
        st.caption(tr('兩項排程均啟用時，系統先蒐集同期證據，再以伺服器的 OpenAI 金鑰撰寫主文。每週至多一次自動模型請求。', "With both schedules enabled, the system gathers contemporaneous evidence and drafts the report using the server's OpenAI key. At most one automatic model request is made each week."))
        if enabled and ai_enabled and not provider_environment_key("openai"):
            st.warning(tr('排程等待伺服器設定 OPENAI_API_KEY。本頁輸入的金鑰僅用於手動撰稿。', "The schedule is waiting for the server's OPENAI_API_KEY. The key entered on this page is for manual drafting."))
        job = current_editorial_job()
        if job and job["state"] in {"reserved", "needs_review"}:
            st.warning(tr('本週已預留一次模型請求。系統不會自動重送。可開啟當時的證據版本，核對結果後決定是否手動撰稿。', "This week's model request has been reserved. Open the saved evidence to review the result before deciding whether to draft manually."))
            if st.button(tr('開啟排程保存的證據', 'Open scheduled evidence snapshot'), key="weekly_open_scheduled_evidence"):
                st.session_state["workspace"] = "每週市場研報"
                _select_edition(job["report_id"])
        elif enabled and ai_enabled and job and job["state"] == "research_retry":
            st.caption(tr('本週來源蒐集曾中斷。排程會再嘗試，目前尚未提交模型請求。', 'Source collection was interrupted. The scheduler will retry. No model request has been submitted yet.'))


def render_weekly(provider_id, model, api_key, ready):
    from .weekly_bridge import open_weekly_chat, open_weekly_opportunities

    resume_weekly_schedule()
    toolbar = st.container(horizontal=True, vertical_alignment="center")
    with toolbar.popover(tr('生成市場週報', 'Generate weekly market report'), icon=":material/edit_document:"):
        writing_key = _writing_key(provider_id, api_key)
        latest = closed_friday()
        with st.form("weekly_collect_form", enter_to_submit=False):
            day = st.date_input(tr('研究週末（週五）', 'Week ending (Friday)'), value=latest, min_value=date.min, max_value=latest)
            question = st.text_input(tr('本週研究問題（選填）', 'Research question for this week (optional)'), max_chars=320, help=tr('留空時，由研究流程從本週證據選題。', "Leave blank to choose a topic from this week's evidence."))
            network = st.checkbox(tr('連線蒐集公開行情及同期資料', 'Collect public market prices and contemporaneous sources online'), value=True)
            cap = st.number_input(tr('單篇模型費用上限（美元）', 'Model spending limit per report (USD)'), min_value=0.05, max_value=3.0, value=0.8, step=0.05)
            st.caption(tr('完整研報使用 OpenAI gpt-6.1-sol，每次最多一個模型請求。數據版、研究證據及完成的文章均可按版本查閱。', 'Full reports use OpenAI gpt-6.1-sol, with at most one model request per run. Browse saved versions of the data, research evidence and completed articles.'))
            with st.container(horizontal=True):
                researched = st.form_submit_button(tr('生成完整研究週報', 'Generate full weekly report'), type="primary", disabled=not writing_key)
                collect = st.form_submit_button(tr('只生成數據版', 'Generate data edition only'))
        if researched:
            _write_week(day.isoformat(), writing_key, question, cap, network=network)
        if collect:
            try:
                with st.spinner(tr('核對收市數據、比較跨市場變化及整理同期消息…', 'Checking closing prices, comparing markets and collecting news from the week…')):
                    report = generate_week(day.isoformat(), allow_network=network, output_language=output_language())
                _select_edition(report["id"])
            except (ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc) if isinstance(exc, ValueError) else tr('週報無法保存，請核對本機儲存空間。', 'Could not save the weekly report. Check local storage.'))
    summaries = list_reports(limit=100)
    if not summaries:
        st.info(tr('選擇一個已結束的星期，生成第一份跨市場週報。', 'Select a completed week to generate your first cross-market report.'))
        return
    choices = {r["id"]:r for r in summaries}
    next_id = st.session_state.pop("weekly_next_edition", None)
    retained = next_id or st.session_state.get("weekly_saved_edition")
    if retained and retained not in choices:
        older = load_report(retained)
        if older:
            choices[retained] = older
        elif next_id:
            st.warning(tr('連結指定的週報版本已無法讀取。', 'The weekly report version in this link is unavailable.'))
    if next_id in choices:
        st.session_state["weekly_saved_edition"] = next_id
    if st.session_state.get("weekly_saved_edition") not in choices:
        st.session_state["weekly_saved_edition"] = summaries[0]["id"]
    with toolbar.popover(tr('歷史週報與版本', 'Past weekly reports and versions'), icon=":material/history:"):
        identifier = st.selectbox(tr('已保存週報與版本', 'Saved weekly reports and versions'), list(choices), key="weekly_saved_edition", persist_state="session",
                                  format_func=lambda k:f"{choices[k]['week_end']} · {choices[k]['title']} · {k[-5:]}")
    report = load_report(identifier)
    if not report:
        return
    edition = {"analyst": tr("AI 研報", "Analyst edition"), "edited": tr("編輯研究版", "Edited edition"), "research": tr("研究證據版", "Research evidence")}.get(report.get("edition_type"), tr("數據版", "Data edition"))
    st.caption(tr('{0} · 市場週末 {1} · 保存版本 {2}', '{0} · Week ending {1} · Saved version {2}').format(edition, report['week_end'], identifier[-8:]))
    st.subheader(report["title"], anchor=False)
    article_format = is_weekly_article(report)
    export_name = f"Earlywinter-{report['week_end']}-{identifier[-8:]}"
    with st.container(horizontal=True):
        def open_commander():
            st.session_state.update(workspace="Agent 對話", agent_conversation_mode="A5",
                                    winter_requested_edition=identifier)
        st.button(tr('交給助手研究', 'Research with the assistant'), icon=":material/account_tree:", on_click=open_commander)
        st.button(tr('在 Agent 對話追問', 'Follow up in Agent chat'), type="primary", icon=":material/forum:", on_click=open_weekly_chat, args=(identifier,))
        st.button(tr('到「發現機會」核查', 'Check in Discover opportunities'), on_click=open_weekly_opportunities, args=(identifier,))
    with toolbar.popover(tr('匯出本期', 'Export this edition'), icon=":material/download:"):
        st.download_button(tr('下載研報', 'Download report'), report["markdown"], export_name + ".md", "text/markdown")
        st.download_button(tr('下載圖文版', 'Download illustrated edition'), lambda: weekly_html(report), export_name + ".html", "text/html")
        from .weekly_pdf import weekly_pdf
        st.download_button(tr('下載 PDF', 'Download PDF'), lambda: weekly_pdf(report), export_name + ".pdf", "application/pdf")
        st.download_button(tr('下載證據快照', 'Download evidence snapshot'), json.dumps(report, ensure_ascii=False, indent=2),
                           export_name + ".json", "application/json")
    with st.expander(tr('沿用這一版證據撰寫主文或專題', 'Use this evidence to write an article or special report')):
        focus = st.text_input(tr('專題問題（留空由 AI 從全週證據自主選題）', "Research question (leave blank for the AI to choose from the week's evidence)"), max_chars=320)
        maximum = st.number_input(tr('封存版撰稿費用上限（美元）', 'Model spending limit for this edition (USD)'), min_value=0.05, max_value=3.0, value=0.8, step=0.05)
        if st.button(tr('根據封存證據撰稿', 'Write from archived evidence'), disabled=not writing_key):
            _write_week(report["week_end"], writing_key, focus, maximum, network=False, report=report)
    if receipt := st.session_state.pop("weekly_receipt", None):
        st.success(receipt)
    if warning := st.session_state.pop("weekly_warning", None):
        st.warning(warning)
    _show_investigation(report)
    body, chart = st.container(border=True, key="ew-reading-desk").tabs([tr('研究正文', 'Research article'), tr('市場圖表', 'Market charts')])
    with body:
        if article_format:
            _show_edited(report)
        else:
            st.markdown(report["markdown"].removeprefix("# " + report["title"] + "\n"))
        if report.get("weekly_editorial", {}).get("omitted_unverified_numeric_sentences", 0):
            st.caption(tr('正文已按所引資料核對量化敘述，未能重算的個別句子已省略。可下載證據快照核對。', 'Quantitative claims were checked against their cited data. Sentences that could not be reproduced were omitted. Download the evidence snapshot to review the calculations.'))
    with chart:
        _show_charts(report)

