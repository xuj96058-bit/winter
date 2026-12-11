"""Streamlit handoffs for the local Vibe paper simulator. Opening a view is read-only."""
import sqlite3

import streamlit as st

from . import vibe_reports
from .chat_ui import tr


_PAGES = {"strategy": "模擬策略提案", "risk": "策略審批", "execution": "策略執行"}
_STATES = {
    "proposed": ("待風控審查", "Awaiting risk review"),
    "blocked": ("未通過風控", "Blocked by risk review"),
    "passed": ("風控通過，待本人授權", "Risk passed · awaiting your authorization"),
    "active": ("模擬進行中", "Paper account active"),
    "paused": ("已暫停", "Paused"),
    "stopped": ("已終止", "Stopped"),
    "completed": ("已完成", "Completed"),
}
_MODES = {
    "forward_paper": ("向前模擬", "Forward paper trading"),
    "historical_replay": ("歷史行情重播", "Historical replay"),
}
_ERRORS = (ValueError, RuntimeError, OSError, LookupError, sqlite3.Error)


def _service():
    from . import vibe_paper_desk
    return vibe_paper_desk


def _limits():
    from .vibe_paper_risk import default_limits
    return default_limits()


def _goto(department, candidate_id=None, report_id=None):
    st.session_state.pop("department_handoff_page", None)
    st.session_state.pop("department_requested_version", None)
    if department == "realtime":
        st.session_state.update(workspace="模擬執行部", sim_venue="realtime", vp_department="execution")
    else:
        st.session_state["workspace"] = "本機模擬帳本" if department == "ledger" else _PAGES[department]
        st.session_state["vp_department"] = "execution" if department == "ledger" else department
    if department == "risk":
        st.session_state.pop("review_report_id", None)
        st.session_state.pop("vp_risk_view", None)
    elif department in ("execution", "ledger"):
        st.session_state.pop("vp_execution_view", None)
    if candidate_id:
        st.session_state["vp_target_candidate"] = candidate_id
    else:
        st.session_state.pop("vp_target_candidate", None)
    if report_id:
        st.session_state["vp_target_report"] = report_id


def show_report_handoff(report):
    if report.get("id"):
        st.button(tr("送往模擬策略提案頁", "Open paper strategy proposal"), key="vp_handoff_" + report["id"],
                  on_click=_goto, args=("strategy", None, report["id"]),
                  help=tr("打開已保存的比較，待你確認是否提出策略。", "Open this saved comparison and decide whether to submit it."))


def _open_demo():
    st.session_state["workspace"] = "歷史示範"


def show_chat_handoffs(artifact, message_id):
    """Display explicit personal decisions separately from read-only navigation."""
    if artifact.get("paper_action") in ("authorization", "orders", "controls"):
        try:
            _chat_execution(artifact["paper_action"], str(message_id), artifact.get("candidate_id"))
        except _ERRORS as exc:
            st.error(_local(exc))
        return
    labels = {"strategy": ("策略提案", "Strategy proposal"), "risk": ("風控審查", "Risk review"),
              "execution": ("查看模擬帳本", "View paper ledger")}
    with st.container(horizontal=True):
        for department, label in labels.items():
            destination = "ledger" if department == "execution" else department
            st.button(tr(*label), key=f"vp_chat_{message_id}_{department}", on_click=_goto,
                      args=(destination, artifact.get("candidate_id"), artifact.get("report_id") if department == "strategy" else None))
        st.button(tr("歷史模擬示範", "Historical paper demo"), key=f"vp_chat_{message_id}_demo", on_click=_open_demo)


@st.cache_data(ttl=180, max_entries=1, show_spinner=False)
def _demo_record():
    return _service().historical_demo()


def show_demo():
    st.subheader(tr("歷史模擬示範", "Historical paper demo"), anchor=False)
    st.info(tr("這是獨立歷史示範，不會開立你的帳戶。畫面只讀取已封存的行情和示範成交，不需授權。",
               "This standalone historical demo does not open your account. It displays archived prices and simulated fills. No authorization is required."))
    try:
        with st.spinner(tr("正在核對封存的策略與模擬帳本…", "Verifying the archived strategy and paper ledger…")):
            rec = _demo_record()
        acc, journal = rec["account"], rec["journal"]
        _provenance(rec)
        initial, final = _num(acc["capital"]), _num(acc["nav"])
        st.markdown(tr(f"**{rec['factor_id']}** · {rec['start']} 至 {rec['end']}", f"**{rec['factor_id']}** · {rec['start']} to {rec['end']}"))
        nfills = sum(len(j.get("fills") or []) for j in journal)
        fills_en = "simulated fill" if nfills == 1 else "simulated fills"
        st.write(tr(f"以 USD {initial} 虛擬資金起步，經 {len(journal)} 個交易日、{nfills} 筆模擬成交後，淨值為 USD {final}。",
                    f"Virtual capital began at USD {initial} and ended at USD {final} over {len(journal)} sessions and {nfills} {fills_en}."))
        first = next((j for j in journal if j.get("selected")), {})
        if first:
            names = ", ".join(first["selected"])
            st.caption(tr(f"首個訊號 {first.get('signal_date', '—')} · 模擬成交 {first.get('date', '—')} · 首批 ETF {names}",
                          f"First signal {first.get('signal_date', '—')} · Simulated fills {first.get('date', '—')} · First ETFs {names}"))
        st.caption(tr("歷史結果只覆蓋這段樣本，不能預測向前模擬的表現。", "This archived sample cannot predict forward paper performance."))
        _account(rec)
        if len(journal) > 1:
            import pandas as pd
            label = tr("虛擬淨值（美元）", "Virtual equity (USD)")
            dates = pd.to_datetime([j["date"] for j in journal])
            curve = pd.DataFrame({label: [j["nav"] for j in journal]}, index=dates)
            st.line_chart(curve, width="stretch", height=190,
                          x_label=tr("歷史交易日", "Historical session"), y_label=label)
    except _ERRORS as exc:
        st.error(_local(exc))


