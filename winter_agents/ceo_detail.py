"""Read-only dashboard detail rows. All actions open existing workbench views."""
from html import escape

import streamlit as st

from .ceo_components import head, jump, usd, when, pct, n, tone
from early_winter.workbench.i18n import tr


_STATES = {
    "active": ("已啟用", "Enabled"), "paused": ("已暫停", "Paused"),
    "disabled": ("已停用", "Disabled"),
    "halted": ("風控暫停", "Risk halt"), "stopped": ("已終止", "Stopped"),
    "completed": ("已完成", "Completed"), "queued": ("排隊中", "Queued"),
    "running": ("進行中", "Running"), "failed": ("失敗", "Failed"),
    "stalled": ("待檢查", "Stalled"), "incomplete": ("未完成", "Incomplete"),
    "clarify": ("待補充條件", "Needs details"),
    "partial_evidence": ("證據不完整", "Partial evidence"),
    "insufficient_evidence": ("證據不足", "Insufficient evidence"),
    "managed": ("自動監管", "Managed"), "observing": ("僅監察", "Observing"),
    "starting": ("啟動中", "Starting"), "locked": ("等待解鎖", "Locked"),
    "backoff": ("等待重試", "Retry pending"), "offline": ("離線", "Offline"),
    "partial": ("部分完成", "Partial"), "idle": ("待命", "Idle"),
    "manual": ("手動", "Manual"),
}
_ACCOUNT_ALERTS = {
    "ledger_invalid": ("帳本待核對", "Check ledger"), "risk_halt": ("風控暫停", "Risk halt"),
    "missing_price": ("缺少行情", "No prices"), "stale_price": ("行情過期", "Stale prices"),
    "monitor_error": ("更新失敗", "Update failed"), "entry_paused": ("新倉暫停", "Entries paused"),
    "supervision_off": ("未受監管", "Unsupervised"),
}
_DEPTS = {
    "news": ("新聞", "News"), "research": ("市場研究", "Research"),
    "strategy": ("策略", "Strategy"), "risk": ("風控", "Risk"), "execution": ("執行", "Execution"),
}


def _state(code):
    return tr(*_STATES.get(code, ("—", "—")))


def _name(row):
    if row.get("kind") == "news":
        return tr("新聞策略實驗", "News experiment")
    if row.get("kind") == "strategy":
        return str(row.get("id") or "—").removeprefix("strategy:")
    return str(row.get("name") or row.get("id") or "—")


def _opening_label(row):
    state = _state(row.get("state"))
    if row.get("enabled") is False and "ledger_invalid" not in (row.get("issues") or ()):
        if row.get("positions"):
            state = tr("已停用 · 尚有持倉", "Disabled · Positions remain")
        elif row.get("pending_count"):
            state = tr("已停用 · 尚有待處理委託", "Disabled · Orders remain")
        else:
            state = tr("已停用 · 歷史帳本", "Disabled · History")
    reason = next((tr(*text) for key, text in _ACCOUNT_ALERTS.items() if key in (row.get("issues") or ())), None)
    return f"{state} · {reason}" if reason and reason != state else state


def traders(a):
    rows = a.get("accounts") or []
    head(tr("交易員損益", "Trader P&L"), tr("開戶至今 · USD", "Since opening · USD"))
    if not rows:
        if "no_accounts" in (a.get("issues") or ()) and "ledger_invalid" not in a["issues"]:
            st.caption(tr("尚無可納入的交易員帳戶。", "No eligible trader accounts."))
        else:
            st.caption(tr("無法核實帳戶資料。", "Account data could not be verified."))
        jump("execution", "traders-open", tr("查看模擬執行部", "Open paper execution"), type="tertiary")
        return
    _account_rows(rows)


def experiments(group):
    rows = group.get("accounts") or []
    if not rows and "ledger_invalid" not in group.get("issues", []):
        return
    with st.expander(tr("策略實驗 · 獨立記帳", "Strategy experiments · Separate ledgers")):
        st.caption(tr("實驗帳本保留各自的本金和交易紀錄，不計入交易員人數、資產或損益。",
                      "Each experiment keeps its own capital and history. Trader counts, assets and P&L exclude these ledgers."))
        if rows:
            _account_rows(rows, experiments=True)
        else:
            st.caption(tr("無法核實實驗帳本。", "Experiment ledgers could not be verified."))
            jump("ledger", "experiment-open", tr("查看實驗帳本", "Open experiment ledgers"), type="tertiary")


def _account_rows(rows, *, experiments=False):
    holdings = []
    for row in rows:
        name = escape(_name(row))
        status = escape(_opening_label(row))
        pnl = row.get("pnl")
        change = escape(pct(pnl, row.get("capital"), signed=True))
        nav_label = tr("淨值", "NAV")
        as_of = when(row.get("as_of"))
        css = tone(pnl)
        with st.container(horizontal=True, vertical_alignment="center", gap="xsmall"):
            st.html(
                f'<div class="ceo-account">'
                f'<div><b title="{name}">{name}</b><small title="{status}">{status}</small></div>'
                f'<div title="{nav_label} · {as_of}"><b>{escape(usd(row.get("nav")))}</b><small>{nav_label}</small></div>'
                f'<div><b class="{css}">{escape(usd(pnl, signed=True))}</b><small class="{css}">{change}</small></div>'
                f'</div>'
            )
            if row.get("id"):
                label = tr("帳本", "Ledger") if experiments else tr("查看", "Open")
                prefix = "experiment-" if experiments else "trader-"
                jump("account", prefix + row["id"], label, item=row, type="tertiary")
        for symbol, shares in sorted((row.get("positions") or {}).items()):
            holdings.append({tr("帳戶", "Account"): _name(row), tr("代號", "Symbol"): symbol,
                             tr("方向", "Side"): tr("空倉", "Short") if shares < 0 else tr("多倉", "Long"),
                             tr("股數", "Shares"): abs(shares), tr("估值時間", "As of"): as_of})
    if holdings:
        with st.container() if experiments else st.expander(tr("持倉明細", "Position details")):
            st.dataframe(holdings, hide_index=True, width="stretch",
                         alt=tr("各模擬帳戶的持倉方向、股數和估值時間", "Position side, quantity and valuation time per paper account"))
    elif not experiments and all(row.get("positions") == {} and "ledger_invalid" not in (row.get("issues") or ()) for row in rows):
        st.caption(tr("目前沒有模擬持倉。", "No open paper positions."))


