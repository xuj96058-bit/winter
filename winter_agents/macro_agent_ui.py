"""The macro trader's department handoffs and dedicated paper ledger."""
from datetime import datetime, timedelta, timezone
import sqlite3
import zlib

import streamlit as st

from . import execution_status_ui, macro_connection_ui, macro_paper, macro_research, macro_worker
from .chat_ui import tr


_STATES = {
    "waiting_cloud": ("等待雲端研究連線", "Waiting for a cloud research connection"),
    "waiting_news": ("等待本機整理新事件", "Waiting for locally processed news"),
    "waiting_market": ("等待可驗證行情", "Waiting for validated market prices"),
    "waiting_budget": ("等待研究預算", "Waiting for research budget"),
    "queued": ("研究已排隊", "Research queued"), "researching": ("投資部研究中", "Investment research in progress"),
    "planning": ("策略部擬定計畫", "Preparing a strategy plan"), "watching": ("觀察中", "Watching"),
    "plan_ready": ("已交付模擬計畫", "Paper plan delivered"), "review_failed": ("研究待覆核", "Research needs review"),
    "paused": ("已暫停", "Paused"), "idle": ("等待背景檢查", "Awaiting background check"),
    "pending": ("等待入場或賣出條件", "Waiting for entry or sale"), "open": ("持倉中", "Position open"),
    "closed": ("已平倉", "Closed"), "filled": ("已成交", "Filled"), "expired": ("已到期", "Expired"),
    "cancelled": ("已取消", "Cancelled"), "buy": ("買入", "Buy"), "sell": ("賣出", "Sell"),
    "entry_limit": ("限價入場", "Entry limit"), "take_profit": ("止盈", "Take-profit"),
    "stop_loss": ("止損", "Stop-loss"), "strategy_exit": ("策略離場", "Strategy exit"),
}
_CHANNELS = {
    "ok": ("已檢查", "Checked"), "empty": ("暫無新資料", "No new items"),
    "not_configured": ("待設定來源連線", "Connection needed"), "shared_schedule": ("沿用新聞部排程", "News department schedule"),
    "shared_daily_news": ("沿用每日事件庫", "Daily event archive"), "unavailable": ("暫時無法連線", "Unavailable"),
    "busy": ("稍後重試", "Retrying later"), "pending": ("待處理", "Pending"),
    "error": ("稍後重試", "Retry pending"), "paused": ("已暫停", "Paused"),
    "available": ("已取得資料", "Available"), "completed": ("已整理", "Processed"),
    "complete": ("已整理", "Processed"), "running": ("處理中", "Running"),
    "partial": ("已收取部分文章", "Partial collection"), "no_selected_passage": ("未找到可引用段落", "No quotable passage"),
}
_REASONS = {
    "entries_paused": ("已停止開新倉，繼續監察現有持倉。", "Entries paused. Existing positions remain monitored."),
    "operator_hold": ("手動暫停新倉", "Manual entry hold"),
    "monitor_error": ("模擬監察更新出錯", "Paper monitor error"),
    "monitor_gap": ("交易時段監察曾中斷", "Monitoring gap"),
    "session_missed": ("未記錄任何交易時段檢查", "No regular-session checks recorded"),
    "quote_error": ("行情未能核實", "Unverified quotes"),
    "position_quote_gap": ("持倉分鐘行情有缺口", "Missing position bars"),
    "unverified_position_close": ("持倉收盤價未能核實", "Unverified closing positions"),
    "close_mark_missing": ("缺少持倉收盤價", "Missing closing mark"),
    "close_poll_missing": ("缺少收盤監察紀錄", "Closing check missing"),
    "reconciliation_failed": ("模擬帳本核對失敗", "Paper ledger mismatch"),
    "research_ledger_unavailable": ("研究帳本暫時無法讀取", "Research ledger unavailable"),
    "awaiting_winter_session": ("等候有效的背景授權或分頁連線。", "Waiting for valid background access or a tab connection."),
    "no_current_evidence": ("暫無近期且可追溯的新事件。", "Awaiting recent events with verified sources."),
    "no_current_qwen_evidence": ("暫無近期且可追溯的新事件。", "Awaiting recent events with verified sources."),
    "no_new_evidence_versions": ("已覆核目前可用的事件版本。", "All available event versions have been reviewed."),
    "next_news_review": ("等候下一輪新聞覆核。", "Awaiting the next news review."),
    "account_or_plan_constraint": ("目前的持倉、可用資金或計畫條件未能配合。", "Account capacity or plan conditions prevent a new order."),
    "research_hold": ("研究部決定觀望。", "Research chose to wait."),
    "strategy_hold": ("策略部決定等待其他入場條件。", "Strategy chose to wait."),
    "paper_plan_registered": ("交易計畫已進入模擬帳戶。", "The paper account has received the plan."),
    "latest_close_unavailable": ("行情暫未能核實，等待重試。", "Market data unavailable. Awaiting retry."),
    "winter_task_budget": ("本輪估算費用已觸及 Winter 的研究預算。", "The request estimate reached the Winter research budget."),
    "cloud_request": ("已向雲端派工。", "Cloud request in progress."),
    "provider_http_401": ("OpenAI 拒絕了研究請求的金鑰（401）。請在模型設定檢查金鑰。", "OpenAI rejected the research request’s key (401). Check the key in model settings."),
    "provider_http_403": ("OpenAI 拒絕存取（403）。請檢查 API 專案的模型權限。", "OpenAI denied access (403). Check the API project’s model access."),
    "provider_http_429": ("OpenAI 暫時限制請求（429）。請檢查 API 配額與速率限制。", "OpenAI limited the request (429). Check the API quota and rate limits."),
    "risk_inputs_unavailable": ("尚未取得足夠波動數據以計算止損。", "Waiting for volatility data to size the stop."),
    "interrupted_provider_request": ("上次雲端請求中斷，結果未確認。", "Cloud request interrupted before confirmation."),
}


