"""Native NDXBots strategy, forward account and individual paper-order controls."""
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from . import execution_status_ui, forward_monitor, ndxbots_agent_scan as previews, vibe_paper_desk as desk, vibe_paper_ui as paper_ui
from .chat_ui import tr
from .vibe_paper_quotes import NY


def _time(value):
    if not value:
        return "—"
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        return value
    return (stamp.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z") + " · "
            + stamp.astimezone(ZoneInfo("Asia/Hong_Kong")).strftime("%m-%d %H:%M HKT"))


def _direction(action, side):
    directions = {
        ("entry", "BUY"): ("買入開多", "Buy to open long"),
        ("entry", "SELL"): ("賣空開倉", "Sell to open short"),
        ("exit", "SELL"): ("賣出平多", "Sell to close long"),
        ("exit", "BUY"): ("買入回補", "Buy to cover short"),
    }
    return tr(*directions[(action, side)])


def _notice(account_id, command, *args):
    from . import ndxbots_paper_desk as native

    try:
        if command == "start":
            native.start(account_id, *args, confirmed=True)
            message = tr("模擬帳戶已啟動。", "Paper account started.")
        else:
            native.confirm_order(account_id, *args, confirmed=True)
            message = tr("已記錄此筆模擬委託的確認。成交後會列入帳本。",
                         "Paper order confirmed. Its fill will appear in the ledger.")
        status = "success"
    except paper_ui._ERRORS as exc:
        status, message = "error", paper_ui._local(exc)
    st.session_state["ndx_notice_" + account_id] = (status, message)


def _plan(plan, *, illustrative):
    title = tr("T+1 模擬計劃預覽", "T+1 simulation preview") if illustrative else tr("T+1 帳戶計劃", "T+1 account plan")
    with st.expander(title + "　" + plan["execution_date"], expanded=not illustrative):
        if illustrative:
            st.caption(tr(f"以 US${plan['signal_cash']:,.2f} 示例現金計算。", f"Based on US${plan['signal_cash']:,.2f} in illustrative cash."))
        if not plan["legs"]:
            st.write(tr("此交易日無調倉指令。", "No rebalance for this session."))
            return
        rows = []
        for leg in plan["legs"]:
            entry = leg["action"] == "entry"
            buy = (leg["side"] == 1) == entry
            quantity = (f"US${leg['notional']:,.2f}" if entry else
                        tr(f"{leg['quantity']} 股", f"{leg['quantity']} shares"))
            time_et = "10:00" if entry else "09:30" if leg["urgent"] else "09:45"
            due = datetime.fromisoformat(plan["execution_date"] + "T" + time_et).replace(tzinfo=NY)
            rows.append({tr("股票", "Symbol"): leg["code"],
                         tr("操作", "Action"): _direction(leg["action"], "BUY" if buy else "SELL"),
                         tr("入場預算／退出股數", "Entry budget / exit shares"): quantity,
                         tr("最早處理時間（紐約）", "Earliest review (New York)"): time_et,
                         tr("香港時間", "Hong Kong time"): due.astimezone(ZoneInfo("Asia/Hong_Kong")).strftime("%m-%d %H:%M")})
        st.dataframe(rows, hide_index=True, alt=title)


def _signal(preview, *, illustrative):
    if not preview:
        st.info(tr("等待首次收市訊號掃描。", "Waiting for the first closing-signal scan."))
        return
    result, counts = preview["result"], preview["counts"]
    st.markdown("**" + tr("收市訊號", "Closing signals") + "**　" + result["signal_date"])
    st.caption(f"Nasdaq-100 · {counts['nasdaq100']}　｜　S&P 500 · {counts['sp500']}　｜　"
               + tr(f"去重後 {result['universe_count']} 檔", f"{result['universe_count']} unique listings"))
    st.caption(tr(f"取得收市行情 {result['quoted_count']} 檔，核心因子完成暖機 {result['factor_ready_count']} 檔。",
                  f"{result['quoted_count']} closing quotes, {result['factor_ready_count']} stocks with core factors ready."))
    if result["selected"]:
        rows = [{tr("股票", "Symbol"): item["symbol"],
                 tr("方向", "Side"): tr("多頭", "Long") if item["side"] == "long" else tr("空頭", "Short"),
                 tr("策略分數", "Strategy score"): item["score"]} for item in result["selected"]]
        st.dataframe(rows, hide_index=True, alt=tr("最近一次收市選股", "Latest closing-signal selection"))
    else:
        st.write(tr("本次掃描沒有選出持倉標的。", "This scan selected no holdings."))
    plan = result.get("plan") or {}
    if "missing_data_floor" in str(plan.get("gross_reason", "")):
        st.caption(tr("市場狀態資料不足，計劃沿用 NDXBots 內建的備用曝險規則。",
                      "The plan uses the NDXBots fallback exposure rule because regime data is incomplete."))
    elif result.get("regime", {}).get("regime_data_reason") == "leverage_stale":
        st.caption(tr("資金槓桿指標的最近資料已逾策略時效。",
                      "The latest leverage observation exceeds the strategy's freshness window."))
    if illustrative and plan:
        _plan(plan, illustrative=True)


