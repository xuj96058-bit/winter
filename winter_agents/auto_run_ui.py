"""Unified paper automation with read-only access to past signal research."""

import streamlit as st

from early_winter.workbench.navigation import AUTO_RUN, navigate_main
from . import auto_launch, auto_launch_ui, ceo_links, chat_ui
from .chat_ui import tr
from .vibe_daily_ui import _stamp
from .news_signal_replay_ui import sector_evidence

API = "/api/v1/auto-run"
_STATES = {
    "manual": ("手動模式", "Manual mode"), "queued": ("已排隊", "Queued"),
    "running": ("處理中", "Running"), "completed": ("已完成", "Completed"),
    "partial": ("部分完成", "Partially completed"), "failed": ("上次未完成", "Failed"),
    "empty": ("沒有合資格新資料", "No eligible items"), "missing": ("缺少資料", "Missing"),
    "invalid": ("資料未通過核對", "Validation failed"),
    "idle": ("等待排程", "Waiting for schedule"), "ready": ("就緒", "Ready"),
    "ok": ("正常", "Available"), "updated": ("已更新", "Updated"),
    "cached": ("使用已保存資料", "Cached"), "stale": ("資料過期", "Stale"),
    "unavailable": ("未能取得", "Unavailable"), "not_configured": ("尚未設定", "Not configured"),
    "not_due": ("未到更新時間", "Not due"), "skipped": ("略過", "Skipped"),
    "scheduled_separately": ("沿用來源排程", "Separate collection interval"),
    "reference_only": ("官方數據系列", "Official reference series"),
    "disabled": ("已停用", "Disabled"), "error": ("出錯", "Error"),
    "market": ("更新行情和交易日曆", "Updating prices and exchange calendar"),
    "channels": ("收集新聞", "Collecting news"), "analysis": ("新聞分析", "News analysis"),
    "strategy": ("核對策略信號", "Verifying strategy signals"),
    "sector": ("每週板塊分析", "Weekly sector review"),
    "risk": ("計算倉位及退出價位", "Sizing positions and exits"),
    "execution": ("保存擬單", "Saving proposed orders"),
}
_ROUTES = {
    "verify_increase": ("核實增長", "Verify increase"), "verify_decrease": ("核實下降", "Verify decrease"),
    "request_evidence": ("需要補證", "Request evidence"), "monitor": ("繼續觀察", "Monitor"),
}


def _label(key):
    return tr(*_STATES[key]) if key in _STATES else str(key or "—")


def _unavailable(exc):
    st.error(tr("過往新聞擬單暫時無法讀取。",
                "Past news proposals could not be read."))
    st.caption(str(exc))


def launch_control():
    st.button(tr("前往一鍵啟動", "Open start controls"), icon=":material/play_arrow:",
              key="winter_auto_launcher", width="stretch", on_click=navigate_main, args=(AUTO_RUN,))


def managed_control_link(key):
    st.caption(tr("舊版新聞擬單排程仍在運行，可到自動運行頁停用。", "A legacy proposal schedule is running. You can disable it on the automation page."))
    st.button(tr("查看自動運行設定", "Open automatic mode"), key=key,
              on_click=navigate_main, args=(AUTO_RUN,), icon=":material/autoplay:")


def _market(data):
    st.subheader(tr("行情與交易日曆", "Prices and exchange calendar"), anchor=False)
    market = data.get("market") or {}
    if not market:
        st.caption(tr("尚未有本輪行情紀錄。", "No market update has been recorded for this cycle yet."))
        return
    st.markdown(tr("預期交易日", "Expected session") + "　**" + str(market.get("expected_session") or "—") +
                "**　 · 　" + tr("日曆涵蓋至", "Calendar through") + "　**" +
                str(market.get("calendar_through") or "—") + "**")
    parts = [_label(market.get("status")), str(market.get("provider") or ""), str(market.get("calendar") or ""),
             ", ".join(market.get("symbols") or [])]
    st.caption(" · ".join(filter(None, parts)))
    if market.get("refresh_error"):
        st.warning(tr("本輪行情更新遇到問題　", "Price update issue  ") + str(market["refresh_error"]))
    if etfs := data.get("sector_market"):
        st.caption(tr("板塊 ETF 行情", "Sector ETF prices") + " · " + _label(etfs.get("status")) + " · " +
                   str(etfs.get("latest_session") or "—"))
        if etfs.get("refresh_error"):
            st.warning(str(etfs["refresh_error"]))
    if extra := data.get("candidate_market"):
        st.caption(tr("按候選標的核對的行情", "Additional candidate price checks") + " · " +
                   " / ".join(f"{ticker} {_label(s.get('status'))}" for ticker, s in extra.items()))