def _label(value, labels=_STATES):
    return tr(*labels[value]) if value in labels else (value or "—")


def _time(value):
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return str(value)


def _worker_reason(state):
    reason = state.get("reason")
    reports = state.get("reports") or []
    if (reason == "provider_http_401" and reports and reports[0].get("reason") == reason
            and reports[0].get("authentication_error") == "invalid_api_key"):
        return tr("OpenAI 回覆 401（invalid_api_key）。請在模型設定更換研究金鑰。",
                  "OpenAI returned 401 (invalid_api_key). Replace the research key in model settings.")
    return _label(reason, _REASONS)


@st.fragment(run_every="15s")
def show_settings_connection():
    from . import vibe_paper_desk as desk
    active = [row for row in desk.realtime_records() if row["strategy_kind"] == "macro" and row["state"] == "active"]
    if not active:
        return
    macro_connection_ui.show_connection()
    for row in active:
        state = macro_research.status(row["id"])
        name = row["agent_name"]
        if not state.get("updated_at"):
            st.caption(f"{name} · " + tr("等待第一次背景研究檢查。", "Awaiting the first background research check."))
            continue
        reason = state.get("reason") or ""
        is_provider_error = reason in {"provider_http_401", "provider_http_403", "provider_http_429"}
        label = (tr("上次宏觀研究請求（香港時間）", "Last macro research request (Hong Kong time)") if is_provider_error
                 else tr("最近宏觀研究檢查（香港時間）", "Latest macro research check (Hong Kong time)"))
        model = state.get("model")
        parts = [name, label, _time(state["updated_at"])]
        if model in macro_research.SUPPORTED_MODELS:
            parts.append(model)
        st.caption(" · ".join(parts))
        if is_provider_error:
            st.warning(_worker_reason(state))
        elif reason:
            st.caption(_worker_reason(state))
        if state.get("next_at"):
            st.caption(tr("下次檢查（香港時間）", "Next check (Hong Kong time)") + " · " + _time(state["next_at"]))