def _orders(record):
    pending = record.get("pending") or {}
    orders = pending.get("orders", [])
    st.markdown("**" + tr("模擬委託", "Paper orders") + "**")
    engine = pending.get("engine", {})
    if engine.get("status") == "blocked":
        st.warning(tr("本交易日的執行受阻", "Session execution blocked") + "　" + paper_ui._local(engine["last_message"]))
    elif pending.get("outcome") == "corporate_action":
        st.warning(tr("拆股改變了股數或價格，等待下一份收市計劃。", "A stock split changed the share or price basis. Waiting for the next closing plan."))
    if not orders:
        st.write(tr("目前沒有待確認的委託。", "There are no orders to confirm."))
        return
    labels = {"awaiting_confirmation": ("待確認", "Awaiting confirmation"), "approved": ("已確認，等待撮合", "Confirmed, awaiting fill"),
              "filled": ("已成交", "Filled"), "expired": ("已過期", "Expired"), "blocked": ("受限制", "Blocked")}
    for order in orders:
        side = _direction(order["action"], order["side"])
        stamp = datetime.fromisoformat(order["expires_at"])
        expired = desk._now() >= stamp
        state = "expired" if expired and order["status"] == "awaiting_confirmation" else order["status"]
        label = labels.get(state, (state, state))
        with st.container(border=True):
            st.markdown(f"**{order['code']}　{side}　" + tr(f"{order['quantity']} 股", f"{order['quantity']} shares") + "**　" + tr(*label))
            st.text(tr("模擬帳戶", "Paper account") + "　" + order["account_id"])
            order_type = tr("市價", "Market") if order["order_type"] == "MARKET" else tr("限價", "Limit")
            if order.get("limit_price") is not None:
                order_type += f" US${order['limit_price']:,.4f}".rstrip("0").rstrip(".")
            st.write(order_type + "　" + paper_ui._local(order["price_condition"]))
            st.caption(tr("確認及執行時限", "Expiry") + "　" + _time(order["expires_at"]))
            if order.get("reason"):
                st.caption(paper_ui._local(order["reason"]))
            if state == "awaiting_confirmation" and record["state"] == "active" and not record.get("end_after_fill"):
                st.button(tr("確認此筆模擬委託", "Confirm this paper order"),
                          key=f"sim_ndx_confirm_{record['id']}_{order['id']}_{record['revision']}",
                          on_click=_notice, args=(record["id"], "confirm", record["revision"], order["id"]))


def _holdings_and_fills(record):
    account = record["account"]
    positions = account["positions"]
    if positions:
        rows = []
        for code, quantity in sorted(positions.items()):
            if not quantity:
                continue
            mark = account.get("marks", {}).get(code)
            rows.append({tr("股票", "Symbol"): code,
                         tr("方向", "Side"): tr("多頭", "Long") if quantity > 0 else tr("空頭", "Short"),
                         tr("股數", "Shares"): abs(quantity), tr("估值價格（美元）", "Mark (USD)"): mark})
        if rows:
            st.dataframe(rows, hide_index=True, alt=tr("目前模擬持倉", "Current paper holdings"))
    fills = record["journal"]
    if fills:
        with st.expander(tr(f"成交紀錄（{len(fills)} 筆）", f"Fills ({len(fills)})")):
            st.dataframe([{tr("成交時間", "Filled at"): _time(item["filled_at"]),
                           tr("股票", "Symbol"): item["code"], tr("方向", "Side"): tr("買入", "Buy") if item["side"] == "BUY" else tr("賣出", "Sell"),
                           tr("股數", "Shares"): item["quantity"], tr("成交價（美元）", "Price (USD)"): item["price"],
                           tr("費用（美元）", "Fee (USD)"): item["fee"]} for item in reversed(fills)],
                         hide_index=True, alt=tr("模擬帳戶逐筆成交紀錄", "Paper account fills"))