def _pick(label, data, key, target):
    wanted = st.session_state.pop(target, None)
    if wanted in data:
        st.session_state[key] = wanted
    if st.session_state.get(key) not in data:
        st.session_state.pop(key, None)
    return st.selectbox(label, list(data), key=key, format_func=data.get)


def _state(state):
    return tr(*_STATES.get(state, (str(state), str(state))))


def _ledger_state(record):
    if record.get("deleted_at"):
        return tr("執行 Agent 已刪除", "Execution agent deleted")
    return _state(record["state"])


def _local(value):
    """Service messages are stored in Chinese and English separated by a slash."""
    parts = str(value or "").split(" / ", 1)
    return tr(*parts) if len(parts) == 2 else parts[0]


def _mode(mode):
    return tr(*_MODES.get(mode, ("待授權", "Pending authorization")))


def _act(call, *args, open_ledger=False, **kwargs):
    try:
        result = call(*args, **kwargs)
    except _ERRORS as exc:
        st.error(_local(exc))
        return
    if isinstance(result, dict):
        if result.get("id"):
            if open_ledger:
                _goto("ledger", result["id"])
            else:
                st.session_state["vp_target_candidate"] = result["id"]
        note = result.get("message")
        if note:
            st.session_state["vp_message"] = str(note)
    st.rerun()


def _nav(department, record, zh, en):
    st.button(tr(zh, en), key="vp_nav_" + department, on_click=_goto,
              args=(department, record["id"]))


def _strategy(service):
    reports = vibe_reports.history()
    if not reports:
        st.info(tr("請先在策略開發部保存一次 Vibe 因子比較，再選擇要提交風控的策略。",
                   "Save a Vibe factor comparison in Strategy development to submit a candidate."))
        return
    labels = {r["id"]: f"{r['factor_id']} · {r['start']} – {r['end']} · {r['id'][:13]}" for r in reports}
    requested = st.session_state.get("vp_target_report")
    if requested and requested not in labels:
        st.warning(tr(f"找不到指定的來源報告 {requested}。", f"The requested source report {requested} is unavailable."))
        st.button(tr("選擇其他已保存報告", "Choose another saved report"), key="vp_clear_source",
                  on_click=st.session_state.pop, args=("vp_target_report", None))
        return
    selected = _pick(tr("策略來源報告", "Source factor report"), labels, "vp_source", "vp_target_report")
    report = vibe_reports.load(selected)
    rule = report.get("strategy", {})
    direction = tr("高分優先", "Highest scores first") if report.get("direction") == "strongest" else tr("低分優先", "Lowest scores first")
    freq = rule.get("frequency") or rule.get("rebalance") or ""
    freq = {"weekly": tr("每週", "Weekly"), "monthly": tr("每月", "Monthly")}.get(freq, freq)
    st.caption(" · ".join(x for x in [direction, tr(f"選 {rule.get('top_k', '—')} 隻 ETF", f"Select {rule.get('top_k', '—')} ETFs"),
                                      freq, str(report.get("scenario", ""))] if x))
    st.caption(tr(f"來源報告 {selected}", f"Source report {selected}"))
    from . import vibe_paper_risk
    try:
        vibe_paper_risk.candidate(selected)
    except (ValueError, KeyError, TypeError) as exc:
        st.info(tr("此版本未符合模擬策略提案條件。", "This version is ineligible for a paper strategy proposal."))
        st.caption(_local(exc))
        return
    st.write(tr("提交後，風控部會收到這份策略及其研究依據。你仍需另行授權才能開始模擬。",
                "Submission sends this rule and its evidence to Risk. Starting a paper account requires a separate authorization."))
    if st.button(tr("確認策略並提交風控", "Confirm candidate and submit to Risk"), key="vp_propose", type="primary"):
        _act(service.propose, selected)


