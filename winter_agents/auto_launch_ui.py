"""One batch for local simulation. Merely viewing this page cannot opt in."""
import os

import streamlit as st

from runtime import storage_root
from . import auto_launch, background_mandate, ceo_links, chat_ui, ops_supervisor
from .chat_ui import tr
from .vibe_daily_ui import _stamp


_REASONS = {
    "safety_lock": ("風控鎖定", "Risk lock"),
    "risk_off": ("風控監管已關閉", "Supervision is off"),
    "entry_paused": ("已暫停新倉", "Entries paused"),
    "settling": ("正在結算", "Settlement pending"),
    "stopped": ("已停止", "Stopped"),
    "completed": ("已結束", "Completed"),
    "review": ("待風控審批", "Risk review required"),
    "invalid": ("請核對帳戶版本", "Check account version"),
    "changed": ("設定已變動，請重新核對", "Settings changed, review again"),
    "grant_failed": ("未能授權，請核對帳戶", "Approval failed, check account"),
    "recheck": ("請核對帳戶及風控", "Check account and risk controls"),
    "cloud": ("缺少背景研究授權", "Background approval required"),
    "approval": ("尚未同意付費研究", "Paid research not approved"),
    "unavailable": ("暫時無法讀取", "Unavailable"),
    "failed": ("操作失敗，請重試", "Failed, please retry"),
}
_RESULTS = {
    "started": ("已啟動", "Started"), "resumed": ("已恢復", "Resumed"),
    "granted": ("已授權", "Approved"), "enabled": ("已啟用", "Enabled"),
    "unchanged": ("維持原設定", "Already enabled"),
}


def _reason(key):
    return tr(*_REASONS.get(key, _REASONS["recheck"]))


def _connection():
    from early_winter.workbench.settings import connection_values
    from .macro_research import SUPPORTED_MODELS
    provider, model, key, valid, _ = connection_values()
    if os.name == "nt" and provider == "openai" and valid and key and model in SUPPORTED_MODELS:
        return model, key
    return None, None


def _submit(plan, model):
    # Callback arguments bind the rendered roster. Never retain the key in a plan.
    state = st.session_state
    grant = bool(model and state.get("batch_paid") is True)

    def authorize():
        selected, key = _connection()
        if not key or selected != model:
            raise ValueError("model_changed")
        duration = background_mandate.UNTIL_REVOKED if state.get("batch_permanent") is True else state["batch_hours"]
        return background_mandate.grant(model, key, duration, confirmed=True,
                                         news_key=state.get("ew_news_investat_token"))
    try:
        state["batch_result"] = auto_launch.launch(
            chat_ui._api, plan, confirmed=True, cloud_consent=grant, grant_cloud=authorize,
            max_usd=state.get("batch_amount", 1000.), days=state.get("batch_days", 7),
            allow_short=False)
    except auto_launch.ERRORS:
        state["batch_result"] = {"error": True}


def _feedback():
    result = st.session_state.pop("batch_result", None)
    if not result:
        return
    if result.get("error"):
        st.error(tr("啟動未完成，請核對限額及帳戶狀態。", "Check the order limits and account states, then retry."))
        return
    services = {"collection": tr("新聞整理", "News processing"), "cloud": tr("宏觀研究", "Macro research")}
    items = [(services[k], v, v) for k, v in result["services"].items()]
    items += [(r["agent_name"], r["status"], r["reason"]) for r in result["traders"]]
    ok = [name + " · " + tr(*_RESULTS[code]) for name, code, _ in items if code in _RESULTS]
    issues = [name + " · " + _reason(reason) for name, code, reason in items if code not in _RESULTS]
    if ok:
        st.success("　 /　".join(ok))
    if issues:
        st.warning("　 /　".join(issues), title=tr("以下項目仍需處理", "Needs attention"))


def _worker_ok(health, kind):
    workers = health.get("forward_workers") or {}
    required = ("macro", "macro_research", "macro_news") if kind == "macro" else (kind,)
    return all(workers.get(k, {}).get("online") and not workers[k].get("delayed")
               and not workers[k].get("error") for k in required)


def _badge(row, plan):
    if row["action"] == "blocked":
        return _reason(row["reason"]), "orange"
    if row["action"] != "active":
        return (tr("已暫停", "Paused") if row["action"] == "resume" else tr("待啟動", "Ready to start")), "gray"
    if row["strategy_kind"] == "macro":
        if plan["cloud"]["state"] != "authorized":
            return tr("待授權背景研究", "Research approval needed"), "orange"
    elif not row["authorized"]:
        return tr("逐筆確認", "Manual confirmation"), "orange"
    if not _worker_ok(plan["health"], row["strategy_kind"]):
        return tr("待核對服務", "Check worker"), "orange"
    return tr("運行中", "Running"), "green"