def _result(row, *, task=False):
    title = str(row.get("title") or "—")
    title = escape(tr(title, str(row.get("title_en") or title)))
    meta = [tr(*_DEPTS.get(row.get("department"), ("研究", "Research")))]
    if task:
        meta.append(_state(row.get("status")))
    elif row.get("kind") == "daily" and row.get("model_status") == "not_requested":
        meta.append(tr("規則整理", "Rules-based"))
    stamp = when(row.get("at"), short=not task)
    meta.append(tr("開始 ", "Started ") + stamp if row.get("time_basis") == "run_started" else stamp)
    detail = escape(" · ".join(meta))
    with st.container(horizontal=True, vertical_alignment="center", gap="xsmall"):
        st.html(f'<div class="ceo-result"><b title="{title}">{title}</b><small>{detail}</small></div>')
        if row.get("id"):
            key = ("task-" if task else "result-") + row.get("kind", "") + "-" + row["id"]
            jump("result", key, tr("查看", "Open"), item=row, type="tertiary")


def feed(r):
    results = r.get("results") or []
    tasks = r.get("tasks") or []
    count = n(r.get("today_count"))
    partial = any(s.startswith(("jobs_","daily_missing","daily_unavailable","weekly_","macro_","research_"))
                  for s in r.get("issues",[]))
    prefix = tr("已核實 ", "Verified ") if partial else ""
    head(tr("今日研究成果", "Today’s research"), prefix+tr(f"{count} 項 · 香港時間", f"{count} {'result' if count=='1' else 'results'} · HKT"))
    if not results:
        if r.get("today_count") is None:
            st.caption(tr("未能讀取研究成果。", "Research results unavailable."))
        elif partial:
            st.caption(tr("可讀取的來源中暫無今日成果。", "No results in the available sources today."))
        else:
            st.caption(tr("今日尚無研究成果。", "No results today."))
    visible = 3 if tasks else 4
    for row in results[:visible]:
        _result(row)
    if len(results) > visible:
        with st.expander(tr("更多近期成果", "More recent results")):
            for row in results[visible:]:
                _result(row)
    if tasks:
        head(tr("研究待辦", "Research queue"), n(r.get("task_count")))
        for row in tasks[:2]:
            _result(row, task=True)
        if len(tasks) > 2:
            with st.expander(tr("更多近期任務", "More recent tasks")):
                for row in tasks[2:]:
                    _result(row, task=True)
    elif r.get("task_count") is None:
        st.caption(tr("未能核實研究待辦。", "Research queue unavailable."))
    jump("results", "detail-results", tr("開啟成果庫", "Research library"),
         icon=":material/arrow_forward:", icon_position="right", type="tertiary")


def operations(o, r):
    processed, pending = n(r.get("news_processed")), n(r.get("news_pending"))
    head(tr("系統與預算", "Operations and budget"),
         tr(f"今日新聞已處理 {processed} · 待處理 {pending}", f"News processed today {processed} · Pending {pending}"))
    budget = o.get("budget") or {}
    workers, total = o.get("workers_ok"), o.get("workers_total")
    unknown = tr("待確認", "Unconfirmed")
    heartbeat = f"{n(workers)} / {n(total)}" if workers is not None and total is not None else unknown
    schedule = unknown
    if o.get("daily_enabled") is False:
        schedule = _state("disabled")
    elif o.get("daily_enabled") is True:
        schedule = {
            "collecting": tr("收集中", "Collecting"), "processing": tr("整理中", "Processing"),
            "failed": tr("等待重試", "Retry pending"), "stalled": tr("已逾期", "Overdue"),
        }.get(o.get("daily_state"), _state("active"))
    fields = [
        (tr("獨立監察", "Supervisor"), _state(o.get("supervisor")) if o.get("supervisor") else unknown),
        (tr("正常背景工作", "Healthy workers"), heartbeat),
        (tr("上次備份驗證", "Backup verified"), when(o.get("backup_at"))),
        (tr("每日新聞整理", "Daily news processing"), schedule),
        (tr("今日 API 預留", "API reserved"), usd(budget.get("reserved"), precise=True)),
        (tr("已用額中的估算", "Estimated in spend"), usd(budget.get("estimated"), precise=True)),
    ]
    cells = "".join(f"<div><small>{escape(label)}</small><b>{escape(value)}</b></div>" for label, value in fields)
    st.html(f'<div class="ceo-health">{cells}</div>')
    with st.container(horizontal=True, vertical_alignment="center"):
        jump("automation", "detail-health", tr("運行狀態", "Worker health"), icon=":material/monitor_heart:")
        jump("auto-run", "detail-cycle", tr("自動運行", "Automatic mode"), icon=":material/autoplay:")
        jump("settings", "detail-budget", tr("預算設定", "Budget settings"), icon=":material/settings:")
