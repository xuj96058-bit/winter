"""Futu simulation and dedicated local accounts for forward strategy testing."""
from pathlib import Path
from time import monotonic

import streamlit as st

from . import execution_status_ui, forward_monitor, vibe_paper_desk as desk, vibe_paper_ui as paper_ui, vibe_reports
from .chat_ui import tr


def _choose_strategy_source(page, removed_id=None):
    from early_winter.workbench.navigation import navigate_main

    st.session_state.pop("sim_agent_action", None)
    navigate_main(page)
    if page == "策略開發部":
        st.session_state["department-strategy-section"] = "strategies"
        st.session_state["strategydept-scope-strategy"] = "removed" if removed_id else "active"
        st.session_state["dept-strategy-search"] = ""
        if removed_id:
            st.session_state["dept-strategy-id"] = removed_id
    else:
        from .chat_ui import _open_factor
        _open_factor(None)
        st.session_state.update(zoo_view="catalog", zoo_query="", zoo_group="all", zoo_local=True)


def _assign(records):
    from .strategy_library import removed

    assigned_kinds = {row.get("strategy_kind") for row in records}
    families = {"vibe": tr("Vibe 因子", "Vibe factors")}
    if "ndxbots" not in assigned_kinds:
        families["ndxbots"] = "NDXBots"
    if "macro" not in assigned_kinds:
        families["macro"] = tr("宏觀新聞策略", "Macro news strategy")
    if len(families) > 1:
        family = st.segmented_control(tr("策略來源", "Strategy source"), list(families),
                                      default="vibe", key="sim_strategy_source", required=True,
                                      format_func=families.get)
        if family == "macro":
            from . import macro_paper
            with st.form("sim_assign_macro"):
                name = st.text_input(tr("Agent 名稱", "Agent name"), value="宏觀投資交易員",
                                     key="sim_macro_name", max_chars=64)
                st.write(tr("按規則摘錄新聞原文，經授權的雲端研究提出想法，按策略與風控計畫自動模擬成交。",
                            "Rules extract source passages. Authorized cloud research informs strategy and risk plans for automatic paper fills."))
                with st.container(horizontal=True):
                    add = st.form_submit_button(tr("建立 Agent", "Create agent"), key="sim_create_macro", type="primary")
                    st.form_submit_button(tr("取消", "Cancel"), on_click=st.session_state.pop, args=("sim_agent_action", None))
            if add:
                try:
                    rec = macro_paper.create(name=name.strip())
                except paper_ui._ERRORS as exc:
                    st.error(paper_ui._local(exc))
                    return
                st.session_state.pop("sim_agent_action", None)
                st.session_state["vp_target_candidate"] = rec["id"]
                st.rerun()
            return
        if family == "ndxbots":
            with st.form("sim_assign_ndxbots"):
                name = st.text_input(tr("Agent 名稱", "Agent name"), value="趨勢交易員eren",
                                     key="sim_ndxbots_name", max_chars=64)
                st.write(tr("股票範圍：Nasdaq-100 與 S&P 500 成分股聯集", "Universe: Nasdaq-100 and S&P 500 constituents"))
                with st.container(horizontal=True):
                    add = st.form_submit_button(tr("建立 Agent", "Create agent"), key="sim_create_ndxbots", type="primary")
                    st.form_submit_button(tr("取消", "Cancel"), on_click=st.session_state.pop, args=("sim_agent_action", None))
            if add:
                try:
                    rec = desk.create_ndxbots_agent(name=name.strip())
                except paper_ui._ERRORS as exc:
                    st.error(paper_ui._local(exc))
                    return
                st.session_state.pop("sim_agent_action", None)
                st.session_state["vp_target_candidate"] = rec["id"]
                st.rerun()
            return
    assigned = {row["report_id"] for row in records}
    archived = removed("strategy")
    saved = vibe_reports.history()
    studies = {r["id"]: r for r in saved if r["id"] not in assigned and r["id"] not in archived}
    if not studies:
        available_to_restore = [r["id"] for r in saved if r["id"] in archived and r["id"] not in assigned]
        if available_to_restore:
            count = len(available_to_restore)
            st.info(tr(f"目前沒有可分配的策略。策略庫的「已移除」中有 {count} 個尚未分配的 Vibe 因子回測版本。",
                       f"No strategies are available to assign. The strategy library has {count} unassigned Vibe factor backtest version(s) under Removed."))
        elif saved:
            st.info(tr("策略庫內可用的 Vibe 因子回測版本都已分配給執行 Agent。",
                       "All available Vibe factor backtest versions already have an execution agent."))
        else:
            st.info(tr("目前尚未保存 Vibe 因子回測版本。", "No Vibe factor backtest versions have been saved yet."))
        st.caption(tr("建立新策略時，可前往 Vibe 因子研究選擇因子，按「執行並保存因子比較」。",
                      "To create a new strategy, choose a factor in Vibe factor research and select Run and save factor comparison."))
        with st.container(horizontal=True):
            st.button(tr("前往 Vibe 因子研究", "Open Vibe factor research"), key="sim_open_factor_research",
                      on_click=_choose_strategy_source, args=("Vibe 因子研究",))
            st.button(tr("前往策略庫", "Open strategy library"), key="sim_open_strategy_library",
                      on_click=_choose_strategy_source, args=("策略開發部", next(iter(available_to_restore), None)))
            st.button(tr("返回 Agent 清單", "Back to agents"), key="sim_back_to_agents",
                      on_click=st.session_state.pop, args=("sim_agent_action", None))
        return
    with st.form("sim_assign_strategy"):
        name = st.text_input(tr("Agent 名稱（選填）", "Agent name (optional)"), max_chars=64,
                             key="sim_new_agent_name", placeholder=tr("預設使用策略名稱及版本", "Defaults to the strategy name and version"))
        source = st.selectbox(tr("策略版本", "Strategy version"), list(studies), key="sim_assignment_report",
                              format_func=lambda key: f"{studies[key]['factor_id']} · {studies[key]['start']} – {studies[key]['end']} · {key[:14]}")
        supervised = st.toggle(tr("風控部門監管", "Risk department supervision"), value=True,
                               key="sim_new_risk", help=_risk_help())
        with st.container(horizontal=True):
            submit = st.form_submit_button(tr("建立 Agent", "Create agent"), key="sim_create_agent", type="primary")
            st.form_submit_button(tr("取消", "Cancel"), key="sim_cancel_add_agent",
                                  on_click=st.session_state.pop, args=("sim_agent_action", None))
    if submit:
        with st.spinner(tr("正在準備策略與帳戶…", "Preparing the strategy and account…")):
            try:
                rec = desk.prepare_realtime(source, risk_supervision=supervised, name=name.strip() or None)
            except paper_ui._ERRORS as exc:
                st.error(paper_ui._local(exc))
                return
        st.session_state.pop("sim_agent_action", None)
        st.session_state["vp_target_candidate"] = rec["id"]
        st.session_state["sim_agent_notice"] = tr("已新增執行 Agent。", "Execution agent added.")
        st.rerun()