def _channels(data):
    channels = data.get("channels") or {}
    sources = channels.get("sources") or []
    st.subheader(tr("資訊渠道", "Information sources"), anchor=False)
    if not sources:
        st.caption(tr("尚未有本輪來源紀錄。", "No source results have been recorded for this cycle yet."))
        return
    complete = sum((source.get("eligible") or 0) > 0 for source in sources)
    st.caption(tr(f"{len(sources)} 個渠道中，{complete} 個取得合資格資料",
                  f"{complete} of {len(sources)} sources returned eligible items") + "　·　" +
               tr("新增新聞", "Added") + f" {channels.get('added', 0)}　·　" +
               tr("已更新", "Updated") + f" {channels.get('updated', 0)}　·　" +
               tr("重複", "Duplicates") + f" {channels.get('duplicates', 0)}")
    rows = [{tr("來源", "Source"): source.get("name") or source.get("id"),
             tr("狀態", "Status"): _label(source.get("status")),
             tr("可收錄", "Eligible"): source.get("eligible"),
             tr("新增", "Added"): source.get("added"),
             tr("詳情", "Details"): " · ".join(filter(None, (source.get("reason"), source.get("transport_note"))))}
            for source in sources]
    with st.expander(tr("各來源收集結果", "Collection results by source")):
        st.dataframe(rows, hide_index=True, width="stretch",
                     alt=tr("各來源的收集狀態及新增數量", "Collection status and new items by source"))
        series = [source["reference"] for source in sources if source.get("reference")]
        if series:
            st.caption(tr("官方數據系列，未提供公告時間。下表顯示 Winter 實際取得數據的時間。",
                          "Official data series without a release timestamp. Observation time is when Winter retrieved the data."))
            st.dataframe([{tr("系列", "Series"): ref.get("title") or ref.get("series_id"),
                           tr("期間", "Period"): ref.get("period"), tr("數值", "Value"): ref.get("value"),
                           tr("單位", "Unit"): ref.get("unit"), tr("實際收錄時間", "Observation time"): _stamp(ref.get("observed_at"))}
                          for ref in series], hide_index=True, width="stretch",
                         alt=tr("官方數據系列與收錄時間", "Official series and observation times"))
        if other := channels.get("separate_channels"):
            st.caption(tr("獨立設定的渠道", "Channels configured separately") + "　" + " · ".join(other))


def _results(data):
    st.subheader(tr("分析、風控及執行", "Analysis, risk and execution"), anchor=False)
    counts = data.get("counts")
    if counts is not None:
        items = (("events", "新聞事件", "News events"), ("signals", "策略信號", "Signals"),
                 ("blocked", "風控阻擋", "Risk blocks"), ("intents", "執行部擬單", "Proposed orders"))
        for col, (key, zh, en) in zip(st.columns(len(items)), items):
            col.metric(tr(zh, en), counts.get(key, "—"))
        if "no_action" in counts:
            st.caption(tr("觀望事件", "Abstained events") + f"　{counts['no_action']}")
        if counts.get("pending"):
            st.caption(tr("策略已決定，待完成風控計算", "Strategy decided, risk calculation pending") +
                       f"　{counts['pending']}")
    else:
        st.caption(tr("尚未有可顯示的分析結果。", "No analysis results are available yet."))
    analysis = data.get("analysis") or {}
    if analysis:
        st.caption(str(analysis.get("model") or "Winter") + "　·　" +
                   tr("已分析", "Reviewed") + f" {analysis.get('reviewed', 0)}　·　" +
                   tr("超過時限", "Expired") + f" {analysis.get('expired', 0)}　·　" +
                   tr("未完成", "Incomplete") + f" {analysis.get('failed', 0)}")
        if routes := analysis.get("routes"):
            st.caption("　·　".join(tr(*labels) + f" {routes.get(code, 0)}" for code, labels in _ROUTES.items()))
        if analysis.get("already_processed"):
            st.caption(tr("先前已處理的證據版本", "Previously processed evidence versions") +
                       f"　{analysis['already_processed']}")
    with st.container(horizontal=True):
        run_id = data.get("run_id")
        if run_id and st.button(tr("查看本輪逐則判斷", "Read decisions for this cycle"),
                                key="auto_open_decisions", icon=":material/fact_check:"):
            st.session_state.update(workspace="新聞收集部", news_department_section="replay",
                                    auto_requested_news_run=run_id)
            st.query_params["view"] = "news-signal-replay"
            st.rerun()
        if st.button(tr("查看新聞擬單紀錄", "View news order proposals"), key="auto_open_intents", icon=":material/receipt_long:"):
            st.session_state.update(workspace="新聞收集部", news_department_section="intents")
            if run_id:
                st.session_state["auto_requested_execution_run"] = run_id
            st.query_params["view"] = "news-intent-history"
            st.rerun()