def _account(record, health):
    account = record["account"]
    account_id = record["id"]
    active = record["state"] == "active"
    st.text(tr("模擬帳戶", "Paper account") + "　" + account_id)
    initial = account["initial_cash"]
    with st.container(horizontal=True):
        st.metric(tr("資產淨值（美元）", "Net asset value (USD)"), f"{account['nav']:,.2f}",
                  delta=f"{account['nav'] / initial - 1:+.2%}", delta_description=tr("自開戶起", "since opening"))
        st.metric(tr("現金（美元）", "Cash (USD)"), f"{account['cash']:,.2f}")
        st.metric(tr("持倉檔數", "Open positions"), sum(bool(q) for q in account["positions"].values()))
        st.metric(tr("累計成交", "Total fills"), len(record["journal"]))
    if account.get("marked_at"):
        st.caption(tr("最近估值", "Latest valuation") + "　" + _time(account["marked_at"]))
    _holdings_and_fills(record)
    if health.get("last_success_at"):
        st.caption(tr("背景最近成功更新", "Last successful background update") + "　" + _time(health["last_success_at"]))
    elif active and not record.get("end_after_fill"):
        st.caption(tr("等候背景服務首次完成更新。", "Waiting for the first successful background update."))
    if health.get("error"):
        st.warning(tr("背景更新失敗", "Background update failed") + "　" + paper_ui._local(health["error"]))
    if active and not record.get("end_after_fill"):
        st.caption(tr("保持 Winter 背景服務運行。收市日線決定下一個交易日的計劃，盤中按分鐘檢查行情。"
                      "出現股數與價格條件後，請在期限前逐筆確認。",
                      "Keep the Winter background service running. Daily closes drive the next session’s plan. "
                      "Intraday quotes are checked each minute. Confirm each order before its deadline once the shares and price terms appear."))
        if st.button(tr("更新模擬帳戶", "Refresh paper account"), key="sim_ndx_update_" + account_id):
            from .ndxbots_paper_desk import update
            with st.spinner(tr("正在更新 NDXBots 模擬帳戶…", "Updating the NDXBots paper account…")):
                try:
                    update(account_id)
                except paper_ui._ERRORS as exc:
                    st.error(paper_ui._local(exc))
                else:
                    st.rerun()
    _orders(record)
    if record.get("pending") and record["pending"].get("plan") and not record["pending"].get("closed"):
        _plan(record["pending"]["plan"], illustrative=False)


def show_agent(account_id, *, status=None, health=None):
    record = desk.get(account_id)
    notice = st.session_state.pop("ndx_notice_" + account_id, None)
    if notice:
        (st.success if notice[0] == "success" else st.error)(notice[1])
    st.markdown("**" + tr("策略", "Strategy") + "**　NDXBots")
    st.write(tr("股票範圍為 Nasdaq-100 與 S&P 500 成分股聯集，重疊股票只評分一次。",
                "Universe: Nasdaq-100 and S&P 500 constituents. Each share class is ranked once."))
    st.caption(tr("週二、週五收市後評估換股，每日檢查退出訊號，最多同時持有兩檔。QQQ 用作市場基準。",
                  "Scheduled reviews follow the Tuesday and Friday closes. Exit signals are checked daily. "
                  "The strategy holds up to two stocks and uses QQQ as its benchmark."))
    if health is None:
        health = forward_monitor.status(account_id) or {}
    if status is None:
        workers = execution_status_ui.worker_status() if record["state"] == "active" else {}
        status = execution_status_ui.run_status(dict(record, strategy_kind="ndxbots"), workers, health)
    execution_status_ui.show_status(status)
    if record["account"]:
        _account(record, health)
    else:
        from ndxbots.config import load_settings

        cash = load_settings().initial_cash
        st.caption(tr(f"開戶時使用策略設定的 US${cash:,.2f} 虛擬本金。", f"The account starts with US${cash:,.2f} of paper capital."))
        st.button(tr("啟動模擬帳戶", "Start paper account"), type="primary", key="sim_ndx_start_" + account_id,
                  on_click=_notice, args=(account_id, "start", record["revision"]))
        if st.button(tr("更新行情並掃描", "Refresh prices and scan"), key="sim_ndx_scan_" + account_id):
            with st.spinner(tr("正在更新行情並執行 NDXBots 評分…", "Refreshing quotes and running NDXBots…")):
                try:
                    previews.run_interactive_scan(account_id)
                except paper_ui._ERRORS as exc:
                    st.error(paper_ui._local(exc))
    _signal(previews.latest_scan(account_id), illustrative=not record["account"])