def _reports(state):
    for report in state.get("reports", ())[:10]:
        idea = report.get("idea") or {}
        title = f"{_time(report.get('created_at'))} · {idea.get('symbol') or tr('宏觀研究', 'Macro research')}"
        with st.expander(title):
            if idea.get("thesis"):
                st.write(idea["thesis"])
            if idea.get("invalidation"):
                st.caption(tr("判斷失效條件", "Thesis invalidation") + " · " + idea["invalidation"])
            if reason := (report.get("strategy") or {}).get("rationale"):
                st.write(reason)
            if report.get("reason"):
                st.caption(_label(report["reason"], _REASONS))
            sources = report.get("evidence") or []
            if idea.get("evidence_ids"):
                sources = [row for row in sources if row.get("id") in idea["evidence_ids"]]
            for row in sources:
                st.text(f"{row.get('publisher') or ''} · {row.get('title') or row['id']}")
                if (row.get("url") or "").startswith(("https://", "http://")):
                    st.caption(row["url"])
                if row.get("quote"):
                    st.caption(row["quote"])


@st.fragment(run_every="15s")
def _department_progress(account_id, account_state):
    news = macro_worker.news_status(account_id)
    if news:
        names = {"investat": "Investat", "yahoo": tr("雅虎財經", "Yahoo Finance"),
                 "winter": tr("Winter 每日事件", "Winter daily events"), "evidence": tr("原文摘錄", "Source excerpts"),
                 "qwen": tr("舊版原文摘錄", "Earlier source excerpts")}
        lines = []
        for src, item in news["channels"].items():
            line = f"{names.get(src, src)} · {_label(item.get('status'), _CHANNELS)}"
            if src == "winter" and "completed" in item:
                line += f" ({item['completed']})"
            lines.append(line)
        st.write("　｜　".join(lines))
        st.caption(tr("新聞部更新（香港時間）", "News update (Hong Kong time)") + " · " + _time(news["checked_at"]))
        if news["channels"].get("investat", {}).get("status") == "not_configured":
            st.caption(tr("Investat 可在「設定 → 資料來源 → 新聞連線設定」連接。",
                          "Connect Investat under Settings → Data sources → News connections."))
    state = macro_research.status(account_id)
    st.write(tr("投資研究部", "Investment research") + " · " + _label("paused" if account_state == "paused" else state.get("state", "idle")))
    if state.get("updated_at"):
        st.caption(tr("背景研究檢查（香港時間）", "Worker research check (Hong Kong time)") + " · " + _time(state["updated_at"]))
    if state.get("reason"):
        st.caption(_worker_reason(state))
    if state.get("next_at"):
        st.caption(tr("下次檢查（香港時間）", "Next check (Hong Kong time)") + " · " + _time(state["next_at"]))
    if account_state == "active":
        macro_connection_ui.show_connection()
    _reports(state)


def _entry_control(record):
    from . import vibe_paper_ui
    if record["state"] != "active":
        if record["account"]["positions"]:
            st.warning(tr("已全面暫停，現有持倉的止盈止損亦不會執行。", "Fully paused. Protective exits are suspended too."))
        return
    key = record["id"]
    held = bool(record.get("entry_paused"))
    if held:
        st.warning(tr("已停止新倉。現有持倉仍按有效行情執行退出條件。", "Entries paused. Exits still use valid prices.")
                   + " · " + _label(record.get("entry_pause_reason"), _REASONS))
    with st.expander(tr("管理新倉與持倉保護", "Entry and exit protection"), expanded=held):
        if held:
            ready = st.checkbox(tr("我已核對行情缺口及模擬帳本", "I checked price gaps and the paper ledger"),
                                key="macro_checked_" + key + record.get("entry_epoch", ""))
            if st.button(tr("恢復新倉", "Resume entries"), key="macro_resume_entries_" + key, disabled=not ready):
                vibe_paper_ui._act(macro_paper.set_entry_pause, key, record["revision"], False, confirmed=ready)
        else:
            st.caption(tr("取消待買入計劃，保留賣出、止盈及止損監察。關閉執行開關則全面暫停。",
                          "Cancel pending buys while monitoring sales, targets and stops. The execution switch pauses all activity."))
            if st.button(tr("只暫停新倉", "Pause entries only"), key="macro_pause_entries_" + key):
                vibe_paper_ui._act(macro_paper.set_entry_pause, key, record["revision"], True)


