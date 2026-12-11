"""Local strategy versions, risk decisions and Futu paper strategy handoffs."""
from uuid import uuid4

import streamlit as st

from . import chat_ui
from . import portfolio_draft
from .chat_ui import output_language, tr


API = "/api/v1/departments/workflow"
STATES = {
    "tested": ("已回測", "Backtested"), "selected": ("已保存候選", "Saved candidate"),
    "approved": ("已批准", "Approved"), "rejected": ("退回修訂", "Returned for revision"),
}
ACTIONS = {
    "backtested": ("完成本機回測", "Completed local backtest"), "selected": ("已保存候選版本", "Saved candidate version"),
    "approved": ("批准版本", "Approved version"), "rejected": ("退回修訂", "Returned version"),
    "authorized": ("授權模擬執行", "Authorized paper execution"), "replaced": ("切換版本", "Replaced version"),
    "deactivated": ("停用執行 Agent", "Deactivated execution agent"),
}
DEPARTMENTS = {
    "策略版本": ("strategy", ("策略開發經理", "Strategy development manager")),
    "策略執行": ("execution", ("執行經理", "Execution manager")),
    "行情與執行": ("execution", ("執行經理", "Execution manager")),
}


def restore_strategy_page(state):
    """Consume selections recorded by the former strategy and Vibe tool menus once."""
    mode = state.pop("qlib_department_mode", None)
    if state.get("workspace") == "策略版本" and mode:
        state["workspace"] = {"scenarios": "Qlib 分段與成本比較", "factors": "Vibe 因子研究",
                              "daily": "策略待辦", "paper": "模擬策略提案"}.get(mode, "策略版本")
    elif state.get("workspace") == "Vibe-Trading":
        mode = state.pop("vibe_mode", None)
        state["workspace"] = "Qlib 分段與成本比較" if mode == "qlib" else "Vibe 因子研究"
        if mode == "web":
            state["zoo_view"] = "web"


def _strategy_name(version):
    if version.get("method") == portfolio_draft.METHOD:
        return tr("Qlib · 板塊輪動首三名", "Qlib · Sector rotation top three")
    label = version["symbol"]
    spec = version.get("rule_spec")
    if spec:
        names = {"sma_cross": tr("均線交叉", "SMA cross"), "macd_divergence": tr("MACD 背離", "MACD divergence"),
                 "relative_return": tr("相對回報", "Relative return"), "expression": tr("自訂公式", "Custom formula")}
        kinds = dict.fromkeys([spec["entry"]["kind"], spec["exit"]["kind"]])
        label += " · " + " / ".join(names[kind] for kind in kinds)
    return label


def _version_label(version):
    return f"{_strategy_name(version)} · v{version['number']} · {version['target_pct']:g}% · {tr(*STATES[version['state']])}"


def _action(action, payload, success):
    chat_ui._api(f"{API}/{action}", payload)
    st.session_state["winter_workflow_notice"] = success
    st.rerun()


def _open_backtest_chat(cid):
    st.session_state.update(workspace="Agent 對話", agent_conversation_mode="A5", winter_agent_route="auto")
    if cid:
        st.query_params["conversation"] = cid
    else:
        st.query_params.pop("conversation", None)


def _backtest_form():
    from .a1 import SECTORS
    st.subheader(tr("本機回測", "Local backtest"), anchor=False)
    st.caption(tr("選擇行業 ETF，以十個交易日的動能與 SPY 比較。可調整倉位或成本，再測同一策略。",
                  "Select a sector ETF to test ten-session momentum against SPY. Change the allocation or costs to test another version."))
    with st.form("department_backtest"):
        first, second = st.columns(2)
        symbol = first.selectbox(tr("行業 ETF", "Sector ETF"), sorted(SECTORS), key="department_symbol")
        target = second.number_input(tr("策略目標倉位（%）", "Target allocation (%)"), 0.01, 100.0, 20.0,
                                     step=1.0, key="department_target")
        fees, slip = st.columns(2)
        commission = fees.number_input(tr("單邊佣金（基點）", "Commission per side (bps)"), 0.0, 100.0, 5.0)
        slippage = slip.number_input(tr("單邊滑價（基點）", "Slippage per side (bps)"), 0.0, 100.0, 5.0)
        submitted = st.form_submit_button(tr("執行本機回測", "Run local backtest"), type="primary", icon=":material/timeline:")
    if submitted:
        question = tr(f"回測 {symbol} 相對 SPY 的十日動能", f"Backtest {symbol} 10-day momentum relative to SPY")
        cid = st.session_state.get("department_backtest_chat")
        if not cid:
            cid = chat_ui._api("/api/v1/conversations", {"title": tr("策略開發部 · 本機回測", "Strategy development · Local backtests")})["id"]
            st.session_state["department_backtest_chat"] = cid
        job = chat_ui._api("/api/v1/jobs", {
            "conversation_id": cid, "question": question, "route": "a3", "request_id": uuid4().hex,
            "options": {"target_pct": target, "commission_bps": commission, "slippage_bps": slippage,
                        "allow_paid": False, "output_language": output_language()},
        })
        st.session_state["department_backtest_job"] = job["id"]
        st.rerun()
    if job_id := st.session_state.get("department_backtest_job"):
        job = chat_ui._api("/api/v1/jobs/" + job_id)
        if job["status"] in ("running", "queued"):
            st.info(tr("策略開發部正在處理本機回測。", "Strategy development is processing the local backtest."))
            st.button(tr("更新回測進度", "Refresh backtest status"), icon=":material/refresh:")
        elif job["status"] != "completed":
            st.error(chat_ui._role_text(job.get("error") or tr("本次回測未完成。", "This backtest did not finish.")))
        else:
            st.success(tr("本次回測已完成。", "This backtest is complete."))
        st.button(tr("在助手查看逐筆回測紀錄", "View the backtest in the assistant"), icon=":material/chat:",
                  on_click=_open_backtest_chat, args=(job["conversation_id"],))


