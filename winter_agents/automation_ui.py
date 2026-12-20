"""Local administration of unattended paper work. Never contacts the broker."""
from datetime import timezone, timedelta
import sqlite3
import os

import streamlit as st

from runtime import storage_root
from .chat_ui import tr
from . import automation_book as book, background_mandate as mandate, ops_supervisor
from . import automation_service, research_budget, vibe_paper_desk as desk, paper_mandates

HK = timezone(timedelta(hours=8))


_SUPERVISOR = {
    "managed": ("接管運行", "Managed"), "observing": ("只監察", "Observing"),
    "starting": ("啟動中", "Starting"), "backoff": ("等待重啟", "Retry pending"),
    "locked": ("等待解鎖", "Waiting for lock"), "stopped": ("已停止", "Stopped"),
    "failed": ("監察失敗", "Failed"), "offline": ("離線", "Offline"),
}
_WORKERS = {
    "paper": ("本機模擬", "Paper fills"), "strategy": ("策略交接", "Strategy handoff"),
    "news": ("新聞交接", "News handoff"), "quant": ("量化研究", "Quant research"),
}
_STATES = {
    "running": ("處理中", "Running"), "ok": ("正常", "OK"), "degraded": ("部分異常", "Degraded"),
    "failed": ("失敗", "Failed"), "error": ("出錯", "Error"), "blocked": ("受阻", "Blocked"),
    "stalled": ("停滯", "Stalled"), "missed": ("漏跑", "Missed"), "paused": ("暫停", "Paused"),
    "disabled": ("停用", "Disabled"), "off": ("未啟用", "Off"), "inactive": ("未運行", "Inactive"),
    "authorized": ("已授權", "Authorized"), "expired": ("已過期", "Expired"),
    "budget_changed": ("預算已變更，需重新授權", "Budget changed, renew access"),
    "unavailable": ("無法讀取", "Unavailable"), "queued": ("排隊中", "Queued"),
    "interrupted": ("已中斷", "Interrupted"), "complete": ("已完成", "Completed"), "stopped": ("已停止", "Stopped"),
}
_STORES = {
    "paper": ("模擬帳戶", "Paper accounts"), "research": ("宏觀研究", "Macro research"),
    "automation": ("自動化帳本", "Automation ledger"), "strategies": ("策略審批", "Strategy reviews"),
    "intents": ("新聞擬單", "News proposals"), "news_schedule": ("新聞排程", "News schedule"),
    "news": ("新聞庫", "News archive"), "commander": ("指揮中心", "Commander"),
}


def _label(code, labels=_STATES):
    return tr(*labels[code]) if code in labels else str(code or "—")


def _moment(stamp):
    try:
        return book.stamp(stamp).astimezone(HK)
    except (TypeError, ValueError, OverflowError):
        return None


def _time(stamp):
    moment = _moment(stamp)
    return moment.strftime("%Y-%m-%d %H:%M:%S") if moment else "—"


def _worker_rows(workers, now):
    reports = {row["name"]: row for row in workers}
    rows, healthy = [], 0
    for name in dict.fromkeys([*_WORKERS, *reports]):
        row = reports.get(name, {})
        state = row.get("state")
        updated = _moment(row.get("updated_at"))
        limit = 1800 if name == "quant" and state == "running" else 300
        if not updated:
            pulse = tr("時間無效", "Invalid time") if row.get("updated_at") else tr("未收到", "Missing")
        elif state in ("paused", "disabled", "inactive", "off"):
            pulse = tr("已停止更新", "Inactive")
        elif (now - updated).total_seconds() < -120:
            pulse = tr("時鐘異常", "Clock skew")
        elif (now - updated).total_seconds() > limit:
            pulse = tr("已超時", "Overdue")
        else:
            pulse = tr("已收到", "Current")
            if name in _WORKERS and state in ("ok", "running"):
                healthy += 1
        rows.append({
            tr("工作", "Worker"): _label(name, _WORKERS),
            tr("心跳", "Heartbeat"): pulse,
            tr("上次狀態", "Last status"): _label(state),
            tr("更新時間（香港）", "Updated (HK)"): _time(row.get("updated_at")),
            tr("詳情", "Details"): row.get("detail") or "—",
        })
    return rows, healthy


