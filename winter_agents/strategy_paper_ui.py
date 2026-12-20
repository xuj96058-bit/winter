"""Winter's local-only, per-version strategy risk and execution controls."""
from __future__ import annotations

import sqlite3

import streamlit as st

from . import strategy_paper as paper
from .chat_ui import output_language, tr
from .strategy_rules import describe_condition


_REASONS = {
    "invalid_local_account_id": ("請輸入 1 至 64 個英文字母、數字或連字號，首字須為英數字。",
                                 "Use 1–64 letters, digits or hyphens. Start with a letter or digit."),
    "two_distinct_rounds_required": ("同一策略需有至少兩輪不同回測。", "Two distinct backtests of this strategy are required."),
    "candidate_required": ("請先選取候選版本。", "Select a candidate version first."),
    "position_limit_exceeded": ("策略的單一標的權重超過上限。", "The strategy exceeds the single-position limit."),
    "historical_drawdown_exceeded": ("歷史最差回撤超過審查上限。", "Historical drawdown exceeds the review limit."),
    "holdout_missing": ("缺少留出期資料。", "Missing holdout data."),
    "invalid_cost_policy": ("交易成本設定無效。", "Invalid trading costs."),
    "replay_check_failed": ("無法從封存行情重現回測，請核對資料。", "Could not reproduce the result. Check the archived bars."),
    "archive_identity_changed": ("封存行情與回測版本不一致。", "The archived prices differ from the reviewed version."),
    "no_matching_historical_decisions": ("未能重現相同歷史決策，或歷史決策為空。", "Historical decisions differ or are empty."),
    "account_bound_to_another_version": ("這個帳戶已綁定其他版本，請另選帳戶。", "This account is bound to another version. Choose a new account."),
    "account_already_bound": ("此帳戶已有授權，請先核對目前版本。", "This account already has a mandate. Check its active version."),
    "historical_rules_only": ("這個版本只供歷史研究，模擬交易不支援這組規則。", "This historical rule set is unavailable for paper trading."),
    "paper_review_superseded": ("同一帳戶已有更新審查，請使用最新紀錄。", "A newer review exists for this account."),
    "paper_review_stale": ("版本或程式有變，請重新送審。", "The version or code changed. Request a new review."),
    "strategy_removed": ("請先在策略庫恢復此版本。", "Restore this version to the strategy library first."),
    "explicit_local_authorization_required": ("請勾選確認本機模擬授權。", "Confirm the local paper mandate using the checkbox."),
}


def _message(reason):
    return tr(*_REASONS.get(reason, ("請核對資料完整性、版本及授權狀態。", "Check data integrity, version and mandate status.")))


def _label(v):
    kind = {paper.ROTATION: tr("行業輪動", "Sector rotation"),
            paper.CUSTOM: tr("自訂規則", "Custom rules"),
            paper.SECTOR: tr("相對強弱", "Relative strength")}.get(v["method"], v["method"])
    return f"{v['symbol']} · {kind} · {v['id']}"


def _limits(row):
    cap, drawdown = row["max_position_pct"], row["max_drawdown_pct"]
    return tr(f"單一持倉上限 {cap:g}% · 回撤上限 {drawdown:g}%",
              f"Position cap {cap:g}% · Drawdown limit {drawdown:g}%")


def _grants(workflow, rows):
    active = [row for row in rows if row["active"]]
    if active:
        st.markdown(tr("#### 已授權的模擬帳戶", "#### Authorized paper accounts"))
        for row in active:
            key = row["grant_id"]
            with st.container(border=True):
                st.write(f"**{row['account_id']}** · {row['version_id']}")
                st.caption(_limits(row))
                try:
                    paper.validated_grant(workflow, key)
                except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
                    st.warning(_message(str(exc)))
                if st.button(tr("撤銷策略授權", "Revoke strategy mandate"), key="sp-revoke-" + key,
                             icon=":material/block:"):
                    paper.revoke(workflow, key)
                    st.rerun()
        st.caption(tr("撤銷會停止新策略指令，保留帳本及持倉。請在交易帳本核對未結部位。",
                      "Revoking stops new strategy instructions. Review outstanding positions in the retained ledger."))
    previous = [row for row in rows if not row["active"]]
    if previous:
        with st.expander(tr("已撤銷的授權", "Revoked mandates")):
            for item in previous:
                st.caption(f"{item['account_id']} · {item['version_id']} · {item['revoked_at']}")


def _rule(version):
    if version["method"] == paper.CUSTOM:
        spec = version["rule_spec"]
        st.write(tr("入場條件　", "Entry · ") + describe_condition(spec["entry"], output_language()))
        st.write(tr("離場條件　", "Exit · ") + describe_condition(spec["exit"], output_language()))
        st.caption(tr("每週評估", "Weekly review") if spec["frequency"] == "weekly"
                   else tr("每日評估", "Daily review"))
    elif version["method"] == paper.ROTATION:
        st.write(tr("每週按 20 個交易日回報排序，等權持有排名前三的行業 ETF。",
                    "Rank sector ETFs by 20-session return each week and equal-weight the top three."))
    else:
        st.write(tr("每週比較標的與 SPY 的十日回報，跑贏時持有，否則持有現金。",
                    "Hold the ETF if its ten-session return exceeds SPY at the weekly review, otherwise hold cash."))
    target, loss = version["target_pct"], version["worst_drawdown_pct"]
    fees, slip = version["commission_bps"], version["slippage_bps"]
    st.caption(tr(f"目標倉位 {target:g}% · 歷史最差回撤 {loss:.2f}% · 單邊佣金 {fees:g} 基點、滑價 {slip:g} 基點",
                  f"Target {target:g}% · Worst drawdown {loss:.2f}% · One-way fees {fees:g} bps and slippage {slip:g} bps"))