def _show_review(review, prefix=""):
    if not review:
        return
    st.markdown(tr("**最近一次風控審查**", "**Latest risk review**"))
    checks = review.get("checks", [])
    if isinstance(checks, dict):
        checks = [dict(value, key=key) if isinstance(value, dict) else {"key": key, "passed": value}
                  for key, value in checks.items()]
    rows = []
    for c in checks:
        code = c.get("code") or c.get("key") or ""
        titles = {"signal_integrity": ("封存訊號", "Archived signals"), "paper_ledger": ("歷史帳本核對", "Historical ledger"),
                  "capital": ("初始資金", "Initial capital"), "concentration": ("單隻 ETF 權重", "ETF concentration"),
                  "drawdown": ("最大回撤", "Max drawdown"), "sample": ("調倉次數", "Rebalances"),
                  "verification": ("資料核驗", "Data verification")}
        label = tr(*titles.get(code, (code, code)))
        passed = c.get("passed", c.get("ok"))
        status = tr("通過", "Pass") if passed is True else tr("未通過", "Fail") if passed is False else str(c.get("status", "—"))
        numeric = c.get("value")
        detail = _local(c.get("detail"))
        rows.append({tr("檢查項目", "Check"): label, tr("結果", "Result"): status,
                     tr("觀察值", "Observed"): _num(numeric) if numeric is not None else "—",
                     tr("限額", "Limit"): _num(c.get("limit")), tr("審查依據", "Evidence"): detail})
    if rows:
        st.dataframe(rows, key=prefix+"vp_checks", hide_index=True, width="stretch",
                     alt=tr("每項風控檢查的觀察值、限額及結果", "Risk observations, limits and outcomes"))
    failed = [row[tr("檢查項目", "Check")] for row in rows if row[tr("結果", "Result")] == tr("未通過", "Fail")]
    if failed:
        st.write(tr("退回原因", "Reasons for return") + " · " + ", ".join(failed))
    elif review.get("status") == "passed" and rows and all(row[tr("結果", "Result")] == tr("通過", "Pass") for row in rows):
        st.write(tr("審批理由 · 已保存的風控檢查全部通過。", "Approval rationale · All recorded risk checks passed."))
    for warning in review.get("warnings", []):
        st.caption(_local(warning))


def risk_limit_inputs(defaults, suffix):
    fields = (
        ("max_capital_usd", ("模擬本金上限（美元）", "Maximum paper capital (USD)"), 0.01, 1_000_000.0, 100.0),
        ("max_position_pct", ("單隻 ETF 權重上限（%）", "Maximum ETF weight (%)"), 0.01, 100.0, 0.1),
        ("max_drawdown_pct", ("歷史最大回撤上限（%）", "Maximum historical drawdown (%)"), 0.01, 100.0, 0.1),
        ("min_rebalances", ("最少歷史調倉次數", "Minimum historical rebalances"), 2, 250, 1),
    )
    return {name: st.number_input(tr(*label), min_value=low, max_value=high,
                                  value=type(low)(defaults[name]), step=step, key=f"vp_limit_{name}_{suffix}")
            for name, label, low, high, step in fields}


def _risk(service, rec):
    _show_review(rec.get("review"))
    if not rec.get("risk_supervision", True):
        st.caption(tr("此帳戶已關閉風控部門監管。", "Risk department supervision is off for this account."))
        _nav("realtime", rec, "查看實時測試帳戶", "View real-time test account")
        return
    if rec["state"] not in ("proposed", "blocked", "passed"):
        st.caption(tr("已授權的策略保留原有審查紀錄。", "The authorized strategy retains its original risk review."))
        return
    defaults = dict(_limits())
    defaults.update((rec.get("review") or {}).get("limits") or {})
    st.write(tr("核對同一份策略的資金、集中度與歷史風險。風控通過後仍需本人在執行部授權。",
                "Review capital, concentration and historical risk for this candidate. Approval still requires your authorization in Execution."))
    with st.form("vp_risk_form_" + rec["id"], border=False):
        limits = risk_limit_inputs(defaults, rec["id"])
        go = st.form_submit_button(tr("執行風控審查", "Run risk review"), key="vp_risk_review", type="primary")
    if go:
        _act(service.review, rec["id"], limits, rec["revision"])
    if rec["state"] == "passed":
        _nav("execution", rec, "前往模擬交易執行部授權", "Open Execution for paper authorization")


def _consent(rec, action, mode="", prefix=""):
    labels = {
        "confirm": ("我授權這項策略使用本機虛擬資金，按所選模式進行模擬。", "I authorize this strategy to use local virtual funds in the selected mode."),
        "resume": ("我確認恢復這個模擬帳本。", "I confirm resuming this paper account."),
        "stop": ("我確認終止本次模擬並保留帳戶紀錄。", "I confirm ending this simulation and retaining the account records."),
    }
    return st.checkbox(tr(*labels[action]), key=f"{prefix}vp_{action}_{rec['id']}_{mode}_{rec['revision']}")


def _department_buttons(*, start=False, pause=False, resume=False):
    with st.container(horizontal=True):
        begin = st.button(tr("恢復測試", "Resume test") if resume else tr("開始實時測試", "Start real-time test"),
                          disabled=not start, key="vp_resume" if resume else "sim_department_vp_authorize",
                          type="primary" if start else "secondary")
        hold = st.button(tr("暫停測試", "Pause test"), disabled=not pause, key="vp_pause")
    return begin, hold