def _saved():
    st.session_state["paper_feedback"] = True
    st.rerun()


def _backup_report(backup, now):
    st.subheader(tr("本機備份與還原測試", "Local backup and restore check"), anchor=False)
    verified = _moment(backup.get("verified_at"))
    stores = backup.get("stores")
    covered = backup.get("covered") or []
    if not backup:
        st.caption(tr("尚未收到備份還原紀錄。", "No backup restore check has been recorded."))
        return
    if (not verified or verified > now or not isinstance(stores, int) or stores <= 0
            or not isinstance(covered, list) or stores != len(covered)):
        st.warning(tr("備份紀錄不完整或時間無效，無法確認還原結果。",
                      "The backup record is incomplete or has an invalid time. Restore status is unknown."))
        return
    st.markdown(tr(f"上次還原測試涵蓋 **{stores}** 個資料庫", f"The last restore check covered **{stores}** databases") +
                "　 · 　" + _time(backup["verified_at"]))
    st.caption(" · ".join(_label(name, _STORES) for name in covered))
    if backup.get("day") != now.astimezone(HK).date().isoformat():
        st.caption(tr("尚未收到今天的備份驗證紀錄。", "No backup verification is recorded for today yet."))


@st.fragment(run_every="30s")
def _monitor():
    view = ops_supervisor.snapshot(storage_root())
    state = book.snapshot()
    now = book.now()
    rows, healthy = _worker_rows(state["workers"], now)
    alerts = sorted(view.get("alerts") or [], key=lambda a: a["level"] != "error")
    online = view["online"]
    mode = view["mode"] if online or view["mode"] in ("stopped", "failed") else "offline"
    with st.container(border=True, key="winter-auto-overview"):
        supervisor, workers, issues = st.columns(3)
        supervisor.metric(tr("獨立監察", "Supervisor"), _label(mode, _SUPERVISOR))
        workers.metric(tr("正常或處理中的工作", "Current, active workers"), f"{healthy} / {len(_WORKERS)}")
        issues.metric(tr("監察告警", "Supervisor alerts") if online else tr("上次監察告警", "Last reported alerts"),
                      len(alerts) if view.get("observed_at") or alerts else "—")
        details = [tr("最近監察", "Last check") + " · " + _time(view.get("observed_at"))]
        if online and view.get("retry_at"):
            details.append(tr("預定重啟", "Restart scheduled") + " · " + _time(view["retry_at"]))
        st.caption("　 /　".join(details))
        if not online:
            st.warning(tr("獨立監察未連線，無法確認最新告警及自動重啟狀態。下方心跳來自本機紀錄。",
                          "The supervisor is offline. Live alerts and automatic restarts are unconfirmed. Heartbeats below are local records."))
            st.caption(tr("監察器啟動檔", "Supervisor launcher") + " · scripts/winter_supervisor.py")
        elif mode == "observing":
            st.caption(tr("正在監察已開啟的 Winter。監察器不會終止這個外部程序。",
                          "Monitoring an existing Winter process. The supervisor will not terminate it."))
        elif view.get("misses"):
            st.warning(tr("Winter 最近未回應監察器，等待下一次檢查。",
                          "Winter missed the last check. Waiting for the next response."))
        for alert in alerts:
            (st.error if alert["level"] == "error" else st.warning)(alert["message"] + " · " + _time(alert.get("since")))
    with st.container(border=True, key="winter-auto-workers"):
        st.subheader(tr("工作心跳", "Worker heartbeats"), anchor=False)
        if healthy < len(_WORKERS):
            st.warning(tr("部分工作尚未回報、已逾時或狀態異常。請核對下表。若剛升級，請確認新版服務已啟動。",
                          "Some workers have no recent report or need attention. Check the rows below and ensure the updated server is running."))
        st.dataframe(rows, hide_index=True, alt=tr("自動化工作心跳", "Paper worker heartbeats"))
        st.caption(tr("一般工作超過 5 分鐘未回報即視為超時。量化研究處理中可至 30 分鐘。心跳只表示工作有回應。",
                      "Workers time out after 5 minutes, or 30 minutes during a quant run. A heartbeat only confirms a response."))
    with st.container(border=True, key="winter-auto-backups"):
        _backup_report(view.get("backup") or {}, now)