def _open_portfolio_draft():
    cid = chat_ui._api("/api/v1/conversations", {"title": tr("Qlib · 每週板塊輪動", "Qlib · Weekly sector rotation")})["id"]
    chat_ui._api("/api/v1/jobs", {
        "conversation_id": cid, "question": tr(*portfolio_draft.PRESET), "route": "a3",
        "request_id": "sector-rotation-draft",
        "options": {"allow_paid": False, "output_language": output_language()},
    })
    _open_backtest_chat(cid)


def _version_rows(versions):
    return [{
        tr("策略", "Strategy"): _strategy_name(v), tr("版本", "Version"): f"v{v['number']}",
        tr("開始", "Start"): v.get("start"), tr("結束", "End"): v.get("end"),
        tr("目標倉位 %", "Target %"): v["target_pct"], tr("留出期回報 %", "Holdout return %"): v["holdout_return_pct"],
        **({tr("全期回報 %", "Full return %"): v["full_return_pct"]} if "full_return_pct" in v else {}),
        tr("最差回撤 %", "Worst drawdown %"): v["worst_drawdown_pct"], tr("狀態", "Status"): tr(*STATES[v["state"]]),
    } for v in versions]


def _select_version(versions, label, key):
    indexed = {v["id"]: v for v in versions}
    requested = st.session_state.get("department_requested_version")
    if requested in indexed:
        st.session_state[key] = st.session_state.pop("department_requested_version")
    version_id = st.selectbox(label, list(indexed), key=key, format_func=lambda value: _version_label(indexed[value]))
    return indexed[version_id]