def _authorize(service, rec, prefix="", *, department=False):
    supervised = rec.get("risk_supervision", True)
    mode = "forward_paper"
    if not department and supervised:
        labels = {mode: tr(*label) for mode, label in _MODES.items()}
        mode = st.radio(tr("模擬模式", "Paper mode"), list(labels), key=prefix + "vp_desk_mode_" + rec["id"],
                        format_func=labels.get, horizontal=True)
    if mode == "forward_paper" and supervised:
        try:
            block = service.forward_risk_notice(rec["candidate"])
        except _ERRORS as exc:
            block = str(exc)
        if block:
            st.warning(_local(block))
            st.caption(tr("可到風控部查看長期風控複核。原有的歷史審查仍然保留。",
                          "Open the long-history review in Risk Control. The original sign-off remains on record."))
            if department:
                _department_buttons()
            return
    if mode == "forward_paper" and not department:
        st.info(tr("從授權日起按新收市行情更新。開市前確認的模擬委託才可在該交易日成交。",
                   "The account uses new closing prices from authorization onward. Confirm each paper order before the session opens to make it eligible for a fill."))
    elif mode == "historical_replay":
        st.info(tr("按日期重播來源報告已封存的行情，最多每次前進五個交易日。畫面上的日期和成交全部屬於歷史模擬。",
                   "Replay archived prices from the source report, up to five sessions per step. Dates and fills in this mode are historical."))
    spec = rec.get("candidate") or {}
    if not department:
        st.write(tr("本機模擬帳戶", "Local paper account"), rec["id"], tr("策略版本", "Strategy version"), spec.get("id", "—"))
    st.caption(tr("虛擬本金", "Virtual capital") + "　USD " + _num(spec.get("capital")))
    if department:
        ok = st.checkbox(tr("我授權此策略使用專屬虛擬帳戶開始實時測試。",
                            "I authorize this strategy to start real-time testing with its dedicated virtual account."),
                         key=f"{prefix}vp_confirm_{rec['id']}_{mode}_{rec['revision']}")
    else:
        ok = _consent(rec, "confirm", mode, prefix)
    if department:
        begin, _ = _department_buttons(start=ok)
    else:
        begin = st.button(tr("授權並開立模擬帳本", "Authorize and open paper account"),
                          disabled=not ok, key=prefix+"vp_authorize", type="primary")
    if begin:
        _act(service.authorize, rec["id"], mode, rec["revision"], confirmed=ok, open_ledger=not prefix)


def _order_controls(service, rec, prefix):
    pending = rec.get("pending") or {}
    for order in pending.get("orders", ()):
        label = tr("買入", "Buy") if order["side"] == "buy" else tr("賣出", "Sell")
        st.write(label, order["symbol"], format(order["shares"], ".15g"), tr("股 · 開市限價 USD", "shares · opening limit USD"),
                 format(order["limit_price"], ".15g"))
        st.caption(tr("本機向前模擬帳戶", "Local forward paper account") + f" · {rec['id']}　" +
                   tr("策略版本", "Strategy version") + f" · {order['version']}　{order['trade_date']}　" +
                   tr("預估金額", "Estimated notional") + f" · USD {order['estimated_notional']:,.2f}")
        if order.get("approved_at"):
            st.caption(tr("已確認", "Confirmed") + " · " + order["approved_at"])
        elif st.button(tr("確認並送出這一筆模擬委託", "Confirm and submit this paper order"),
                       key=prefix + "_order_" + order["id"]):
            _act(service.confirm_order, rec["id"], rec["revision"], order["id"], confirmed=True)