def _review(workflow, version):
    key = version["id"]
    with st.form("sp-review-" + key, enter_to_submit=False):
        name = st.text_input(tr("本機模擬帳戶名稱", "Local paper account"), max_chars=64, key="sp-account-" + key,
                             help=tr("限英數字及連字號。每個帳戶只綁定一個策略版本。",
                                     "Letters, numbers and hyphens. Each account is bound to one strategy version."))
        with st.container(horizontal=True):
            cap = st.number_input(tr("單一持倉上限 (%)", "Position cap (%)"), .01, 100., 40., key="sp-cap-" + key)
            loss = st.number_input(tr("回撤上限 (%)", "Drawdown limit (%)"), .01, 100., 20., key="sp-loss-" + key)
        if st.form_submit_button(tr("核對回測並送審", "Replay and review"), key="sp-review-submit"):
            paper.review(workflow, key, name.strip(), max_position_pct=cap, max_drawdown_pct=loss)
            st.rerun()


def _decision(workflow, row, grants, latest):
    key = row["review_id"]
    st.caption(f"{row['account_id']} · {row['version_id']} · {_limits(row)}")
    if row["decision"] == "rejected":
        for reason in row["reasons"]:
            st.warning(_message(reason))
        return
    units = {paper.CUSTOM: tr("進出場訊號", "entry and exit signals"),
             paper.SECTOR: tr("歷史成交", "historical fills"),
             paper.ROTATION: tr("每週排名", "weekly rankings")}
    count = row["replay"]["count"]
    unit = units[row["method"]]
    st.success(tr(f"風控審查通過。已核對 {count} 筆{unit}，與原回測一致。",
                  f"Review passed. Matched {count} {unit} against the original backtest."))
    if any(g["review_id"] == key for g in grants):
        return
    if latest != key:
        st.info(_message("paper_review_superseded"))
        return
    if any(g["account_id"] == row["account_id"] and g["active"] for g in grants):
        st.info(_message("account_already_bound"))
        return
    with st.form("sp-consent-" + key, enter_to_submit=False):
        account = row["account_id"]
        approved = st.checkbox(tr(f"我確認授權 {account} 按以上版本及限額自動模擬交易。",
                                  f"I authorize {account} to paper trade this version automatically within these limits."),
                               key="sp-confirm-" + key)
        if st.form_submit_button(tr("啟用本機模擬", "Enable local simulation"), type="primary", key="sp-grant-" + key):
            paper.authorize(workflow, key, confirmed=approved)
            st.rerun()


def _panel(workflow):
    info = paper.snapshot(workflow)
    _grants(workflow, info["grants"])
    versions = {v["id"]: v for v in workflow.snapshot()["versions"] if v["state"] in ("tested", "selected")}
    if not versions:
        st.info(tr("請先完成本機策略回測。", "Run a local strategy backtest first."))
        return
    st.markdown(tr("#### 候選版本與風控審查", "#### Candidate and risk review"))
    selected = st.selectbox(tr("策略版本", "Strategy version"), options=list(versions), key="sp-version",
                            format_func=lambda k: _label(versions[k]))
    version = versions[selected]
    _rule(version)
    if version["state"] == "tested":
        can_select = version["round_count"] >= 2
        if not can_select:
            st.info(_message("two_distinct_rounds_required"))
        if st.button(tr("選為本機模擬候選", "Select paper candidate"), key="sp-select-" + selected, disabled=not can_select):
            workflow.select_candidate(selected)
            st.rerun()
        return
    _review(workflow, version)
    reviews = [r for r in info["reviews"] if r["version_id"] == selected]
    if reviews:
        row = reviews[0]
        latest = next(r["review_id"] for r in info["reviews"] if r["account_id"] == row["account_id"])
        _decision(workflow, row, info["grants"], latest)
        with st.expander(tr("此版本的風控審查紀錄", "Risk reviews for this version")):
            for r in reviews:
                status = tr("通過", "Approved") if r["decision"] == "approved" else tr("未通過", "Rejected")
                st.caption(f"{r['reviewed_at']} · {r['account_id']} · {status} · {_limits(r)}")
                for reason in r["reasons"]:
                    st.caption(_message(reason))


def show(workflow):
    st.subheader(tr("策略版本授權", "Strategy mandates"))
    st.caption(tr("每個本機帳戶初始虛擬本金為 USD 20,000，僅作整股模擬。須有下一交易日開盤的新鮮分鐘行情才可撮合。"
                  "實際模擬成交價與回測可能不同。此授權不會連接券商。",
                  "Each local account starts with USD 20,000 of virtual cash. Whole-share matching requires fresh minute bars "
                  "at the next session open. Prices can differ from the backtest. This mandate never connects to a broker."))
    try:
        _panel(workflow)
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError) as exc:
        st.error(_message(str(exc)))