def _strategy(versions):
    with st.expander(tr("建立策略版本", "Create a strategy version"), expanded=not versions):
        st.button(tr("向助手描述自己的買賣條件", "Describe your buy and sell rules to the assistant"),
                  icon=":material/chat:", on_click=_open_backtest_chat, args=("",))
        st.button(tr("建立 Qlib 板塊輪動草稿（每週首三名）", "Draft a Qlib sector rotation (weekly top three)"),
                  icon=":material/timeline:", on_click=_open_portfolio_draft)
        _backtest_form()
    if not versions:
        st.info(tr("完成第一輪本機回測後，可在這裡比較策略版本。", "Complete a local backtest to see its strategy version here."))
        return
    version = _select_version(versions, tr("檢視版本", "Inspect version"), "department_candidate")
    if version.get("method") == portfolio_draft.METHOD:
        st.write(tr(*portfolio_draft.PRESET))
        returns = version["comparison_returns"]
        st.write(tr("全期扣成本回報", "Full-period net returns"))
        st.write(tr("每週首三名", "Weekly top three") + f" {returns['ranked_top3']:+.2f}% · "
                 + tr("全體等權買入持有", "Buy and hold all eleven") + f" {returns['equal_hold']:+.2f}% · "
                 + tr("全體每週等權", "Weekly equal weight, all eleven") + f" {returns['equal_weekly']:+.2f}%")
    elif spec := version.get("rule_spec"):
        from .strategy_rules import describe_condition
        st.write(tr("買入條件", "Buy rule") + " · " + describe_condition(spec["entry"], output_language()))
        st.write(tr("賣出條件", "Sell rule") + " · " + describe_condition(spec["exit"], output_language()))
    elif version.get("method") == "sector_relative_strength_v1":
        from .a1 import price_rule
        st.write(price_rule(version["symbol"], output_language())["description"])
    if version.get("report_id"):
        st.caption(tr("來源研報 ", "Source report ") + version["report_id"])
        if version.get("report_revision_id"):
            st.caption(tr("研報版本 ", "Report revision ") + version["report_revision_id"])
    elif version.get("draft_job_id"):
        st.caption(tr("來源草稿 ", "Source draft ") + version["draft_job_id"])
        if st.button(tr("查看來源草稿", "Read source draft"), key="strategy-draft-" + version["id"]):
            job = chat_ui._api("/api/v1/jobs/" + version["draft_job_id"])
            draft = ((job or {}).get("result") or {}).get("strategy_draft") or {}
            if draft.get("draft_job_id") == version["draft_job_id"]:
                st.markdown(draft.get("markdown") or draft.get("summary") or "")
                if draft.get("report_context"):
                    chat_ui._show_report_origin(draft["report_context"])
            else:
                st.info(tr("這版草稿目前無法讀取。", "This draft revision is unavailable."))
    else:
        st.caption(tr("來源為本輪回測指令，可在原對話核對。", "The source is the backtest request in the original conversation."))
    if version.get("report_id") and st.button(tr("查看來源研報", "Read source report"), key="strategy-report-" + version["id"]):
        run = chat_ui._api("/api/v1/jobs/" + version["job_id"])
        source = ((run or {}).get("result") or {}).get("a3") or {}
        context = source.get("report_context") or {}
        if context.get("revision_id") == version.get("report_revision_id") and context.get("report_id") == version["report_id"]:
            chat_ui._show_report_origin(context)
        else:
            report_job = chat_ui._api("/api/v1/jobs/" + run["report_job_id"]) if (run or {}).get("report_job_id") else run
            report = ((report_job or {}).get("result") or {}).get("a1") or {}
            if report.get("id") == version["report_id"] and report.get("revision_id") == version.get("report_revision_id"):
                st.markdown(report.get("markdown") or report.get("summary") or "")
            else:
                st.info(tr("未能讀取這版研報，可在原回測對話核對來源。", "This report revision is unavailable. Open the original backtest conversation to inspect its source."))
    related = [v for v in versions if v["strategy_id"] == version["strategy_id"]]
    st.dataframe(_version_rows(related), hide_index=True, alt=tr("所選策略歷次回測與版本狀態", "Backtest history and version status for the selected strategy"))
    st.caption(tr(f"同一策略已完成 {version['round_count']} 輪不同回測。", f"This strategy has {version['round_count']} distinct backtests."))
    runs = version.get("backtest_jobs") or [version["job_id"]]
    selected_run = version["job_id"]
    if len(runs) > 1:
        labels = {job_id: tr(f"第 {i} 次", f"Run {i}") + " · " + job_id for i, job_id in enumerate(runs, start=1)}
        selected_run = st.selectbox(tr("此版本的回測紀錄", "Runs of this version"), runs, format_func=labels.get,
                                    key="strategy-runs-" + version["id"])
    if st.button(tr("查看此版本的回測對話", "Open this version’s backtest conversation"), icon=":material/chat:",
                 key="department_backtest_source"):
        job = chat_ui._api("/api/v1/jobs/" + selected_run)
        if job and job.get("conversation_id"):
            _open_backtest_chat(job["conversation_id"])
            st.rerun()
        st.info(tr("這次回測的原對話目前無法讀取。", "The original conversation for this run is unavailable."))
    if version["state"] == "tested":
        if st.button(tr("保存為候選版本", "Save candidate version"), type="primary",
                     disabled=version["round_count"] < 2, help=tr("至少完成兩輪不同的本機回測。", "Requires at least two distinct local backtests.")):
            _action("select_candidate", {"version_id": version["id"]}, tr("已保存候選版本。", "Candidate version saved."))
    if version["state"] in ("tested", "selected"):
        st.caption(tr("此類版本可保存為候選。正式模擬送審適用於可核對的已保存 Vibe 因子提案。",
                      "This version can be saved as a candidate. Formal paper review is available for eligible saved Vibe factor proposals."))


def _execution(versions, executors):
    active_ids = {ex["version_id"] for ex in executors}
    st.subheader(tr("策略執行 Agent", "Strategy execution agents"))
    if not executors:
        st.caption(tr("尚未啟用執行 Agent。", "No execution agents are enabled."))
        return
    agents = {ex["strategy_id"]: ex for ex in executors}
    by_id = {v["id"]: v for v in versions}
    requested = st.session_state.get("department_requested_version")
    if requested in active_ids:
        st.session_state["department_active"] = by_id[requested]["strategy_id"]
        st.session_state.pop("department_requested_version")
    strategy = st.selectbox(tr("已啟用策略", "Enabled strategy"), list(agents), key="department_active",
                            format_func=lambda key: _version_label(by_id[agents[key]["version_id"]]))
    agent = agents[strategy]
    from .paper_ui import show_paper_executor
    show_paper_executor(by_id[agent["version_id"]], agent)
    if st.button(tr("停用這個策略的執行 Agent", "Deactivate this strategy’s execution agent")):
        _action("deactivate", {"strategy_id": strategy, "version_id": agent["version_id"]},
                tr("已停用策略執行 Agent。", "The strategy’s execution agent was deactivated."))