def _confirm_delete(selected):
    account_id = selected["id"]
    st.warning(tr("將刪除執行 Agent", "Delete execution agent") + "　" + selected["agent_name"],
               icon=":material/warning:")
    st.caption(tr("專屬虛擬帳戶", "Dedicated virtual account") + "　" + account_id)
    if selected.get("strategy_kind") == "macro":
        st.write(tr("空倉時可移除此 Agent。待入場計畫會停止，已開立的模擬帳戶會保留紀錄。",
                    "Remove this agent when flat. Pending entries stop and the existing paper ledger is retained."))
    elif selected.get("strategy_kind") == "ndxbots":
        st.write(tr("空倉且已確認的委託全部結算後，可移除此 Agent。已開立的模擬帳戶會保留帳本。",
                    "You can remove this agent once the account is flat and its confirmed orders have settled. The paper ledger is retained."))
    else:
        st.write(tr("刪除後會停止此 Agent 並從清單移除。已開立的帳戶會保留歷史紀錄，已於開市生效的委託會完成結算。",
                    "Deleting stops this agent and removes it from the list. Opened accounts retain their history. Orders already in effect at the market open will settle."))
    with st.container(horizontal=True):
        confirm = st.button(tr("確認刪除", "Confirm deletion"), key="sim_confirm_delete_" + account_id, type="primary")
        st.button(tr("取消", "Cancel"), key="sim_cancel_delete_agent", on_click=st.session_state.pop,
                  args=("sim_agent_action", None))
    if confirm:
        try:
            result = desk.delete_realtime_agent(account_id, st.session_state["sim_delete_revision"])
        except paper_ui._ERRORS as exc:
            st.error(tr("刪除失敗", "Deletion failed") + "　" + account_id + "　" + paper_ui._local(exc))
            st.session_state["sim_delete_revision"] = selected["revision"]
            return
        st.session_state.pop("sim_agent_action", None)
        st.session_state.pop("vp_target_candidate", None)
        notice = tr("已刪除執行 Agent", "Execution agent deleted") + "　" + selected["agent_name"]
        if result.get("settlement_pending"):
            notice += tr("。已生效的委託將在收市行情更新後結算。", ". Orders in effect will settle when closing prices arrive.")
        st.session_state["sim_agent_notice"] = notice
        st.rerun()