def _chat_execution(action, message_id, candidate_id=None):
    service = _service()
    prefix = "paper_chat_" + message_id + "_"
    with st.container(border=True):
        if action == "orders":
            venue = st.radio(tr("模擬帳戶來源", "Paper venue"), ["Winter", "Futu"], horizontal=True,
                             key=prefix+"venue")
            if venue == "Futu":
                from .paper_ui import show_paper_executor
                from . import chat_ui
                try:
                    snapshot = chat_ui._api("/api/v1/departments/workflow")
                except _ERRORS as exc:
                    st.error(_local(exc))
                    return
                active = {row["strategy_id"]: row for row in snapshot.get("executors", [])}
                if active:
                    strategy = st.selectbox(tr("已授權策略", "Authorized strategy"), list(active), key=prefix+"futu")
                    executor = active[strategy]
                    version = next((v for v in snapshot["versions"] if v["id"] == executor["version_id"]), None)
                    if version:
                        show_paper_executor(version, executor, prefix=prefix)
                else:
                    st.caption(tr("尚無已授權的 Futu 策略。", "No authorized Futu strategy."))
                return
        allowed = {"authorization": {"passed"}, "orders": {"active"}, "controls": {"active", "paused"}}[action]
        all_records = {r["id"]: r for r in service.records()}
        if candidate_id and candidate_id not in all_records:
            st.info(tr("這張卡片對應的模擬提案已移除。", "The paper proposal linked to this card has been removed."))
            return
        records = {r["id"]: r for r in all_records.values() if r["state"] in allowed
                   and (not candidate_id or candidate_id == r["id"])
                   and (action != "orders" or r.get("mode") == "forward_paper")}
        if action == "authorization" and not candidate_id:
            available = {report["id"]: report for report in vibe_reports.history()
                         if report["id"] not in {row["report_id"] for row in records.values()}}
            if available:
                with st.expander(tr("從其他已保存策略準備模擬提案", "Prepare a proposal from a saved factor study"), expanded=not bool(records)):
                    selected = st.selectbox(tr("要模擬的策略版本", "Strategy version to simulate"), list(available),
                        format_func=lambda rid: available[rid]["factor_id"] + " · " + rid, key=prefix+"source")
                    if st.button(tr("交策略部及風控部準備提案", "Prepare proposal and risk review"), key=prefix+"propose"):
                        try:
                            proposal = service.prepare_proposal(selected)
                        except _ERRORS as exc:
                            st.error(_local(exc))
                        else:
                            if proposal["state"] == "passed":
                                st.rerun()
                            else:
                                st.info(_state(proposal["state"]))
                                _show_review(proposal.get("review"), prefix)
        if not records:
            if candidate_id:
                target = service.get(candidate_id)
                st.info(_state(target["state"]))
                _show_review(target.get("review"), prefix)
                return
            st.caption(tr("目前沒有符合條件的模擬提案或帳戶。", "No eligible proposal or account."))
            return
        account = st.selectbox(tr("策略與帳戶", "Strategy and account"), list(records),
                               format_func=lambda key: records[key]["factor_id"] + " · " + key, key=prefix+"select")
        rec = service.get(account)
        if rec.get("deleted_at"):
            st.info(tr("這個執行 Agent 已刪除。", "This execution agent has been deleted."))
            return
        if action == "authorization":
            _authorize(service, rec, prefix)
        elif action == "orders":
            if st.button(tr("取得訊號及委託預覽", "Get signals and order previews"), key=prefix+"prepare"):
                _act(service.forward_update, account, rec["revision"])
            _order_controls(service, rec, prefix)
        elif action == "controls":
            if rec["state"] == "active" and st.button(tr("暫停模擬", "Pause paper account"), key=prefix+"pause"):
                _act(service.pause, account, rec["revision"])
            if rec["state"] == "paused" and not rec.get("safety_lock") and st.button(tr("確認恢復模擬", "Confirm resume"), key=prefix+"resume"):
                _act(service.resume, account, rec["revision"], confirmed=True)
            ok = _consent(rec, "stop", prefix=prefix)
            if st.button(tr("終止並保留紀錄", "Stop and retain records"), disabled=not ok, key=prefix+"stop"):
                _act(service.stop, account, rec["revision"], confirmed=True)


def _num(value, spec=",.2f", suffix=""):
    try:
        return format(float(value), spec) + suffix
    except (ValueError, TypeError):
        return "—"


def _account(rec):
    acc = rec.get("account")
    if not acc:
        return
    st.markdown(tr("**模擬帳本**", "**Paper account**"))
    net_return = (acc["nav"] / acc["capital"] - 1) * 100 if acc.get("capital") and acc.get("nav") is not None else None
    cols = st.columns(4)
    for col, title, val in zip(cols, [tr("淨值（美元）", "Equity (USD)"), tr("現金（美元）", "Cash (USD)"),
                                     tr("扣費回報", "Net return"), tr("最大回撤", "Max drawdown")],
                               [_num(acc.get("nav")), _num(acc.get("cash")), _num(net_return, "+.2f", "%"),
                                _num(acc.get("max_drawdown_pct"), ".2f", "%")]):
        col.metric(title, val)
    last_day = (acc.get("last_day") if acc.get("cursor") else None) or "—"
    st.caption(tr(f"最後入帳日期 {last_day}", f"Last booked session {last_day}"))
    costs = _num(acc.get("total_commission", 0))
    slippage = _num(acc.get("total_slippage", 0))
    st.caption(tr(f"累計佣金 USD {costs} · 累計滑點 USD {slippage}", f"Total commission USD {costs} · Total slippage USD {slippage}"))
    holdings = acc.get("holdings") or {}
    if holdings:
        rows = [{tr("代號", "Symbol"): k, tr("持倉股數", "Shares"): _num(v, ",.6f")} for k, v in sorted(holdings.items())]
        st.dataframe(rows, hide_index=True, width="stretch", key="vp_holdings",
                     alt=tr("本機模擬持倉數量", "Positions held by the local simulated portfolio"))
    else:
        st.caption(tr("目前沒有模擬持倉。", "No open paper positions."))
    pending = rec.get("pending")
    if pending:
        st.write(tr("**待執行的模擬訊號**", "**Pending paper signal**"))
        signal = pending.get("decision") or pending.get("signal") or pending
        signal = signal if isinstance(signal, dict) else pending
        selected = ", ".join(signal.get("selected") or [])
        sday, tday = signal.get("signal_date", "—"), signal.get("trade_date", "—")
        st.write(tr(f"訊號日期 {sday} · 模擬成交日 {tday} · 入選 ETF {selected or '—'}",
                    f"Signal date {sday} · Paper trade date {tday} · Selected ETFs {selected or '—'}"))
    elif rec.get("mode") == "forward_paper" and rec["state"] == "active":
        st.caption(tr("目前沒有已保存的待執行訊號。", "No pending signal has been recorded."))
    if rec.get("next_day") and rec.get("mode") == "historical_replay" and rec["state"] != "stopped":
        st.caption(tr(f"下個重播交易日 {rec['next_day']}", f"Next replay session {rec['next_day']}"))
    _history(rec)