def _sector(data):
    st.subheader(tr("每週板塊 ETF", "Weekly sector ETF"), anchor=False)
    result = data.get("sector") or {}
    if not result:
        st.caption(tr("每週五美東時間 16:15 截止收集證據，下一個可交易日開市前評估擬單。",
                      "Evidence closes Friday at 16:15 New York time. Proposals are assessed before the next tradable open."))
        return
    labels = {
        "selected": ("已選定目標", "Target selected"), "hold": ("維持配置", "Keep allocation"),
        "retry": ("等待重試", "Awaiting retry"), "not_due": ("等待下次檢視", "Awaiting review"),
        "already_reviewed": ("本週已檢視", "Already reviewed this week"),
        "waiting": ("等待首個交易日", "Waiting for the first session"), "missed": ("已錯過本週入場時段", "Weekly entry window passed"),
    }
    status = result.get("status")
    title = tr(*labels[status]) if status in labels else _label(status)
    target = result.get("target")
    if target == "CASH":
        target = tr("現金", "Cash")
    st.text(" · ".join(str(x) for x in (title, target) if x))
    if result.get("cutoff"):
        st.caption(tr("新聞截止", "Evidence cutoff") + " · " + _stamp(result["cutoff"]))
    if result.get("reason"):
        reasons = {
            "qwen_maintain_position": ("Qwen 判斷應維持現有配置。", "Qwen recommends keeping the allocation."),
            "insufficient_independent_sources": ("可用的獨立來源少於兩個。", "Fewer than two independent sources were available."),
            "insufficient_direct_sector_evidence": ("直接支持該行業判斷的獨立來源少於兩個。", "Fewer than two independent sources directly support this industry."),
            "insufficient_corroboration": ("支持同一目標的獨立來源少於兩個。", "Fewer than two independent sources support the same target."),
            "conflicting_evidence": ("支持與反對資料未形成明確方向。", "The sources did not establish a clear direction."),
            "first_session_morning": ("首個交易日香港時間 08:00 開始評估擬單。", "Assessment starts at 08:00 Hong Kong time on the first session day."),
            "entry_open_passed": ("本週指定的正常開市時刻已過。", "The designated regular open has already passed."),
        }
        reason = result["reason"]
        st.text(tr(*reasons[reason]) if reason in reasons else reason)
    sector_evidence(result.get("evidence") or [])
    if result.get("risk_decisions"):
        from .news_signal_replay_ui import _code
        st.dataframe([{tr("標的", "Symbol"): r["symbol"], tr("動作", "Action"): _code(r["action"]),
                       tr("風控判斷", "Risk decision"): _code(r["reason"]), tr("擬單編號", "Intent ID"): r.get("intent_id")}
                      for r in result["risk_decisions"]], hide_index=True,
                     alt=tr("板塊擬單的風控判斷與編號", "Sector risk decisions and proposal identifiers"))