def _risk_help():
    return tr("開啟時，此策略須通過風控審查並遵守部門限額。關閉時，此帳戶可獨立測試策略。切換監管會撤銷此帳戶的自動模擬授權。",
              "Supervised strategies require risk approval and follow department limits. Turn supervision off for independent testing. Changing it revokes the account’s automatic paper mandate.")


def _save_supervision(account_id, revision, widget_key):
    try:
        desk.set_risk_supervision(account_id, revision, st.session_state[widget_key])
    except paper_ui._ERRORS as exc:
        st.session_state["sim_risk_error"] = paper_ui._local(exc)
        st.session_state.pop(widget_key, None)


def _switch_agent(row, widget_key):
    st.session_state.pop("sim_start_request", None)
    kind = row["strategy_kind"]
    if kind == "macro":
        from . import macro_paper as service
    elif kind == "ndxbots":
        from . import ndxbots_paper_desk as service
    else:
        service = desk
    try:
        if not st.session_state[widget_key]:
            service.pause(row["id"], row["revision"])
        elif row["state"] in ("paused", "stopped"):
            service.resume(row["id"], row["revision"], confirmed=True)
        elif kind == "macro":
            service.start(row["id"], row["revision"], confirmed=True)
        else:
            st.session_state["sim_start_request"] = (row["id"], row["revision"])
    except paper_ui._ERRORS as exc:
        st.session_state["sim_switch_error"] = paper_ui._local(exc)


def _start_prompt(row):
    account_id, revision = st.session_state["sim_start_request"]
    if account_id != row["id"] or row["state"] not in ("configured", "passed", "proposed", "blocked"):
        st.session_state.pop("sim_start_request", None)
        return
    native = row["strategy_kind"] == "ndxbots"
    if native:
        from ndxbots.config import load_settings
        from . import ndxbots_paper_desk
        capital = load_settings().initial_cash
    else:
        capital = desk.get(account_id)["candidate"]["capital"]
    with st.container(border=True):
        st.write(tr(f"啟動「{row['agent_name']}」並以 US${capital:,.2f} 虛擬本金開始實時測試？",
                    f"Start {row['agent_name']} with US${capital:,.2f} in paper funds?"))
        with st.container(horizontal=True):
            confirm = st.button(tr("確認啟動模擬帳戶", "Confirm start of paper account"), key="sim_switch_start", type="primary")
            st.button(tr("取消", "Cancel"), key="sim_switch_cancel",
                      on_click=st.session_state.pop, args=("sim_start_request", None))
    if confirm:
        st.session_state.pop("sim_start_request", None)
        if native:
            paper_ui._act(ndxbots_paper_desk.start, account_id, revision, confirmed=True)
        else:
            paper_ui._act(desk.authorize, account_id, "forward_paper", revision, confirmed=True)


def _execution_switch(row):
    enabled = row["state"] == "active" and not row.get("end_after_fill")
    locked = (row.get("end_after_fill") or row.get("safety_lock") or row.get("supervision_block_reason")
              or row["state"] == "completed"
              or (row["state"] in ("proposed", "blocked") and row.get("risk_supervision", True)))
    key = "sim_run_" + row["id"]
    st.session_state[key] = bool(enabled)
    with st.container(key="sim_execution_switch", width="content"):
        label = tr("執行開關 · 開", "Execution switch · On") if enabled else tr("執行開關 · 關", "Execution switch · Off")
        st.toggle(label, key=key, disabled=bool(locked), on_change=_switch_agent, args=(row, key),
                  help=tr("左綠為開，右紅為關。關閉會暫停此 Agent，保留模擬帳戶與持倉。",
                          "Green on the left is on. Red on the right is off. Pausing keeps the paper account and its positions."))


def _change_selection():
    st.session_state.pop("sim_agent_action", None)
    st.session_state.pop("sim_start_request", None)


