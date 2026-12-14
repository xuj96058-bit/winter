"""Desktop control for the local news-to-intent scheduler."""
from datetime import datetime, timezone

import streamlit as st

from early_winter.workbench.navigation import AUTO_RUN, navigate_main
from . import chat_ui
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
    "channels": ("收集新聞", "Collecting news"), "analysis": ("本機模型分析", "Local model analysis"),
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
    st.error(tr("無法取得 Winter 自動運行服務。請確認本機 Winter 已開啟。",
                "The automatic-mode service could not be reached. Check that Winter is running locally."))
    st.caption(str(exc))


def launch_control():
    if st.button(tr("啟用每日自動研究", "Enable daily automated research"), icon=":material/autoplay:",
                 key="winter_auto_launcher", width="stretch",
                 help=tr("從手動模式啟用時會先排入一輪行情更新、新聞分析及擬單研究，然後開啟運行狀態。",
                         "Switching from manual queues a cycle of market updates, news analysis and proposal research, then opens the status view.")):
        try:
            chat_ui._api(API, {"enabled": True})
        except (OSError, ValueError) as exc:
            _unavailable(exc)
            return
        navigate_main(AUTO_RUN)
        st.rerun()


def managed_control_link(key):
    st.caption(tr("每日收集與分析由 Winter 的自動運行模式管理。", "Winter automatic mode manages daily collection and analysis."))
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
        st.caption(str(analysis.get("model") or "Qwen") + "　·　" +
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
    with st.expander(tr("本地模型與部門交接紀錄", "Local model and department handoffs")):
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


def _late(value):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(value)).total_seconds() > 1200
    except (TypeError, ValueError, OverflowError):
        return False


def _automation_link():
    if st.button(tr("無人值守管理", "Manage automation"), key="auto_open_unattended",
                 icon=":material/monitor_heart:", help=tr("前往模擬執行部的運行狀態", "Open health in paper execution")):
        st.session_state.update(sim_venue="realtime", sim_unattended_control=True)
        st.session_state.pop("auto-section", None)
        navigate_main("模擬執行部")
        st.rerun()


def _overview(state, data, cycle, active):
    enabled = state["enabled"]
    mode = tr("自動模式已啟用", "Automatic mode enabled") if enabled else tr("手動模式", "Manual mode")
    color = "blue" if enabled else "gray"
    hour = state.get("daily_hour_hk", 8)
    st.markdown(f"**{tr('每日研究', 'Daily research')}**　:{color}-badge[{mode}]")
    status, schedule, prices = st.columns([1, 1.35, 1])
    status.metric(tr("運行狀態", "Cycle status"), _label(state["state"]) if enabled else tr("待命", "Standby"))
    if not enabled:
        next_run = tr("未排程", "Unscheduled")
    elif state["state"] == "running":
        next_run = tr("本輪結束後更新", "After this run")
    else:
        next_run = _stamp(state.get("next_due_at")).removesuffix(" HKT")
    schedule.metric(tr("下次執行（香港）", "Next run (HK)"), next_run)
    market = data.get("market") or {}
    latest = market.get("latest_session")
    previous = (cycle.get("market") or {}).get("latest_session")
    label = (tr("上輪行情交易日", "Previous price session") if previous and not latest else
             tr("最新行情交易日", "Latest price session"))
    prices.metric(label, latest or previous or "—")
    details = []
    if stage := state.get("current_stage"):
        details.append(_label(stage))
    details.append(tr("最近心跳", "Last heartbeat") + " · " + _stamp(state.get("heartbeat_at")))
    if cycle.get("finished_at"):
        details.append(tr("上次完成", "Last finished") + " · " + _stamp(cycle["finished_at"]))
    st.caption("　 /　".join(details))
    if state.get("last_error"):
        st.warning(str(state["last_error"]))
    elif state["state"] == "partial":
        st.warning(tr("上輪只完成部分研究，請查看行情、來源及分析結果。",
                      "The last cycle was incomplete. Check prices, sources and analysis results."))
    if enabled and state["state"] == "running":
        if not state.get("heartbeat_at") or _late(state["heartbeat_at"]):
            st.warning(tr("缺少最近 20 分鐘的研究心跳，請檢查無人值守管理。",
                          "No research heartbeat in the last 20 minutes. Check automation health."))
    elif enabled and _late(state.get("next_due_at")):
        st.warning(tr("研究已逾期超過 20 分鐘，請檢查無人值守管理。",
                      "Research is over 20 minutes late. Check automation health."))
    with st.container(horizontal=True):
        if st.button(tr("切換至手動模式", "Switch to manual mode") if enabled else
                     tr("啟用自動運行", "Enable automatic mode"), key="auto_change_mode", icon=":material/power_settings_new:",
                     type="secondary" if enabled else "primary"):
            chat_ui._api(API, {"enabled": not enabled})
            st.rerun()
        if st.button(tr("立即執行一輪", "Run a cycle now"), key="auto_run_cycle", disabled=not enabled or active,
                     icon=":material/play_arrow:", type="primary" if enabled else "secondary"):
            chat_ui._api(API + "/run", {})
            st.rerun()
        _automation_link()
    st.caption(tr(f"啟用時會先排入一輪研究。之後只要 Winter 開啟，每日香港時間 {hour:02}:00 更新行情、分析新聞及評估擬單。下次啟動會保留設定。",
                  f"Enabling queues one cycle. While Winter is running, it then reviews prices, news and proposals daily at {hour:02}:00 Hong Kong time. The mode persists across restarts."))
    st.caption(tr("到「模擬執行部 → 無人值守管理」查看監察告警、備份及帳本，另行管理背景研究和模擬成交授權。",
                  "Open Paper execution → Manage automation for alerts, backups, ledgers and separate permissions for background research and paper fills."))


@st.fragment(run_every="15s")
def show_auto_run():
    try:
        state = chat_ui._api(API)
    except (OSError, ValueError) as exc:
        _unavailable(exc)
        _automation_link()
        return
    active = state["state"] in ("running", "queued")
    cycle = state.get("last_cycle") or {}
    data = state.get("progress") or ({} if active else cycle)
    try:
        with st.container(border=True, key="winter-auto-schedule"):
            _overview(state, data, cycle, active)
        with st.container(border=True, key="winter-auto-results"):
            _results(data)
            st.caption(tr("每日從公司披露辨識個股機會，每週比較板塊及行業股票 ETF。策略部決定買賣、觀望及止盈。風控經理按波動、資金和同板塊曝險決定股數及止損，執行部保存擬單。",
                          "Daily disclosures generate stock candidates. Weekly research compares sector and industry equity ETFs. Strategy decides whether to enter or exit and sets take-profit. Risk sets size and stop using volatility, funds and related exposure. Execution saves proposals."))
        with st.container(border=True, key="winter-auto-sources"):
            _market(data)
            _channels(data)
        with st.container(border=True, key="winter-auto-sector"):
            _sector(data)
        _trading_traces(state.get("local_trading_traces", []))
        from .sol_news_ui import render as show_news_comparison
        show_news_comparison()
    except (OSError, ValueError) as exc:
        _unavailable(exc)