def _cloud():
    from early_winter.workbench.settings import connection_values
    status = mandate.status()
    st.subheader(tr("宏觀研究背景授權","Background macro research"))
    st.caption(tr("僅限本機宏觀模擬研究。沿用香港曆日共用預算和任務上限。分頁、歷史回測和背景授權分開管理。",
                  "For macro paper research only. Uses the shared Hong Kong daily and task budgets. Tab access and historical runs remain separate."))
    cap = research_budget.task_limit()
    daily = research_budget.daily_budget_summary()
    task, available, limit = st.columns(3)
    task.metric(tr("每輪上限","Per task"), f"US$ {cap:.2f}")
    available.metric(tr("今天可用","Available today"), f"US$ {daily['available_usd']:.2f}")
    limit.metric(tr("每日上限","Daily limit"), f"US$ {daily['daily_limit_usd']:.2f}")
    if status["state"] != "off":
        duration = (tr("永久，直至撤銷", "Until revoked") if status.get("permanent") else
                    tr("到期（香港）","Expires (HK)")+" "+_time(status.get("until")))
        st.write(_label(status["state"])+" · "+status.get("model","—")+" · "+duration)
        if status["state"] == "authorized":
            st.caption(tr("關閉分頁後仍可研究。每天香港時間零時重設共用額度，餘額不足會暫停付費請求。",
                          "Background research continues with the tab closed. The shared budget resets at midnight Hong Kong time. Insufficient funds pause paid requests."))
        if st.button(tr("撤銷背景授權","Revoke background access"),key="auto-cloud-off"):
            mandate.revoke()
            _saved()
        if status["state"] == "authorized" and not status.get("permanent"):
            if st.button(tr("將這份授權改為永久，沿用相同預算", "Keep this access until revoked at the same limits"),
                         key="auto-cloud-permanent"):
                mandate.extend_until_revoked(confirmed=True, expected=status)
                _saved()
    else:
        st.caption(tr("未啟用背景付費研究。", "Paid background research is off."))
    if os.name != "nt":
        st.info(tr("持續授權需要 Windows 使用者加密。","Persistent consent requires Windows user protection."))
        return
    provider, model, key, valid, _ = connection_values()
    from .macro_research import SUPPORTED_MODELS
    if not (provider=="openai" and valid and key and model in SUPPORTED_MODELS):
        if status["state"] == "authorized":
            return
        st.info(tr("如需關閉分頁後繼續付費研究，請先在「設定 → 模型與預算」設定支援的雲端模型。",
                   "To continue paid research after closing the tab, configure a supported cloud model in Settings → Models and budget."))
        return
    permanent = st.toggle(tr("永久授權，直至手動撤銷","Keep access until revoked"),
                          value=bool(status.get("permanent")), key="auto-cloud-duration")
    with st.form("persistent-macro-consent-"+str(permanent),clear_on_submit=True):
        st.write(tr("目前模型","Selected model")+" · "+model)
        hours = mandate.UNTIL_REVOKED if permanent else st.number_input(tr("授權時數","Hours"),1,720,24)
        yes=st.checkbox(tr("同意以 Windows 使用者加密保存金鑰，按所選期限和共用預算自動進行付費宏觀研究。",
                           "Protect this key with my Windows account and allow paid macro research for the selected duration within the shared budget."))
        st.caption(tr("撤銷只阻止後續背景請求。已送出的請求和另外授權的分頁不受影響。",
                      "Revocation blocks future background requests. It does not cancel sent requests or separate tab consent."))
        if st.form_submit_button(tr("儲存永久授權","Grant until revoked") if permanent else tr("儲存限時授權","Grant limited access")):
            mandate.grant(model,key,hours,confirmed=yes,provider=provider,news_key=st.session_state.get("ew_news_investat_token"))
            _saved()