def _card(row, plan):
    label, color = _badge(row, plan)
    macro = row["strategy_kind"] == "macro"
    with st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.text(row["agent_name"])
            st.badge(label, color=color)
        nav = row["nav"]
        value = row["capital"] if nav is None else nav
        st.metric(tr("模擬淨值", "Paper equity") if nav is not None else tr("預設本金", "Starting capital"),
                  "—" if value is None else f"US${value:,.2f}")
        st.caption(tr("帳戶尾碼", "Account ending") + " " + row["id"][-6:] + "　·　" +
                   tr("持倉", "Positions") + f" {row['positions']}　·　" + tr("待處理", "Pending") + f" {row['pending']}")
        if macro:
            st.caption(tr("分析新聞、個股及 ETF，按行情和風控決定是否交易。",
                          "Reviews news, stocks and ETFs against prices and risk limits."))
            if plan["cloud"]["state"] == "authorized":
                if plan["cloud"].get("permanent"):
                    st.caption(tr("背景研究已永久授權，可隨時撤銷", "Background research authorized until revoked"))
                else:
                    st.caption(tr("付費研究授權至 ", "Paid research through ") + _stamp(plan["cloud"]["until"]))
        elif row["authorized"]:
            short = tr("可沽空", "Shorting allowed") if row["allow_short"] else tr("只做多", "Long only")
            st.caption(tr("每筆上限 ", "Order cap ") + f"USD {row['max_usd']:,.2f} · " + short)
            st.caption(tr("授權至 ", "Approved through ") + _stamp(row["expires"]))
            if row["largest_leg"] > row["max_usd"]:
                st.warning(tr(f"計畫單筆最高 USD {row['largest_leg']:,.0f}，超額委託仍須手動確認。",
                              f"Planned orders reach USD {row['largest_leg']:,.0f}. Orders over the cap still need approval."))
        if row["awaiting_confirmation"]:
            st.warning(tr(f"有 {row['awaiting_confirmation']} 筆委託待手動確認。",
                          f"{row['awaiting_confirmation']} orders need manual approval."))
        if st.button(tr("查看交易員", "View trader"), key="auto-agent-" + row["id"], icon=":material/arrow_forward:"):
            ceo_links.go("account", {"id": row["id"], "kind": row["strategy_kind"]})
            st.rerun()


def _options(plan):
    grants = [r for r in plan["rows"] if r["needs_grant"]]
    if grants:
        st.markdown(tr("**批次授權新模擬委託**", "**Approve new paper orders**"))
        st.text(" · ".join(r["agent_name"] for r in grants))
        a, b = st.columns(2)
        a.number_input(tr("每筆最高 USD", "Per-order cap USD"), 1., 1000000., 1000., key="batch_amount")
        b.number_input(tr("有效日數", "Valid days"), 1, 90, 7, key="batch_days")
        st.caption(tr("只授權新委託做多。續期沿用較低的舊限額及較短期限。待確認委託不變。",
                      "New long orders only. Renewals keep the lower cap and shorter duration. Pending approvals stay manual."))
    model = None
    cloud = plan["cloud"]
    if cloud["state"] not in ("authorized", "unused"):
        model, _ = _connection()
        if model and cloud["state"] != "unavailable":
            budget = plan["budget"]
            st.caption(tr(f"宏觀研究使用 {model}，每輪上限 USD {budget['task']:.2f}，每日共用 USD {budget['daily']:.2f}。",
                          f"Macro research uses {model}. Task cap USD {budget['task']:.2f}, shared daily cap USD {budget['daily']:.2f}."))
            st.checkbox(tr("永久授權宏觀背景研究，直至撤銷", "Authorize background macro research until revoked"),
                        key="batch_permanent")
            st.number_input(tr("限時授權時數（選擇永久時忽略）", "Hours for limited access only"), 1, 720, 24, key="batch_hours")
            st.checkbox(tr("同意使用 Windows 加密保存金鑰，並在所選期限和預算內自動付費研究",
                           "Allow Windows-protected key storage and paid research within the selected duration and budget"),
                        key="batch_paid")
        else:
            model = None
            st.warning(tr("宏觀研究缺少可用授權，請檢查「設定 → 模型與預算」。其他交易員可照常啟動。",
                          "Check Settings → Models and budget for macro access. Other traders can start."))
    return model


def show():
    _feedback()
    plan = auto_launch.preview(chat_ui._api)
    rows = plan["rows"]
    daily = plan["collection"]
    watch = ops_supervisor.snapshot(storage_root())
    managed = watch["online"] and watch["mode"] == "managed"
    ready = sum(_badge(r, plan)[1] == "green" for r in rows)
    with st.container(border=True, key="winter-auto-batch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge(tr(f"交易員 {ready} / {len(rows)} 運行中", f"Traders running {ready} / {len(rows)}"),
                     color="green" if rows and ready == len(rows) else "gray")
            processing = daily.get("enabled") is True and daily.get("worker_online") is True
            st.badge(tr("新聞整理已啟用", "News enabled") if processing else tr("新聞整理待檢查", "Check news"),
                     color="green" if processing else "orange")
            st.badge(tr("故障監察已接管", "Recovery managed") if managed else tr("故障監察未接管", "Check recovery"),
                     color="green" if managed else "orange")
        st.caption(tr("收集新聞、整理資料，啟動或恢復下方交易員。每人一個模擬帳戶，沿用現有風控和有效授權。",
                      "Collect news and start or resume the traders below. Each keeps one paper account, risk controls and valid approvals."))
        if daily.get("enabled") is False:
            st.caption(tr("首次啟用新聞整理會開啟四個月資料保留規則。", "First use enables four-month news retention."))
        if not rows:
            st.caption(tr("尚無交易員。可以先啟動新聞整理，在模擬執行部新增交易員。",
                          "No traders yet. Start news processing or add traders in Paper execution."))
        changed = [r["agent_name"] for r in rows if r["action"] in ("start", "resume")]
        if changed:
            st.text(tr("將啟動或恢復　", "Start or resume  ") + " · ".join(changed))
        with st.form("auto_launch_batch", border=False, enter_to_submit=False, clear_on_submit=True):
            model = _options(plan)
            label = tr("授權並一鍵啟動全部", "Approve and start all") if any(r["needs_grant"] for r in rows) else tr("一鍵啟動全部", "Start all")
            st.form_submit_button(label, key="auto_start_all", type="primary", icon=":material/play_arrow:",
                                  on_click=_submit, args=(plan, model))
    for i in range(0, len(rows), 2):
        for col, row in zip(st.columns(min(len(rows)-i, 2)), rows[i:i+2]):
            with col:
                _card(row, plan)