def _daily_review(key):
    from . import macro_review
    try:
        data = macro_review.snapshot(key)
    except (ValueError, LookupError, OSError, sqlite3.Error, zlib.error):
        st.error(tr("未能讀取或驗證日結帳本，請核對服務狀態。", "Could not load or verify the daily ledger. Check worker health."))
        return
    labels = {
        "traded": ("有成交", "Traded"), "held": ("決定觀望", "Hold decision"),
        "watched": ("監察中", "Watching"), "no_signal": ("無新訊號", "No signal"),
        "blocked": ("研究受阻", "Blocked"), "failed": ("核對失敗", "Mismatch"),
        "degraded": ("監察有缺口", "Coverage gap"), "missed": ("漏跑", "Missed"),
    }
    st.caption(tr("按紐約交易日結算，收市 15 分鐘後封存。缺失的收盤估值留空。",
                  "Sealed 15 minutes after each New York close. Unverified closing values are blank."))
    if data["reports"]:
        coverage = {r["session"]:r for r in data.get("coverage",[])}
        st.dataframe([{tr("交易日", "Session"): row["session"], tr("結果", "Outcome"): _label(row["outcome"], labels),
                       tr("已對帳", "Reconciled"): row["reconciled"], tr("收盤淨值", "NAV"): row["nav"],
                       tr("成交筆數", "Fills"): row["fill_count"], tr("費用", "Fees"): round(row["fees"], 2),
                       tr("已實現損益", "Realized P&L"): round(row["realized_pnl"], 2),
                       tr("末次監察","Last check"): coverage.get(row["session"],{}).get("last_ny"),
                       tr("收市前尚餘分鐘","Minutes to close"): coverage.get(row["session"],{}).get("tail_min_ceil"),
                       tr("可供前瞻比較","Comparison eligible"): coverage.get(row["session"],{}).get("forward_eligible")}
                      for row in data["reports"]], hide_index=True, alt=tr("宏觀每日對帳", "Daily macro ledger"))
        days = {r["session"]:r for r in data["reports"]}
        row = days[st.selectbox(tr("查看交易日", "Inspect session"), list(days), key="macro_review_day_" + key)]
        with st.expander(tr("監察時段與收市核對", "Session coverage and closing checks")):
            st.caption(tr("按紐約時間計算。每分鐘最多記一次，收市另計。舊紀錄只保留檢查次數和末次時間，不推算逐分鐘覆蓋。監察次數不代表行情完整。",
                          "New York time. Each minute counts once, with a separate closing receipt. Older records have no minute evidence. Polls do not prove quote continuity."))
            d=coverage.get(row["session"])
            if d:
                a,b,c=st.columns(3)
                a.metric(tr("檢查次數","Checks"),d["checks"])
                b.metric(tr("實測分鐘","Observed minutes"),f"{d['minutes']} / {d['expected']}" if d["exact"] else "—")
                c.metric(tr("收市確認","Closing receipt"),("✓" if d["close_receipt"] else "✕") if d["exact"] else "—")
            if (row.get("monitor") or {}).get("gaps"):
                st.caption(tr("缺少監察的時段（不含終點）", "Missing intervals (end excluded)"))
                st.text("  ·  ".join(f"{g['start']}–{g['end']}" for g in row["monitor"]["gaps"]))
        for code, count in row["decisions"].items():
            st.write(_label(code, _REASONS) + " × " + str(count))
        if row["issues"]:
            st.error(" · ".join(row["issues"]))
        with st.expander(tr("對帳明細", "Ledger detail")):
            st.json(row)
    else:
        st.info(tr("尚未有已封存的交易日。", "No sealed sessions yet."))
    for item in data["incidents"][:10]:
        st.caption(f'{item["session"]} · {item["symbol"]} · {_label(item["reason"], _REASONS)} × {item["occurrences"]}')