def _execution_snapshot(rows):
    workers = execution_status_ui.worker_status() if any(r["state"] == "active" for r in rows) else {}
    histories = {r["id"]: forward_monitor.status(r["id"]) or {} for r in rows if r["mode"] == "forward_paper"}
    statuses = {r["agent_id"]: execution_status_ui.run_status(r, workers, histories.get(r["id"], {})) for r in rows}
    revisions = {r["id"]: r["revision"] for r in rows}
    return statuses, histories, revisions


@st.fragment(run_every="15s")
def _watch_execution(snapshot, rendered_at):
    # The initial fragment render already has the parent's fresh snapshot.
    if monotonic() - rendered_at >= 1 and _execution_snapshot(desk.realtime_records()) != snapshot:
        st.rerun()


def _agent_settings(row):
    with st.popover(tr("Agent 設定", "Agent settings"), icon=":material/settings:"):
        account_id = row["id"]
        with st.form("sim_name_" + account_id):
            current = row["agent_name"]
            name = st.text_input(tr("Agent 名稱", "Agent name"), value="" if current.startswith("#") else current,
                                 placeholder=current, max_chars=64)
            save = st.form_submit_button(tr("儲存名稱", "Save name"))
        if save:
            paper_ui._act(desk.name_agent, account_id, row["revision"], name)
        st.text(tr("專屬虛擬帳戶", "Dedicated virtual account") + "　" + account_id)
        st.text(tr("Agent 編號", "Agent ID") + "　" + row["agent_id"])
        st.text(tr("策略版本", "Strategy version") + "　" + row["strategy_version"])


def _agent_actions(rows, selected):
    with st.container(horizontal=True, vertical_alignment="center"):
        if rows:
            enabled = sum(r["state"] == "active" and not r.get("end_after_fill") for r in rows)
            st.caption(tr(f"執行 Agent · 共 {len(rows)} 個，已啟用 {enabled} 個",
                          f"Execution agents · {enabled} of {len(rows)} enabled"))
        st.button(tr("新增執行 Agent", "Add execution agent"), key="sim_add_agent", icon=":material/person_add:",
                  type="secondary" if selected else "primary",
                  on_click=st.session_state.update, kwargs={"sim_agent_action": "add"})
        st.button(tr("刪除執行 Agent", "Delete execution agent"), key="sim_delete_agent", icon=":material/person_remove:",
                  type="tertiary", disabled=selected is None, on_click=st.session_state.update,
                  kwargs={"sim_agent_action": selected["id"] if selected else None,
                          "sim_delete_revision": selected["revision"] if selected else None})


def _local_agents():
    rows = desk.realtime_records()
    if notice := st.session_state.pop("sim_agent_notice", None):
        st.success(notice)
    agents = {row["agent_id"]: row for row in rows}
    target = st.session_state.pop("vp_target_candidate", None)
    linked = next((row for row in rows if row["id"] == target), None)
    if linked:
        st.session_state["sim_agent"] = linked["agent_id"]
    elif st.session_state.get("sim_agent") not in agents:
        st.session_state.pop("sim_agent", None)
    selected = None
    if agents:
        snapshot = _execution_snapshot(rows)
        statuses, histories, _ = snapshot
        if not st.session_state.get("sim_agent_action"):
            _watch_execution(snapshot, monotonic())
        sources = {"vibe_factor": tr("Vibe 因子", "Vibe factors"), "ndxbots": "NDXBots",
                   "macro": tr("宏觀新聞", "Macro news")}
        labels = {key: " · ".join((row["agent_name"], sources.get(row["strategy_kind"], row["strategy_kind"]),
                                    statuses[key][0])) for key, row in agents.items()}
        if st.session_state.get("sim_agent") in agents:
            # Streamlit serializes selectbox values as labels. Re-send the stable Agent ID
            # when a translated name or a live status changes between renderings.
            st.session_state["sim_agent"] = st.session_state["sim_agent"]
        st.html(execution_status_ui.SWITCH_STYLE)
        with st.container(border=True):
            with st.container(key="sim_execution_selector", horizontal=True, vertical_alignment="center"):
                agent = st.selectbox(tr("選擇執行 Agent", "Select execution agent"), list(agents), key="sim_agent",
                                     format_func=labels.get, on_change=_change_selection, label_visibility="collapsed")
                selected = agents[agent]
                _execution_switch(selected)
                if not st.session_state.get("sim_agent_action"):
                    _agent_settings(selected)
            _agent_actions(rows, selected)
        if message := st.session_state.pop("sim_switch_error", None):
            st.error(message)
        if st.session_state.get("sim_start_request"):
            _start_prompt(selected)
    else:
        if not st.session_state.get("sim_agent_action"):
            st.info(tr("尚未建立執行 Agent。", "No execution agents yet."))
        _agent_actions(rows, selected)
    action = st.session_state.get("sim_agent_action")
    if action == "add":
        _assign(rows)
        return
    if selected is None:
        return
    if action == selected["id"]:
        _confirm_delete(selected)
        return
    account_id = selected["id"]
    native = selected.get("strategy_kind") == "ndxbots"
    if selected["strategy_kind"] == "macro":
        from .macro_agent_ui import show_account
        show_account(desk.get(account_id), statuses[agent], histories.get(account_id, {}))
        return
    if native:
        from .ndxbots_agent_ui import show_agent
        show_agent(account_id, status=statuses[agent], health=histories.get(account_id, {}))
        return
    _account_panel(desk.get(account_id), statuses[agent], histories.get(account_id, {}))