def _policies(state):
    st.subheader(tr("交易員限額與授權","Trader limits and approvals"))
    st.caption(tr("在自動運行頁一次啟動全部交易員。這裡只調整個別交易員的新委託上限，宏觀交易員使用背景研究授權。",
                  "Start everyone on the automation page. Edit individual order limits here. Macro uses background research access."))
    rows=[r for r in desk.realtime_records() if r.get("strategy_kind","vibe_factor") in ("ndxbots","vibe_factor")
          and r["mode"]=="forward_paper"]
    if not rows:
        st.caption(tr("尚無趨勢或因子模擬帳戶。","No trend or factor paper accounts."))
        return
    options={r["id"]:r["agent_name"] for r in rows}
    key=st.selectbox(tr("本機帳戶","Local account"),list(options),format_func=options.get,key="mandate-acct")
    r=desk.get(key)
    m=paper_mandates.eligible(r,desk._now())
    if m:
        st.success(tr("自動模擬已授權","Paper approval active")+f" · USD {m['max_usd']:,.2f} · "+_time(m["expires"]))
    else:
        st.caption(tr("逐筆確認模式","Per-order confirmation"))
    if r.get("local_mandate") and st.button(tr("撤銷自動模擬","Revoke paper approval"),key="revoke-"+key):
        paper_mandates.configure(key,r["revision"],enabled=False)
        _saved()
    if r["state"] != "active" or not r.get("risk_supervision",True):
        st.info(tr("只可授權已啟動、受風控監管的模擬帳戶。","An active, supervised paper account is required."))
        return
    with st.form("grant-"+key,clear_on_submit=True):
        st.caption(tr("只適用之後新建的本機委託。超出授權的委託仍須人手確認，包含平倉。","New local orders only. Orders outside the mandate still require confirmation, including exits."))
        days=st.number_input(tr("有效日數","Valid days"),1,90,7)
        amount=st.number_input(tr("每筆金額上限 USD","Maximum per order USD"),1.,1000000.,float(m["max_usd"]) if m else 1000.)
        short=False
        if r.get("strategy_kind")=="ndxbots":
            short=st.checkbox(tr("亦允許自動模擬沽空","Also allow automatic paper shorts"), value=bool(m and m["allow_short"]))
        yes=st.checkbox(tr("確認此帳戶的自動模擬授權","Confirm this local account mandate"),key="consent-"+key)
        if st.form_submit_button(tr("儲存帳戶授權","Save mandate")):
            paper_mandates.configure(key,r["revision"],enabled=True,confirmed=yes,days=days,max_usd=amount,allow_short=short)
            _saved()


def _quant(state):
    st.subheader(tr("背景量化研究","Background quantitative research"))
    st.caption(tr("每輪最多 24 個因子及一項未試假設，離開頁面後繼續。不會使用付費模型、解封留出期或下單。",
                  "Each round covers up to 24 factors and one hypothesis. Runs without this tab. No paid calls, holdout access or orders."))
    job=state["jobs"].get("quant",{})
    if job:
        st.write(_label(job["state"])+" · "+tr("剩餘輪數","Remaining rounds")+f" {job.get('remaining',0)}")
        if job.get("last"):
            with st.expander(tr("上輪研究詳情", "Last round details")):
                st.json(job["last"])
    if job.get("remaining"):
        if st.button(tr("停止後續研究","Stop after current round"),key="auto-quant-off"):
            automation_service.schedule_quant("rules",0)
            _saved()
        return
    with st.form("auto-quant"):
        mode="rules"
        st.caption(tr("背景量化研究使用固定規則，不會產生 API 費用。","Background quantitative research uses fixed rules without API charges."))
        n=st.number_input(tr("輪數","Rounds"),1,20,1)
        if st.form_submit_button(tr("排入背景研究","Queue research")):
            automation_service.schedule_quant(mode,n)
            _saved()


