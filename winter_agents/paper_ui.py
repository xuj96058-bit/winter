"""Explicit paper execution controls for one authorized strategy."""
from urllib.parse import urlencode

import streamlit as st
from early_winter.workbench.i18n import tr
from . import chat_ui

PATH = "/api/v1/departments/paper"
STATES = {
    "prepared": ("已準備訊號", "Signal prepared"), "no_order": ("毋須委託", "No order required"),
    "submitting": ("待核對送單結果", "Submission pending reconciliation"),
    "unknown": ("待核對送單結果", "Submission outcome unknown"),
    "submitted": ("Futu 已接收委託", "Acknowledged by Futu"),
    "FILLED_ALL": ("全部成交", "Filled"), "FILLED_PART": ("部分成交", "Partially filled"),
    "SUBMITTED": ("等待成交", "Working order"),
}


def _action(name, **values):
    try:
        with st.spinner(tr("正在核對模擬執行紀錄…", "Checking paper execution…")):
            chat_ui._api(f"{PATH}/{name}", values)
        st.rerun()
    except (OSError, ValueError) as exc:
        st.error(str(exc))


def saved_order_versions(account, host, port, order_ids):
    """Resolve only exact broker/account/order matches in Winter's saved plans."""
    cycles = chat_ui._api("/api/v1/departments/workflow").get("paper_cycles", [])
    wanted = {str(order_id) for order_id in order_ids if order_id}
    strategies = {r["strategy_id"] for r in cycles if r.get("strategy_id") and str(r.get("order_id")) in wanted}
    matches = {}
    for strategy in strategies:
        plans = chat_ui._api(PATH + "?" + urlencode({"strategy_id": strategy}))
        for plan in plans:
            order_id = str(plan.get("order_id") or "")
            if (order_id in wanted and str(plan.get("account")) == str(account) and plan.get("host") == host
                    and str(plan.get("port")) == str(port) and plan.get("version_id")):
                matches.setdefault(order_id, set()).add(plan["version_id"])
    return {key: next(iter(found)) for key, found in matches.items() if len(found) == 1}


