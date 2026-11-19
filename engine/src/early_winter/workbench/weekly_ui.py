"""Weekly research publication, revision selection and hand-offs."""
from __future__ import annotations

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
    for unit, label in (("%", "價格週變動（%）"), ("bp", "收益率及信用利差週變動（基點）")):
        rows = df.loc[df["change_unit"].eq(unit)].sort_values("change")
        if not rows.empty:
            st.markdown("**" + label + "**")
            st.bar_chart(rows.set_index("label")[["change"]].rename(columns={"change":label}),
                         horizontal=True, sort=False, height=max(165, 24 * len(rows)), alt=label)
    rows = {r["id"]:r for r in data if r.get("history")}
    if rows:
        key = st.selectbox("歷史走勢", list(rows), format_func=lambda k:rows[k]["label"],
                           key="weekly_history_" + report["id"])
        series = pd.DataFrame(rows[key]["history"]).set_index("date").rename(columns={"value":rows[key]["unit"]})
        st.line_chart(series, alt=rows[key]["label"] + "週末觀測值")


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
    with st.expander("研究問題、同期來源與資料缺口", expanded=report.get("edition_type") == "research",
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
            st.dataframe(sources, hide_index=True, alt="本次研究新增的同期來源",
                         column_config={"原文": st.column_config.LinkColumn(display_text="開啟原文")})
        for finding in investigation.get("findings", []):
            st.markdown("**" + finding["title"] + "**")
            st.write(finding["summary"])
        for gap in investigation.get("gaps", []):
            st.caption(gap)


def _writing_key(provider_id, api_key):
    selected = api_key if provider_id == "openai" else ""
    server = provider_environment_key("openai")
    with st.expander("週報撰稿連線", expanded=not (selected or server)):
        entered = st.text_input("週報用 OpenAI API Key（選填）", type="password", max_chars=4096,
                                key="weekly_openai_key", persist_state="session", help="僅在本頁工作階段使用。背景排程使用伺服器環境設定。").strip()
        if entered:
            st.caption("已選用本頁的 OpenAI 金鑰。")
        elif selected:
            st.caption("已沿用工作台設定的 OpenAI 連線。")
        elif server:
            st.caption("已選用本機環境的 OpenAI 金鑰。")
        else:
            st.caption("在上方填入金鑰即可撰寫研究主文。數據版可直接生成。")
    return entered or selected or server


def _write_week(week_end, api_key, focus, maximum, *, network, report=None):
    try:
        label = "分析封存證據、核對引用並排版…" if report else "收集行情與同期來源、研究本週問題、核對引用並排版…"
        with st.spinner(label):
            updated, ledger = generate_researched_week(
                week_end, api_key=api_key, focus=focus, max_usd=maximum, allow_network=network,
                report=report, archived_only=report is not None)
    except WeeklyResearchError as exc:
        stage = {"research": "來源研究", "writing": "模型撰稿", "credentials": "連線設定"}[exc.stage]
        st.session_state["weekly_warning"] = (
            f"{stage}未完成（{exc.code}）。已開啟最後保存的版本，可查看證據或重新撰稿。")
        _select_edition(exc.report["id"])
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(str(exc) if isinstance(exc, ValueError) else "週報無法保存，請核對本機儲存空間。")
    else:
        st.session_state["weekly_receipt"] = f"研報已保存，本機模型用量估算上限 US${ledger['estimated_upper_usd']:.4f}。"
        _select_edition(updated["id"])


def render_weekly_schedule():
    with st.container(border=True):
        st.subheader("每週自動生成", anchor=False)
        currently = schedule_enabled()
        enabled = st.checkbox("工作台運行時，每週自動保存數據版", value=currently, key="weekly_schedule_enabled")
        if enabled != currently:
            set_schedule(enabled)
        if enabled:
            resume_weekly_schedule()
        st.caption("香港時間週六 08:00 截稿。工作台啟動器在背景檢查；直接使用 Streamlit 啟動時從首次開啟本頁開始檢查。")
        ai_enabled, ai_cap = ai_schedule_settings()
        with st.form("weekly_auto_editor"):
            auto_ai = st.checkbox("數據版完成後，自動研究並撰寫完整週報", value=ai_enabled)
            cost_cap = st.number_input("每週自動模型費用上限（美元）", min_value=0.05, max_value=3.0, value=ai_cap, step=0.05)
            if st.form_submit_button("儲存自動研判設定"):
                set_ai_schedule(auto_ai, cost_cap)
                ai_enabled = auto_ai
                st.success("每週研判設定已儲存。")
        st.caption("兩項排程均啟用時，系統先蒐集同期證據，再以伺服器的 OpenAI 金鑰撰寫主文。每週至多一次自動模型請求。")
        if enabled and ai_enabled and not provider_environment_key("openai"):
            st.warning("排程等待伺服器設定 OPENAI_API_KEY。本頁輸入的金鑰僅用於手動撰稿。")
        job = current_editorial_job()
        if job and job["state"] in {"reserved", "needs_review"}:
            st.warning("本週已預留一次模型請求。系統不會自動重送。可開啟當時的證據版本，核對結果後決定是否手動撰稿。")
            if st.button("開啟排程保存的證據", key="weekly_open_scheduled_evidence"):
                st.session_state["workspace"] = "每週市場研報"
                _select_edition(job["report_id"])
        elif enabled and ai_enabled and job and job["state"] == "research_retry":
            st.caption("本週來源蒐集曾中斷。排程會再嘗試，目前尚未提交模型請求。")


def render_weekly(provider_id, model, api_key, ready):
    from .weekly_bridge import open_weekly_chat, open_weekly_opportunities

    resume_weekly_schedule()
    toolbar = st.container(horizontal=True, vertical_alignment="center")
    with toolbar.popover("生成市場週報", icon=":material/edit_document:"):
        writing_key = _writing_key(provider_id, api_key)
        latest = closed_friday()
        with st.form("weekly_collect_form", enter_to_submit=False):
            day = st.date_input("研究週末（週五）", value=latest, min_value=date.min, max_value=latest)
            question = st.text_input("本週研究問題（選填）", max_chars=320, help="留空時，由研究流程從本週證據選題。")
            network = st.checkbox("連線蒐集公開行情及同期資料", value=True)
            cap = st.number_input("單篇模型費用上限（美元）", min_value=0.05, max_value=3.0, value=0.8, step=0.05)
            st.caption("完整研報使用 OpenAI gpt-6.1-sol，每次最多一個模型請求。數據版、研究證據及完成的文章均可按版本查閱。")
            with st.container(horizontal=True):
                researched = st.form_submit_button("生成完整研究週報", type="primary", disabled=not writing_key)
                collect = st.form_submit_button("只生成數據版")
        if researched:
            _write_week(day.isoformat(), writing_key, question, cap, network=network)
        if collect:
            try:
                with st.spinner("核對收市數據、比較跨市場變化及整理同期消息…"):
                    report = generate_week(day.isoformat(), allow_network=network)
                _select_edition(report["id"])
            except (ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc) if isinstance(exc, ValueError) else "週報無法保存，請核對本機儲存空間。")
    summaries = list_reports(limit=100)
    if not summaries:
        st.info("選擇一個已結束的星期，生成第一份跨市場週報。")
        return
    choices = {r["id"]:r for r in summaries}
    next_id = st.session_state.pop("weekly_next_edition", None)
    retained = next_id or st.session_state.get("weekly_saved_edition")
    if retained and retained not in choices:
        older = load_report(retained)
        if older:
            choices[retained] = older
        elif next_id:
            st.warning("連結指定的週報版本已無法讀取。")
    if next_id in choices:
        st.session_state["weekly_saved_edition"] = next_id
    if st.session_state.get("weekly_saved_edition") not in choices:
        st.session_state["weekly_saved_edition"] = summaries[0]["id"]
    with toolbar.popover("歷史週報與版本", icon=":material/history:"):
        identifier = st.selectbox("已保存週報與版本", list(choices), key="weekly_saved_edition", persist_state="session",
                                  format_func=lambda k:f"{choices[k]['week_end']} · {choices[k]['title']} · {k[-5:]}")
    report = load_report(identifier)
    if not report:
        return
    edition = {"analyst": "AI 研報", "edited": "編輯研究版", "research": "研究證據版"}.get(report.get("edition_type"), "數據版")
    st.caption(f"{edition} · 市場週末 {report['week_end']} · 保存版本 {identifier[-8:]}")
    st.subheader(report["title"], anchor=False)
    article_format = is_weekly_article(report)
    export_name = f"Earlywinter-{report['week_end']}-{identifier[-8:]}"
    with st.container(horizontal=True):
        def open_commander():
            st.session_state.update(workspace="Agent 對話", agent_conversation_mode="A5",
                                    winter_requested_edition=identifier)
        st.button("交給 A5 研究", icon=":material/account_tree:", on_click=open_commander)
        st.button("在 Agent 對話追問", type="primary", icon=":material/forum:", on_click=open_weekly_chat, args=(identifier,))
        st.button("到板塊機會核查", on_click=open_weekly_opportunities, args=(identifier,))
    with toolbar.popover("匯出本期", icon=":material/download:"):
        st.download_button("下載研報", report["markdown"], export_name + ".md", "text/markdown")
        st.download_button("下載圖文版", lambda: weekly_html(report), export_name + ".html", "text/html")
        from .weekly_pdf import weekly_pdf
        st.download_button("下載 PDF", lambda: weekly_pdf(report), export_name + ".pdf", "application/pdf")
        st.download_button("下載證據快照", json.dumps(report, ensure_ascii=False, indent=2),
                           export_name + ".json", "application/json")
    with st.expander("沿用這一版證據撰寫主文或專題"):
        focus = st.text_input("專題問題（留空由 AI 從全週證據自主選題）", max_chars=320)
        maximum = st.number_input("封存版撰稿費用上限（美元）", min_value=0.05, max_value=3.0, value=0.8, step=0.05)
        if st.button("根據封存證據撰稿", disabled=not writing_key):
            _write_week(report["week_end"], writing_key, focus, maximum, network=False, report=report)
    if receipt := st.session_state.pop("weekly_receipt", None):
        st.success(receipt)
    if warning := st.session_state.pop("weekly_warning", None):
        st.warning(warning)
    _show_investigation(report)
    body, chart = st.container(border=True, key="ew-reading-desk").tabs(["研究正文", "市場圖表"])
    with body:
        if article_format:
            _show_edited(report)
        else:
            st.markdown(report["markdown"].removeprefix("# " + report["title"] + "\n"))
        if report.get("weekly_editorial", {}).get("omitted_unverified_numeric_sentences", 0):
            st.caption("正文已按所引資料核對量化敘述，未能重算的個別句子已省略。可下載證據快照核對。")
    with chart:
        _show_charts(report)