def _trading_traces(traces):
    if not traces:
        return
    roles = {"News": tr("新聞收集部", "News Collection"), "A1": tr("投資分析部", "Investment Analysis"),
             "A3": tr("策略開發部", "Strategy Development"), "Risk": tr("風控部", "Risk"),
             "Execution": tr("模擬交易執行部", "Simulated Execution")}
    runs = {row["trace_id"]: row for row in traces}
    def describe(key):
        item = runs[key]
        strategy = tr("新聞策略", "News") if item["strategy"] == "news" else "NDXBots"
        mode = tr("歷史重播", "Historical replay") if item["mode"] == "historical" else tr("每日擬單", "Daily proposals")
        return f"{strategy} · {mode} · {_stamp(item['last_at'])} · {key[-6:]}"
    with st.expander(tr("派工與部門交接紀錄", "Tool routing and department handoffs")):
        key = st.selectbox(tr("選擇運行紀錄", "Select run"), list(runs), format_func=describe, key="local_desk_trace")
        item = runs[key]
        if account := item.get("account"):
            st.caption(f"{account['start']} — {account['end']} · USD")
            capital_col, nav_col, fills_col = st.columns(3)
            capital_col.metric(tr("獨立本金", "Starting capital"), f"${account['initial_cash']:,.2f}")
            nav_col.metric(tr("期末淨值", "Ending equity"), f"${account['ending_equity']:,.2f}",
                           delta=f"{account['return_pct']:+.2f}%")
            fills_col.metric(tr("歷史模擬成交", "Historical fills"), account["fills"])
        st.caption(tr(f"已回覆 {item['responses']} / {item['requests']} 次工具請求，失敗 {item['errors']} 次。",
                      f"{item['responses']} of {item['requests']} tool requests answered, {item['errors']} failed."))
        rows = [{tr("部門", "Department"): roles.get(t["department"], t["department"]),
                 tr("模型", "Model"): t.get("model", "—"),
                 tr("模型選用的工具", "Selected tool"): t.get("selected", "—"),
                 tr("實際操作", "Operation"): t["method"], tr("回覆次數", "Responses"): t["calls"],
                 tr("失敗", "Failures"): t["failed"]} for t in item["tools"]]
        if rows:
            st.dataframe(rows, hide_index=True, alt=tr("部門工具請求的回覆統計", "Department tool receipts"))
        st.caption(key)


def _automation_link():
    with st.container(horizontal=True):
        if st.button(tr("調整每筆限額", "Order limits"), key="auto_edit_limits", icon=":material/tune:"):
            ceo_links._execution("agents")
            st.rerun()
        if st.button(tr("背景研究授權", "Research access"), key="auto_edit_cloud", icon=":material/cloud:"):
            ceo_links.go("cloud")
            st.rerun()
        if st.button(tr("監察與備份", "Manage automation"), key="auto_open_unattended", icon=":material/monitor_heart:"):
            ceo_links.go("automation")
            st.rerun()


def _archive(state):
    if state.get("enabled"):
        st.warning(tr("舊版新聞擬單排程仍在運行，不受上方按鈕控制。", "The legacy proposal schedule is still running separately."))
        if st.button(tr("停用舊擬單排程", "Stop legacy proposals"), key="auto_stop_legacy"):
            chat_ui._api(API, {"enabled": False})
            st.rerun()
    data = state.get("last_cycle") or {}
    if not (data or state.get("local_trading_traces")):
        return
    with st.expander(tr("過往新聞研究與擬單", "Past news research and proposals"), icon=":material/history:"):
        st.caption(tr("歷史資料不計入交易員資產。", "Historical records are excluded from trader equity."))
        st.metric(tr("最後行情交易日", "Last price session"), (data.get("market") or {}).get("latest_session") or "—")
        _results(data)
        _market(data)
        _channels(data)
        _sector(data)
        _trading_traces(state.get("local_trading_traces", []))
        from .sol_news_ui import render as show_news_comparison
        show_news_comparison()


@st.fragment(run_every="30s")
def show_auto_run():
    try:
        auto_launch_ui.show()
    except auto_launch.ERRORS:
        st.error(tr("無法核對交易員名單或授權，請檢查帳本及服務狀態。",
                    "Could not verify traders or approvals. Check ledgers and services."))
    _automation_link()
    try:
        _archive(chat_ui._api(API))
    except (OSError, ValueError) as exc:
        _unavailable(exc)