def _history(rec):
    journal = rec.get("journal") or []
    activity = rec.get("activity") or []
    if journal:
        recent = journal[-60:]
        with st.expander(tr(f"每日帳本及模擬成交 · 最近 {len(recent)} 日", f"Daily ledger and paper fills · last {len(recent)} sessions")):
            days = [{tr("交易日", "Session"): r.get("day") or r.get("date") or "—",
                     tr("淨值（美元）", "Equity (USD)"): _num(r.get("nav")),
                     tr("現金（美元）", "Cash (USD)"): _num(r.get("cash")),
                     tr("成交筆數", "Fills"): len(r.get("fills") or [])} for r in reversed(recent)]
            st.dataframe(days, hide_index=True, width="stretch", key="vp_daily",
                         alt=tr("每個交易日結束時的資金及成交筆數", "End-of-day equity, cash and fill count"))
            fills = [{tr("日期", "Date"): f.get("date"), tr("訊號日期", "Signal date"): f.get("signal_date"),
                      tr("策略版本", "Strategy version"): _fill_version(rec, r, f),
                      tr("代號", "Symbol"): f.get("symbol"), tr("方向", "Side"): {"buy": tr("買入", "Buy"), "sell": tr("賣出", "Sell")}.get(f.get("side"), ""),
                      tr("股數", "Shares"): _num(f.get("shares"), ",.6f"), tr("成交價", "Fill price"): _num(f.get("price"), ",.4f"),
                      tr("金額", "Notional"): _num(f.get("notional")), tr("佣金", "Commission"): _num(f.get("commission")),
                      tr("滑點", "Slippage"): _num(f.get("slippage"))} for r in reversed(recent) for f in r.get("fills", [])]
            if fills:
                st.dataframe(fills, hide_index=True, width="stretch", key="vp_fills",
                             alt=tr("逐筆模擬成交與成本", "Individual simulated fills and costs"))
            else:
                st.caption(tr("這段期間沒有模擬成交。", "No paper fills in these sessions."))
            orders = [{tr("交易日", "Session"): o["trade_date"], tr("標的", "Symbol"): o["symbol"],
                       tr("方向", "Side"): o["side"], tr("股數", "Shares"): o["shares"],
                       tr("開市限價", "Opening limit"): o["limit_price"], tr("確認時間", "Confirmed at"): o["approved_at"],
                       tr("結果", "Outcome"): o["outcome"], tr("委託編號", "Order ID"): o["id"]}
                      for entry in reversed(recent) for o in entry.get("order_previews", ())]
            if orders:
                st.dataframe(orders, hide_index=True, key="vp_order_receipts",
                             alt=tr("逐筆確認、到期與成交紀錄", "Individual consent, expiry and fill records"))
    if activity:
        with st.expander(tr("查看部門交接紀錄", "View department handoffs")):
            rows = [{tr("時間", "Time"): a.get("at"), tr("動作", "Action"): a.get("action"),
                     tr("說明", "Details"): _local(a.get("detail"))} for a in reversed(activity[-40:])]
            st.dataframe(rows, hide_index=True, width="stretch", key="vp_activity",
                         alt=tr("最近四十項部門與執行事件", "Latest forty department and execution events"))