def show_paper_history(strategy_id, executor=None, *, prefix=""):
    plans = chat_ui._api(PATH + "?" + urlencode({"strategy_id": strategy_id}))
    if not plans:
        st.caption(tr("此策略尚無 Futu 執行紀錄。", "This strategy has no Futu execution records yet."))
        return
    indexed = {p["id"]: p for p in plans}
    selected = st.selectbox(tr("每週執行紀錄", "Weekly execution records"), list(indexed),
                            key=f"{prefix}paper-cycle-{strategy_id}", format_func=lambda i: (
                                f"{indexed[i]['signal_date']} · {indexed[i].get('version_id') or tr('版本未記錄', 'Unrecorded version')} · "
                                + chat_ui._label(STATES, indexed[i]["status"], indexed[i]["status"])))
    plan = indexed[selected]
    if plan.get("version_id"):
        st.button(tr("開啟這筆紀錄的策略版本", "Open the strategy version for this record"),
                  key=f"{prefix}paper-version-{selected}", on_click=st.session_state.update,
                  kwargs={"workspace": "策略版本", "department_requested_version": plan["version_id"]})
    st.write(tr(f"Futu 模擬帳戶 {plan['account']} · {plan['code']} · 本週目標倉位 {plan['target_pct']:g}%",
                f"Futu paper account {plan['account']} · {plan['code']} · Weekly target {plan['target_pct']:g}%"))
    st.caption(tr(f"訊號日 {plan['signal_date']}，預定開市 {plan['opens_at']}。",
                  f"Signal date {plan['signal_date']}. Scheduled open {plan['opens_at']}."))
    active = executor and (plan.get("version_id"), plan.get("authorized_at")) == (executor["version_id"], executor["authorized_at"])
    if plan["status"] == "prepared" and active:
        if st.button(tr("取得此筆模擬委託預覽", "Preview this paper order"), key=f"{prefix}paper-preview-{selected}"):
            _action("preview", plan_id=selected)
        preview = plan.get("order_preview")
        if preview:
            order = preview["terms"]
            st.write(tr("Futu 模擬限價單", "Futu paper limit order"), order["account"], order["code"],
                     order["side"], order["qty"], tr("股，限價 USD", "shares, limit USD"), order["limit_price"])
            st.caption(tr("策略版本", "Strategy version") + f" · {order['version_id']}　" +
                       tr("預估金額", "Estimated notional") + f" · USD {order['estimated_notional']:,.2f}")
            st.caption(tr("若報價或股數改變，會顯示新的預覽供再次確認。", "Changed terms require a new confirmation."))
            confirm = st.checkbox(tr("我確認以上這一筆模擬委託", "I confirm this specific paper order"),
                                  key=f"{prefix}paper-confirm-{preview['id']}")
            if st.button(tr("送出此筆模擬限價單", "Submit this paper limit order"), disabled=not confirm,
                         key=f"{prefix}paper-submit-{preview['id']}"):
                _action("submit", plan_id=selected, confirmed=True, preview_id=preview["id"])
    if "remark" in plan:
        st.write(tr(f"委託 {plan['side']} {plan['qty']} 股 · 限價 US${plan['limit_price']:,.2f} · 已成交 {plan['filled_qty']} 股",
                    f"{plan['side']} {plan['qty']} shares · Limit US${plan['limit_price']:,.2f} · {plan['filled_qty']} filled"))
        if plan.get("order_id"):
            st.caption(tr(f"Futu 委託編號 {plan['order_id']}", f"Futu order ID {plan['order_id']}"))
        if "broker_position" in plan:
            if plan.get("position_verified") is False:
                st.warning(tr("Futu 持倉與策略的成交紀錄有差異。", "Futu holdings differ from the strategy’s fill record."))
            st.write(tr(f"核對時帳戶持有 {plan['broker_position']} 股，按策略成交應持有 {plan['expected_position']} 股。",
                        f"Reconciled account position {plan['broker_position']} shares. Expected position {plan['expected_position']}."))
        if st.button(tr("核對 Futu 成交及持倉", "Reconcile Futu fills and positions"), key=f"{prefix}paper-check-{selected}"):
            _action("reconcile", plan_id=selected)


def show_paper_executor(version, executor, *, prefix=""):
    strategy = version["strategy_id"]
    st.write(tr(f"執行經理 → {version['symbol']} 策略執行 Agent · v{version['number']}",
                f"Execution manager → {version['symbol']} strategy execution agent · v{version['number']}"))
    st.caption(tr("每週收市後讀取 Futu 模擬帳戶及行情，準備下個交易日的訊號。開市後五分鐘內可手動確認限價委託，成交以 Futu 回報為準。",
                  "After the weekly close, prepare the next session’s signal using Futu quotes and the paper account. Confirm a limit order in the first five minutes after the open. Fills come from Futu."))
    with st.form(f"{prefix}paper-prepare-{strategy}"):
        host = st.text_input(tr("OpenD 主機", "OpenD host"), value=st.session_state.get("ndx_host", "127.0.0.1"))
        port = st.number_input(tr("OpenD 連接埠", "OpenD port"), min_value=1, max_value=65535,
                               value=int(st.session_state.get("ndx_port", 11111)))
        account = st.text_input(tr("Futu 美股模擬帳戶編號", "Futu US paper account ID"),
                                value=str(st.session_state.get("ndx_paper_account") or ""))
        if st.form_submit_button(tr("連線並準備本週訊號", "Connect and prepare weekly signal")):
            _action("prepare", version_id=version["id"], authorized_at=executor["authorized_at"],
                    host=host.strip(), port=port, account=account.strip())
    show_paper_history(strategy, executor, prefix=prefix)