def _account_panel(rec, status, health):
    account_id, revision = rec["id"], rec["revision"]
    risk_key = f"sim_risk_{account_id}_{revision}"
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown("**" + tr("策略", "Strategy") + "**　" + rec["factor_id"], width="stretch")
        execution_status_ui.show_status(status)
        st.toggle(tr("風控部門監管", "Risk department supervision"), value=rec.get("risk_supervision", True),
                  key=risk_key, help=_risk_help(), on_change=_save_supervision, args=(account_id, revision, risk_key))
    st.caption(tr("來源回測", "Source backtest") + f" · {rec['start']} – {rec['end']}　"
               + tr("按美股日線更新，每週或每月調倉。未獲自動授權的委託須於開市前逐筆確認。",
                    "Updates use US daily bars with weekly or monthly rebalancing. Confirm orders outside the automatic mandate before the open."))
    if error := st.session_state.pop("sim_risk_error", None):
        st.error(error)
    if reason := rec.get("supervision_block_reason"):
        st.warning(paper_ui._local(reason))
        if st.button(tr("重新檢查風控狀態", "Recheck risk supervision"), key="sim_recheck_" + account_id):
            paper_ui._act(desk.set_risk_supervision, account_id, revision, True)
    if rec.get("account"):
        if health.get("last_success_at"):
            st.caption(tr("上次成功檢查行情", "Last successful market data check") + "　" + health["last_success_at"])
        if health.get("error"):
            st.warning(tr("行情更新失敗", "Market data update failed") + "　" + paper_ui._local(health["error"]))
    paper_ui._execution(desk, rec, department=True)


def _futu():
    from early_winter.workbench.broker import render_broker
    from .department_ui import show_department
    from .paper_ui import saved_order_versions

    views = {"account": tr("Futu 帳戶與委託", "Futu account and orders"),
             "executor": tr("策略執行紀錄", "Strategy execution records")}
    st.session_state.setdefault("futu_workspace", "account")
    view = st.segmented_control(tr("Futu 模擬帳本", "Futu paper ledger"), list(views),
                                required=True, key="futu_workspace", format_func=views.get)
    if view == "executor":
        show_department("行情與執行")
    else:
        render_broker("行情與執行", Path(__file__).resolve().parents[1] / "engine",
                      department_view=True, paper_version_lookup=saved_order_versions)


def show_simulation_department():
    views = {"realtime": tr("實時測試", "Real-time testing"), "Futu": "Futu"}
    if st.session_state.get("sim_venue") not in views:
        st.session_state["sim_venue"] = "realtime"
    try:
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            venue = st.segmented_control(tr("執行部檢視", "Execution view"), list(views), format_func=views.get,
                                         required=True, key="sim_venue", label_visibility="collapsed")
            unattended = venue == "realtime" and st.toggle(
                tr("無人值守管理", "Manage automation"), key="sim_unattended_control",
                help=tr("切換至運行狀態、模擬授權及帳本。此開關只改變檢視。", "View worker health, paper mandates and ledgers. This switch only changes the view."))
        if unattended:
            from . import automation_ui
            automation_ui.show()
        elif venue == "Futu":
            _futu()
        else:
            _local_agents()
    except paper_ui._ERRORS as exc:
        st.error(paper_ui._local(exc))