def show_account(record, status, health):
    st.subheader(tr("宏觀新聞策略", "Macro news strategy"), anchor=False)
    execution_status_ui.show_status(status)
    account = record.get("account")
    if not account:
        st.info(tr(f"開啟執行開關，以 US${macro_paper.INITIAL_CASH:,.0f} 建立模擬帳戶。",
                   f"Turn on the execution switch to open the US${macro_paper.INITIAL_CASH:,.0f} paper account."))
        return
    with st.container(horizontal=True):
        st.metric(tr("帳戶淨值", "Account value"), f"US${account['nav']:,.2f}")
        st.metric(tr("可用現金", "Cash"), f"US${account['cash']:,.2f}")
        st.metric(tr("累計損益", "Total P&L"), f"US${account['nav'] - account['initial_cash']:+,.2f}")
    st.caption(tr("模擬帳戶", "Paper account") + " · " + record["id"])
    _entry_control(record)
    if health.get("error"):
        st.warning(str(health["error"]))
    sections = {"research": tr("部門進度", "Departments"), "plans": tr("交易計畫", "Trade plans"),
                "ledger": tr("持倉及成交", "Positions and fills"), "review": tr("日結與復盤", "Daily review")}
    view = st.segmented_control(tr("帳戶紀錄", "Account records"), list(sections), format_func=sections.get,
                                required=True, default="research", key="macro_view_" + record["id"])
    if view == "research":
        _department_progress(record["id"], record["state"])
    elif view == "review":
        _daily_review(record["id"])
    elif view == "plans":
        st.caption(tr("美股與美元 ETF 可買入及賣出已有持倉。模擬費用每邊 0.10%，單一標的倉位上限為淨值 35%，每筆按止損估算的風險上限為 2%。",
                      "Buys and sales of existing US stock and ETF holdings. Paper costs are 0.10% per side. Caps are 35% of NAV per position and 2% estimated risk at the stop per entry."))
        if not record["macro_plans"]:
            st.info(tr("尚未產生交易計畫。", "No trade plans yet."))
        for plan in reversed(record["macro_plans"]):
            with st.expander(f"{plan['symbol']} · {_label(plan['side'])} · {_label(plan['status'])}"):
                st.write(plan["thesis"])
                st.text(tr("限價", "Limit") + f"  {plan['entry_limit']:,.2f} USD　" + tr("股數", "Shares") + f"  {plan['quantity']}")
                if plan.get("take_profit") is not None:
                    st.text(tr("止盈", "Take-profit") + f"  {plan['take_profit']:,.2f} USD　" + tr("止損", "Stop-loss") + f"  {plan['stop_loss']:,.2f} USD")
                st.caption(tr("有效至（香港時間）", "Valid until (Hong Kong time)") + " · " + _time(plan["expires_at"]))
                st.caption(tr("研究編號", "Research ID") + " · " + plan["id"])
    else:
        positions = account["positions"]
        if positions:
            st.dataframe([{tr("代號", "Symbol"): sym, tr("股數", "Shares"): qty,
                           tr("估值價格", "Mark"): account["marks"].get(sym)} for sym, qty in positions.items()],
                         hide_index=True, alt=tr("宏觀模擬帳戶持倉", "Macro paper positions"))
        else:
            st.caption(tr("目前空倉。", "No open positions."))
        if record["journal"]:
            st.dataframe([{tr("香港時間", "Hong Kong time"): _time(row["at"]),
                           tr("代號", "Symbol"): row["symbol"], tr("方向", "Side"): _label(row["side"]),
                           tr("股數", "Shares"): row["quantity"], tr("成交價", "Fill price"): row["price"],
                           tr("費用", "Fees"): round(row["fee"], 2), tr("原因", "Reason"): _label(row["reason"]),
                           tr("研究編號", "Research ID"): row["plan_id"]} for row in reversed(record["journal"])],
                         hide_index=True, alt=tr("模擬成交紀錄", "Paper fill history"))
        else:
            st.caption(tr("尚無模擬成交。", "No paper fills yet."))