def _ledger(state):
    st.subheader(tr("策略實驗與歷史帳本","Experiments and archived ledgers"))
    if not state["books"]:
        st.info(tr("尚未開立新聞或策略帳戶。既有交易員的持倉及日結可在實時測試查看。",
                   "No news or strategy accounts yet. Open real-time testing for existing agents."))
        return
    for b in state["books"]:
        with st.container(border=True):
            if b["account"] == book.NEWS:
                st.markdown(tr("**新聞策略** · 獨立記帳", "**News strategy** · Separate ledger"))
                if b["enabled"]:
                    if st.button(tr("停用新聞獨立成交", "Disable separate news fills"), key="archive-news"):
                        book.configure_news(False)
                        _saved()
                elif not b["positions"] and not b["pending"]:
                    st.caption(tr("已停用，歷史餘額不計入交易員資產。", "Disabled. Historical balances are excluded from trader equity."))
                    continue
                else:
                    st.caption(tr("停止新倉，保留現有持倉保護。", "New entries disabled. Existing positions remain protected."))
            else:
                st.text(b["account"])
            with st.container(horizontal=True):
                st.metric(tr("淨值 USD","NAV USD"),f"{b['nav']:,.2f}")
                st.metric(tr("現金 USD","Cash USD"),f"{b['cash']:,.2f}")
                st.metric(tr("回撤","Drawdown"),f"{b['drawdown_pct']:.2f}%")
            if b["halt"]:
                st.error(b["halt"])
            st.caption(tr("持倉","Positions")+" · "+str(b["positions"])+"　"+tr("待處理","Pending")+" · "+str(len(b["pending"])))
            if st.button(tr("重新核對帳本","Reconcile ledger"),key="reconcile-"+b["account"]):
                with book.connection() as db:
                    result=book.reconcile(db,book.read(db,b["account"]))
                st.success(tr("現金、股數及費用已核對。","Cash, shares and fees reconciled."))
                st.json(result)
    st.dataframe([{tr("香港時間","HK time"):_time(row["stamp"]),tr("帳戶","Account"):row["account"],
                   tr("事件","Event"):row["kind"],tr("詳情","Details"):row["body"]} for row in state["events"]],
                 hide_index=True,alt=tr("最近 75 項帳本事件","Last 75 ledger events"))


def show():
    from .ceo_links import go
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        st.subheader(tr("進階設定與監察","Advanced settings and monitoring"), anchor=False)
        st.button(tr("前往一鍵啟動", "Open start controls"), key="auto-batch-link", on_click=go,
                  args=("auto-run",), icon=":material/play_arrow:")
    st.caption(tr("只限本機模擬。時間以香港時間顯示。", "Local simulation only. Times shown in Hong Kong time."))
    if st.session_state.pop("paper_feedback",False):
        st.success(tr("設定已儲存。","Saved."))
    tabs=dict(status=tr("運行狀態","Health"),cloud=tr("背景研究","Research"),agents=tr("交易員限額","Order limits"),
              strategy=tr("策略審批","Strategy review"),ledger=tr("歷史帳本","Ledgers"))
    if st.session_state.get("auto-section") not in tabs:
        st.session_state["auto-section"] = "status"
    current=st.segmented_control(tr("管理項目","Section"),list(tabs),key="auto-section",required=True,
                                 label_visibility="collapsed",format_func=tabs.get)
    try:
        if current=="status":
            _monitor()
        elif current=="strategy":
            from .department_workflow import DepartmentWorkflow
            from . import strategy_paper_ui
            strategy_paper_ui.show(DepartmentWorkflow(research_budget._file(None).parent))
        else:
            state=book.snapshot()
            if current=="cloud":
                with st.container(border=True):
                    _cloud()
                with st.container(border=True):
                    _quant(state)
            elif current=="agents":
                _policies(state)
            else:
                _ledger(state)
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error,RuntimeError):
        st.error(tr("未完成操作，請核對授權、帳戶版本、額度與本機資料完整性。","Action failed. Check consent, version, budget and local records."))
