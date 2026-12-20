"""Local news processing status, tracked companies and source-linked event versions."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import streamlit as st

from .chat_ui import _api, tr

ENDPOINT = "/api/v1/research/daily-news"
PAGE_SIZE = 8
HK = timezone(timedelta(hours=8))


def _hk(stamp):
    if not stamp:
        return "—"
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(HK).strftime("%Y-%m-%d %H:%M")


def _weights(symbols):
    from . import daily_news_exposure

    info = daily_news_exposure.settings_weights()
    if not symbols and info.get("status") == "missing_weights":
        return
    with st.expander(tr("組合比重（選填）", "Portfolio weights (optional)")):
        st.caption(tr("如要查詢事件涉及多少持倉，請填寫每項多頭持倉佔整個組合的百分比。總和以外的餘額視為現金。",
                      "To measure exposure to an event, enter each long holding as a percentage of the total portfolio. The remainder is treated as cash."))
        if info.get("status") == "holdings_changed":
            st.info(tr("持倉名單已變更，請重新核對比重。", "Holdings have changed. Review the weights before using them."))
        if info.get("status") == "available":
            st.caption(tr("比重更新時間", "Weights updated") + " " + _hk(info.get("saved_at"))
                       + " · " + tr("現金", "Cash") + f" {info['cash_percent']:g}%")
        if symbols:
            rows = [{"symbol": code, "percent": info["weights"].get(code)} for code in sorted(symbols)]
            with st.form("daily_news_weights"):
                edited = st.data_editor(rows, disabled=["symbol"], hide_index=True, key=f"daily_weights_{info['revision']}",
                    column_config={"symbol": st.column_config.TextColumn(tr("股票代號", "Ticker")),
                                   "percent": st.column_config.NumberColumn(tr("佔組合百分比", "Portfolio weight (%)"),
                                                                           min_value=0., max_value=100., step=0.0001)},
                    alt=tr("各持倉的組合比重", "Portfolio weight of each holding"))
                save = st.form_submit_button(tr("儲存比重", "Save weights"))
            if save:
                daily_news_exposure.save_weights({item["symbol"]: item["percent"] for item in edited},
                                                 expected_revision=info["revision"])
                st.rerun()
        if info.get("status") in ("available", "holdings_changed") and st.button(tr("停用這組比重", "Stop using these weights")):
            daily_news_exposure.save_weights(None, expected_revision=info["revision"])
            st.rerun()


def _company_lists():
    from .daily_news_retrieval import save_symbols, settings_symbols, tracked_symbols

    saved = settings_symbols()
    with st.expander(tr("持倉及自選股", "Holdings and watchlist")):
        st.caption(tr("輸入股票代號，用空格或逗號分隔。只在本機保存代號。已儲存搜尋中的股票也會納入追蹤。",
                      "Separate tickers with spaces or commas. Tickers are saved locally. Tickers in saved searches are also tracked."))
        st.session_state.setdefault("daily_news_symbols_loaded", saved)
        with st.form("daily_news_symbols"):
            holdings = st.text_input(tr("持倉代號", "Holdings tickers"), value=", ".join(sorted(saved["holdings"])),
                                     key="daily_news_holdings")
            watchlist = st.text_input(tr("自選股代號", "Watchlist tickers"), value=", ".join(sorted(saved["watchlist"])),
                                      key="daily_news_watchlist")
            submit = st.form_submit_button(tr("儲存代號", "Save tickers"))
        if submit:
            try:
                save_symbols(holdings, watchlist, expected=st.session_state["daily_news_symbols_loaded"])
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["daily_news_symbols_loaded"] = settings_symbols()
                st.success(tr("已儲存追蹤代號。", "Tracked tickers saved."))
        if settings_symbols() != st.session_state["daily_news_symbols_loaded"]:
            def reload_symbols():
                latest = settings_symbols()
                st.session_state.update(daily_news_holdings=", ".join(sorted(latest["holdings"])),
                                        daily_news_watchlist=", ".join(sorted(latest["watchlist"])),
                                        daily_news_symbols_loaded=latest)
            st.button(tr("重新載入最新名單", "Reload the latest lists"), on_click=reload_symbols)
        tracked = set().union(*tracked_symbols().values())
        if tracked:
            st.caption(tr("正在追蹤", "Tracked") + " · " + ", ".join(sorted(tracked)))
    _weights(settings_symbols()["holdings"])


def _show_source(row, expanded, as_of):
    title = row["title"]
    with st.expander(f"{row['publisher']} · {title}", expanded=expanded, key="daily_article_" + row["version_id"]):
        st.caption(tr("發布", "Published") + " " + _hk(row.get("published_at"))
                   + " · " + tr("本機收到", "First available") + " " + _hk(row.get("available_at"))
                   + " · " + tr("整理完成", "Processed") + " " + _hk(row.get("processed_at")))
        scope = {"title_only": tr("僅有標題", "Headline only"),
                 "summary": tr("來源摘要", "Source summary"), "source_summary": tr("來源摘要", "Source summary"),
                 "filing_notice": tr("公告索引", "Filing index"), "metadata_only": tr("公告索引", "Filing index"),
                 "issuer_pdf_excerpt": tr("公司公告 PDF 摘錄", "Issuer PDF excerpt")}
        if row.get("event_type") == "analyst_target":
            st.caption(tr("分析師目標價變動", "Analyst price target change"))
        if row.get("content_scope") in scope:
            st.caption(scope[row["content_scope"]])
        if row.get("excerpt") and not any(fact.get("quote") == row["excerpt"] for fact in row.get("facts") or []):
            st.text(row["excerpt"])
        facts = [f for f in row.get("facts") or [] if f.get("quote")]
        if facts:
            fact_index = st.selectbox(tr("可核對的原句", "Source passages"), list(range(len(facts))),
                                      format_func=lambda i: facts[i]["quote"][:100], key="daily_fact_" + row["version_id"])
            fact = facts[fact_index]
            if change := fact.get("guidance_change"):
                st.caption(tr("原指引", "Previous guidance") + f" {change['previous']} · "
                           + tr("新指引", "Revised guidance") + f" {change['new']} · {change['unit']}")
            st.text(fact["quote"])
            if st.checkbox(tr("展開本機原文前後段", "Show surrounding archived text"), key="daily_context_" + row["version_id"]):
                from .daily_news_events import read_source_version
                clip = read_source_version(row["version_id"], as_of, field=fact["field"],
                                           offset=max(0, fact["offset"] - 300), length=len(fact["quote"]) + 600)
                if clip:
                    st.text(clip["text"])
        url = row.get("url") or ""
        if urlsplit(url).scheme in ("https", "http") and urlsplit(url).hostname:
            st.link_button(tr("查看原始來源", "Open original source") + " · " + (row.get("publisher") or title),
                           url, key="daily_link_" + row["version_id"])


def _quality_panel():
    from .evidence_quality import snapshot
    if not st.toggle(tr("檢查各來源的內容與漏收日期", "Check source coverage and unobserved days"),
                     key="winter_daily_coverage"):
        return
    audit = snapshot()
    if not audit["sources"]:
        st.warning(tr("暫時未有可核對的收集紀錄。", "No collection receipts available."))
        return
    names = {"overdue":("本輪尚未檢查","Overdue"),"failed":("失敗","Failed"),
             "unseen":("未檢查","No receipt"),"partial":("部分或受限","Partial or capped"),
             "mixed":("部分只有通知","Mixed coverage"),"empty":("沒有新項目","No new items"),
             "notice_only":("只有通知","Notices only"),"text":("有可用文字","Text available")}
    rows = [{tr("來源","Source"):r["id"], tr("狀態","State"):tr(*names[r["state"]]),
             tr("有紀錄日／已過日","Checked / elapsed days"):f"{r['checked_windows']} / {r['finished_windows']}",
             tr("最近檢查","Last check"):_hk(r["checked"]),
             tr("最近有文字","Last usable text"):_hk(r["last_text"]),
             tr("文字／選取","Text / selected"):f"{r['usable']} / {r['selected']}",
             tr("缺紀錄日期","Unobserved dates"):", ".join(r["unobserved_days"]) or "—"}
            for r in sorted(audit["sources"], key=lambda r:r["state"] in {"text","empty"})]
    if audit["finished_windows"]:
        st.caption(tr("已結束的來源日中有收集紀錄的比例（包括失敗）", "Daily checks recorded, including failed attempts")
                   + f"  {audit['checked_windows']} / {audit['finished_windows']}  ·  {audit['receipt_rate_pct']}%")
    st.caption(tr("香港時間每日 08:00 起算。文字可為摘要或節錄。缺紀錄只計近 30 天首次觀察後已結束的日期，無法證明當日一定漏收。",
                  "Windows begin at 08:00 Hong Kong time. Text may be partial. Missing receipts count completed days after first observation within 30 days."))
    st.dataframe(rows, hide_index=True, width="stretch",alt=tr("來源覆蓋與記錄日期","Coverage by publisher"))


def show_daily_events():
    from .daily_news_events import iter_event_versions

    state = _api(ENDPOINT)
    progress = state.get("processing") or {}
    st.subheader(tr("每日新聞事件", "Daily news events"), anchor=False)
    hour = state["daily_hour_hk"]
    st.caption(tr(f"每日 {hour:02d}:00（香港時間）收集。Winter 運行時會補做錯過的工作，按規則分批摘錄新聞原文，無需模型費用。",
                  f"Collects daily at {hour:02d}:00 Hong Kong time. While running, Winter catches up and indexes source passages in batches without model charges."))
    with st.container(horizontal=True):
        if st.button(tr("暫停每日整理", "Pause daily processing") if state["enabled"]
                     else tr("啟用每日整理", "Enable daily processing"), key="daily_news_toggle"):
            _api(ENDPOINT, {"enabled": not state["enabled"]})
            st.rerun()
        st.button(tr("更新狀態", "Refresh status"), key="daily_news_refresh")
    latest = progress.get("last_processed_at")
    if not state["enabled"]:
        st.info(tr("每日整理已暫停。", "Daily processing is paused."))
    elif state.get("worker_online") is False:
        st.warning(tr("已啟用，正在等候 Winter 的背景服務。", "Enabled and waiting for the Winter background worker."))
    if error := state.get("last_error") or state.get("collection_error"):
        st.warning(tr("這批工作會重試", "This batch will be retried") + " · " + str(error))
    st.write(tr("上次收集", "Last collection") + " " + _hk(state.get("last_collection_at"))
             + " · " + tr("上次整理完成", "Last processed") + " " + _hk(latest))
    st.caption(tr("已完成來源版本", "Processed source versions") + f" {progress.get('completed_versions', 0)}"
               + " · " + tr("待處理", "Pending") + f" {progress.get('pending_versions', 0)}")
    if available := progress.get("latest_available_at"):
        st.caption(tr("已整理來源中最新的收錄時間", "Newest source observation among processed items") + " " + _hk(available))
    coverage = state.get("collection") or {}
    if coverage.get("unavailable") or coverage.get("partial"):
        st.caption(tr("上輪來源收集", "Last collection") + " · "
                   + tr("不可用", "Unavailable") + f" {coverage.get('unavailable', 0)} · "
                   + tr("部分完成", "Partial") + f" {coverage.get('partial', 0)}")
    _quality_panel()
    _company_lists()
    symbol = st.text_input(tr("按股票代號篩選事件", "Filter events by ticker"), key="daily_news_event_symbol").strip().upper()
    if symbol != st.session_state.get("daily_news_filters"):
        st.session_state.update(daily_news_filters=symbol, daily_news_offset=0)
    offset = st.session_state["daily_news_offset"]
    as_of = datetime.now(timezone.utc).isoformat()
    rows = list(iter_event_versions(as_of, symbols=(symbol,) if symbol else (), distinct_events=True,
                                    limit=PAGE_SIZE + 1, offset=offset))
    if not rows:
        st.info(tr("這個範圍暫無已整理事件。", "No processed events match this selection."))
    if rows:
        choices = {}
        for row in rows[:PAGE_SIZE]:
            title = row["title"]
            tickers = ", ".join(row["symbols"])
            choices[row["event_id"]] = f"{tickers} · {title}" if tickers and not title.startswith(tickers + " · ") else title
        selected = st.selectbox(tr("選擇事件", "Select an event"), list(choices), format_func=choices.get)
        history = st.checkbox(tr("包括這件事的舊版本", "Include earlier versions of this event"),
                              key="daily_news_event_history")
        if st.session_state.get("daily_news_source_filter") != (selected, history):
            st.session_state.update(daily_news_source_filter=(selected, history), daily_news_source_page=0)
        source_page = st.session_state.daily_news_source_page
        sources = list(iter_event_versions(as_of, event_id=selected, latest_only=not history,
                                           limit=PAGE_SIZE + 1, offset=source_page * PAGE_SIZE))
        for index, source in enumerate(sources[:PAGE_SIZE]):
            _show_source(source, expanded=index == 0, as_of=as_of)
        if source_page or len(sources) > PAGE_SIZE:
            with st.container(horizontal=True):
                if st.button(tr("上一組來源", "Previous sources"), disabled=not source_page):
                    st.session_state.daily_news_source_page -= 1
                    st.rerun()
                if st.button(tr("下一組來源", "Next sources"), disabled=len(sources) <= PAGE_SIZE):
                    st.session_state.daily_news_source_page += 1
                    st.rerun()
    if offset or len(rows) > PAGE_SIZE:
        with st.container(horizontal=True):
            if st.button(tr("上一頁", "Previous page"), disabled=not offset, key="daily_news_previous"):
                st.session_state["daily_news_offset"] = max(0, offset - PAGE_SIZE)
                st.rerun()
            if st.button(tr("下一頁", "Next page"), disabled=len(rows) <= PAGE_SIZE, key="daily_news_next"):
                st.session_state["daily_news_offset"] = offset + PAGE_SIZE
                st.rerun()