def _leave_linked_version(destination=None):
    st.session_state.pop("department_handoff_page", None)
    if destination is None:
        st.session_state.pop("department_requested_version", None)
    else:
        st.session_state["workspace"] = destination
        if destination == "行情與執行":
            st.session_state["futu_workspace"] = "executor"


def show_linked_version(page):
    """Keep a saved Commander version separate from factor proposals and accounts."""
    if st.session_state.get("department_handoff_page") != page:
        return False
    identifier = st.session_state.get("department_requested_version")
    st.subheader(tr("助手交接的策略版本", "Strategy version from the assistant"))
    try:
        snapshot = chat_ui._api(API)
        row = next((v for v in snapshot["versions"] if v["id"] == identifier), None)
        if row:
            st.write(_version_label(row))
            st.caption(tr("策略版本", "Strategy version") + " · " + identifier)
            for reason in (row.get("review") or {}).get("reasons", []):
                st.write(f"{reason['code']} · {reason['actual_pct']:g}% / {reason['limit_pct']:g}%")
            if row.get("state") == "selected":
                st.info(tr("這版已保存為一般候選。可查看原回測與版本紀錄。",
                           "This version is saved as a candidate. Its backtest and version record are available."))
            st.button(tr("查看原策略版本", "View original strategy version"), key="dept_open_source_version",
                      on_click=_leave_linked_version, args=("策略版本",))
            if any(ex.get("version_id") == identifier for ex in snapshot.get("executors", [])):
                st.button(tr("查看此版本的 Futu 模擬紀錄", "View this version’s Futu paper record"),
                          on_click=_leave_linked_version, args=("行情與執行",))
        else:
            st.info(tr(f"找不到指定的策略版本 {identifier}。", f"The requested strategy version {identifier} is unavailable."))
    except (ValueError, OSError) as error:
        st.warning(str(error))
    st.button(tr("返回提案清單", "Return to proposals"), key="dept_leave_handoff", on_click=_leave_linked_version)
    return True


def show_department(page):
    if notice := st.session_state.pop("winter_workflow_notice", None):
        st.success(notice)
    try:
        if page == "模擬策略提案":
            from .vibe_paper_ui import show_desk
            show_desk(department="strategy")
            return
        if page == "策略待辦":
            from .vibe_daily_ui import show_daily
            show_daily(department="strategy")
            return
        if page == "Vibe 因子研究":
            from .vibe_tools_ui import show_tools
            show_tools(initial_factor=st.session_state.pop("winter_factor_request", None))
            return
        if page == "Qlib 分段與成本比較":
            from .qlib_scenario_ui import show_scenarios
            show_scenarios()
            return
        if page == "策略版本":
            snapshot = chat_ui._api(API)
            versions = snapshot["versions"]
            _strategy(versions)
        elif page == "策略執行":
            from .vibe_paper_ui import show_desk
            if not show_linked_version(page):
                show_desk(department="execution", section="authorization")
            return
        elif page == "行情與執行":
            snapshot = chat_ui._api(API)
            versions = snapshot["versions"]
            _execution(versions, snapshot["executors"])
            active = {ex["strategy_id"] for ex in snapshot["executors"]}
            inactive = sorted({row["strategy_id"] for row in snapshot.get("activity", [])
                               if row["action"] == "authorized" and row["strategy_id"] not in active})
            if inactive:
                from .paper_ui import show_paper_history
                with st.expander(tr("已停用策略的模擬委託", "Paper orders for inactive strategies")):
                    strategy = st.selectbox(tr("已停用策略", "Inactive strategy"), inactive, key="department_past_agent")
                    show_paper_history(strategy)
        department, role = DEPARTMENTS[page]
        activity = [entry for entry in snapshot.get("activity", []) if entry["department"] == department]
        if activity:
            indexed = {v["id"]: v for v in versions}
            with st.expander(tr("部門工作紀錄", "Department activity")):
                for event in activity:
                    version = indexed.get(event["version_id"])
                    label = f"{version['symbol']} · v{version['number']}" if version else event["version_id"]
                    action = chat_ui._label(ACTIONS, event["action"], event["action"])
                    actor = tr("客戶", "Customer") if event.get("role") == "customer" else tr(*role)
                    st.write(f"{event['occurred_at']} · {actor} · {action} · {label}")
    except (OSError, ValueError) as error:
        st.error(tr("未能讀取或更新部門紀錄。", "Could not read or update the department records."))
        st.caption(str(error))