def _execution(service, rec, *, department=False):
    state = rec["state"]
    supervised = rec.get("risk_supervision", True)
    if rec.get("message") and (not department or state in ("paused", "active", "stopped")):
        st.info(_local(rec["message"]))
    if state in ("proposed", "blocked") and supervised:
        st.warning(tr("必須先通過風控，才可授權模擬交易。", "The candidate must pass risk review before you can authorize paper trading."))
        if department:
            _department_buttons()
        _show_review(rec.get("review"))
        _nav("risk", rec, "前往風控審查", "Open risk review")
        return
    if state in ("proposed", "blocked", "passed"):
        if department:
            _authorize(service, rec, "sim_department_", department=True)
            if supervised and rec.get("review"):
                with st.expander(tr("查看風控審查", "View risk review")):
                    _show_review(rec["review"])
        else:
            _show_review(rec.get("review"))
            _authorize(service, rec)
        return
    rid, rev = rec["id"], rec["revision"]
    winding_down = rec.get("end_after_fill")
    if department:
        paused = state == "paused" or (state == "stopped" and rec.get("mode") == "forward_paper" and rec.get("account"))
        ok = paused and not rec.get("safety_lock") and _consent(rec, "resume")
        begin, hold = _department_buttons(start=ok, pause=state == "active" and not winding_down, resume=paused)
        if begin:
            _act(service.resume, rid, rev, confirmed=ok)
        if hold:
            _act(service.pause, rid, rev)
    _account(rec)
    if winding_down:
        st.warning(tr("已收到暫停或終止指示。這個交易日已開市，已確認的虛擬委託會在收市行情更新後結算。期間停止建立新訊號。",
                      "The pause or stop request is recorded. Confirmed orders for the open session settle when closing prices arrive. No new signals will be created."))
    if state == "active":
        if rec["mode"] == "forward_paper":
            _order_controls(service, rec, "desk")
        with st.container(horizontal=True):
            if rec["mode"] == "historical_replay":
                for n, key in [(1, "vp_advance_one"), (5, "vp_advance_five")]:
                    if st.button(tr(f"重播 {n} 個交易日", f"Replay {n} session" + ("s" if n != 1 else "")),
                                 key=key, type="primary" if n == 1 else "secondary"):
                        _act(service.advance, rid, rev, sessions=n)
            elif rec["mode"] == "forward_paper":
                if st.button(tr("檢查行情及更新模擬帳本", "Check prices and update paper account"), key="vp_forward", type="primary"):
                    with st.spinner(tr("正在核對交易日、行情及已保存的訊號…", "Checking the session, public prices and recorded signals…")):
                        _act(service.forward_update, rid, rev)
            if not department and not winding_down and st.button(tr("暫停模擬", "Pause paper account"), key="vp_pause"):
                _act(service.pause, rid, rev)
    if state == "paused" and rec.get("safety_lock"):
        st.warning(tr("此帳戶有待處理的檢查，已暫停測試。請查看執行紀錄內的暫停原因。",
                      "An outstanding check has paused the account. See the execution history for the reason."))
    elif state == "paused" and not department:
        ok = _consent(rec, "resume")
        if st.button(tr("恢復模擬", "Resume paper account"), key="vp_resume", disabled=not ok):
            _act(service.resume, rid, rev, confirmed=ok)
    if state in ("active", "paused") and not winding_down:
        with st.expander(tr("終止這個模擬帳本", "Stop this paper account")):
            ok = _consent(rec, "stop")
            if st.button(tr("終止並保留紀錄", "Stop and retain records"), key="vp_stop", disabled=not ok):
                _act(service.stop, rid, rev, confirmed=ok)


def _fill_version(rec, day, fill):
    spec = rec.get("candidate") or {}
    version = spec.get("id")
    if fill.get("version_id"):
        if not version or fill["version_id"] == version:
            return fill["version_id"]
        return tr("版本紀錄不一致", "Conflicting version records")
    recorded = day.get("strategy_id")
    account = rec.get("account") or {}
    replay = (recorded and recorded == rec.get("report_id") == spec.get("report_id") == account.get("strategy_id")
              and day.get("plan_sha256") and day["plan_sha256"] == account.get("plan_sha256"))
    if version and (recorded == version or replay):
        return version
    return tr("未記錄", "Unrecorded")


def _provenance(rec):
    spec = rec.get("candidate") or {}
    unknown = tr("未記錄", "Unrecorded")
    version = spec.get("id") or unknown
    report = rec.get("report_id") or unknown
    st.caption(tr(f"策略版本 {version} · 來源報告 {report}",
                  f"Strategy version {version} · Source report {report}"))


def _section_records(records, section):
    if section == "authorization":
        return [r for r in records if r["state"] == "passed" and r.get("authorization_ready")]
    if section == "ledger":
        return [r for r in records if r["state"] in ("active", "paused", "stopped", "completed")]
    if section == "review" and records:
        records = [r for r in records if r.get("risk_supervision", True) or r.get("has_review")]
        groups = {"pending": tr("待審", "Pending"), "reviewed": tr("審查紀錄", "Review history")}
        pending = {r["id"] for r in records if r["state"] == "proposed" and r.get("risk_supervision", True)}
        target = st.session_state.get("vp_target_candidate")
        matching = next((r for r in records if r["id"] == target), None)
        if matching:
            st.session_state["vp_review_group"] = "pending" if matching["id"] in pending else "reviewed"
        st.session_state.setdefault("vp_review_group", "pending")
        group = st.segmented_control(tr("提案範圍", "Proposals"), list(groups), required=True,
                                     key="vp_review_group", format_func=groups.get)
        return [r for r in records if (r["id"] in pending) == (group == "pending")]
    return records


def _open_risk_evidence(record_id, report_id):
    from .vibe_review_ui import _open
    st.session_state["vp_return_to_risk"] = record_id
    _open("研究報告與組合風險", report_id)


def show_desk(department="strategy", *, section=None):
    if department not in _PAGES:
        raise ValueError("Unknown paper department")
    titles = {"review": ("策略提案審查", "Strategy proposal review"),
              "authorization": ("待本人授權", "Awaiting your authorization"),
              "ledger": ("本機模擬帳本", "Local paper ledger")}
    st.subheader(tr(*titles.get(section, ("Vibe 因子策略模擬交易", "Vibe factor strategy paper trading"))), anchor=False)
    try:
        service = _service()
        if department == "strategy":
            st.button(tr("先看歷史模擬示範", "Preview the historical paper demo"), key="vp_demo_from_strategy", on_click=_open_demo)
            _strategy(service)
        message = st.session_state.pop("vp_message", None)
        if message and department != "execution":
            st.info(_local(message))
        all_records = service.records(include_deleted=True) if section == "ledger" else service.records()
        records = _section_records(all_records, section)
        target = st.session_state.get("vp_target_candidate")
        if target and target not in {r["id"] for r in records} and section:
            st.session_state.pop("vp_target_candidate", None)
            linked = next((r for r in all_records if r["id"] == target), None)
            if linked:
                if not linked.get("risk_supervision", True):
                    st.info(tr("此策略在專屬虛擬帳戶獨立測試。", "This strategy tests independently in its dedicated virtual account."))
                    _nav("realtime", linked, "查看實時測試帳戶", "View real-time test account")
                    return
                st.info(tr("指定提案目前狀態", "Selected proposal status") + " · " + _state(linked["state"]))
                dest = ("execution" if linked.get("authorization_ready") else "risk"
                        if linked["state"] in ("proposed", "blocked", "passed") else "ledger")
                _nav(dest, linked, "開啟這個提案", "Open this proposal")
            else:
                st.info(tr("未找到指定的提案。", "The selected proposal could not be found."))
            return
        if not records:
            if section:
                empty = {"review": ("目前沒有此狀態的提案。", "No proposals in this group."),
                         "authorization": ("目前沒有已通過風控、等待本人授權的提案。", "No risk-approved proposals are awaiting your authorization."),
                         "ledger": ("目前沒有已開立的本機模擬帳本。", "No local paper accounts have been opened.")}
                st.info(tr(*empty[section]))
            elif department != "strategy":
                st.info(tr("暫時沒有模擬策略提案。請先在策略開發部選擇一份已保存的因子報告。", "No paper proposals yet. Select a saved factor report in Strategy development first."))
            return
        labels = {r["id"]: f"{r['factor_id']} · {_ledger_state(r)} · {r['id'][:14]}" for r in records}
        selected = _pick(tr("模擬策略提案", "Paper candidate"), labels, "vp_candidate_" + department, "vp_target_candidate")
        record = service.get(selected)
        version_id = (record.get("candidate") or {}).get("id")
        from .vibe_paper_desk import has_recorded_approval
        if section == "authorization" and (record["state"] != "passed" or not has_recorded_approval(record)):
            st.info(tr("提案沒有有效的通過紀錄，請返回風控部核對。", "Check this proposal’s approval in Risk Control."))
            _nav("risk", record, "查看風控審查", "Open risk review")
            return
        if section == "ledger" and not record.get("account"):
            st.info(tr("這個提案尚無已開立的帳本。", "This proposal has no recorded account."))
            return
        if message and department == "execution" and message != record.get("message"):
            st.info(_local(message))
        st.write(f"**{_ledger_state(record)}** · {record['factor_id']}")
        _provenance(record)
        st.caption(tr(f"研究期間 {record['start']} – {record['end']} · 提案 {record['id']}",
                      f"Research period {record['start']} – {record['end']} · Proposal {record['id']}"))
        if record.get("mode"):
            st.caption(_mode(record["mode"]))
        strategy = record.get("candidate") or {}
        if strategy and strategy.get("top_k"):
            initial = _num(strategy.get("capital"))
            commission, slip = _num(strategy.get("commission_bps")), _num(strategy.get("slippage_bps"))
            st.caption(tr(f"選取 {strategy['top_k']} 隻 ETF · 起始虛擬本金 USD {initial} · 佣金 {commission} bp · 滑點 {slip} bp",
                          f"Select {strategy['top_k']} ETFs · Initial virtual capital USD {initial} · Commission {commission} bp · Slippage {slip} bp"))
        if department == "strategy":
            if not record.get("risk_supervision", True):
                _nav("realtime", record, "查看實時測試帳戶", "View real-time test account")
            elif record["state"] in ("proposed", "blocked"):
                _nav("risk", record, "前往風控審查", "Open risk review")
            else:
                _nav("execution" if record["state"] == "passed" else "ledger", record, "前往模擬交易執行部", "Open paper execution")
        elif department == "risk":
            if section and record.get("report_id"):
                st.button(tr("查看此版本的研究證據", "View the source research"), key="vp_open_evidence",
                          on_click=_open_risk_evidence, args=(record["id"], record["report_id"]))
            _risk(service, record)
        else:
            if record.get("deleted_at"):
                if record.get("settlement_pending"):
                    st.info(tr("已生效的虛擬委託正在等候收市行情結算。",
                               "Previously confirmed orders are awaiting settlement for their trading session."))
                _account(record)
                return
            if section == "ledger" and version_id:
                _nav("risk", record, "查看這個帳本的策略版本與審查", "View this account’s strategy version and review")
            _execution(service, record)
    except _ERRORS as exc:
        st.error(_local(exc))

