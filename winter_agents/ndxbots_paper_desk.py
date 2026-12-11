"""Durable NDXBots forward account. A scan, an order approval, and a fill are separate events."""
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import math

from . import ndxbots_agent_scan as scans, ndxbots_local_execution as execution
from . import vibe_paper_desk as desk, vibe_paper_quotes as calendar


def _native(record):
    scans._configured(record)
    config = scans.ROOT / "engine/vendor/ndxbots/config.yaml"
    if record["candidate"]["config_sha256"] != sha256(config.read_bytes()).hexdigest():
        raise ValueError("NDXBots 策略設定與已綁定版本不符。")


def start(key, revision, confirmed=False):
    from ndxbots.config import load_settings
    if confirmed is not True:
        raise ValueError("開立 NDXBots 本機模擬帳戶需要明確確認。")
    def activate(record, conn):
        _native(record)
        desk._claim_execution_mode(record, conn, "forward_paper", opening=True)
        if record.get("account"):
            return False
        now = desk._now()
        latest = calendar.latest(now)
        # An exact positive integer is required by the native immutable-plan format.
        account_id = int(sha256(key.encode()).hexdigest()[:12], 16) + 1
        cash = float(load_settings().initial_cash)
        if not math.isfinite(cash) or cash <= 0:
            raise ValueError("無效的策略預設模擬本金。")
        account = dict(acc_id=account_id, strategy_id=record["candidate"]["id"], currency="USD",
                       initial_cash=cash, cash=cash, nav=cash, positions={}, marks={}, opened_at=now.isoformat(),
                       marked_at=now.isoformat(), actions_through=latest, distributions=[], signals_as_of=None)
        record.update(account=account, state="active", mode="forward_paper", authorized_at=now.isoformat(),
                      start=now.astimezone(calendar.NY).date().isoformat(), next_day=calendar.following(latest))
        desk._event(record, "authorized", f"已開立 NDXBots 本機模擬帳戶，初始現金 USD {cash:,.2f}。")
    return desk._commit(key, revision, {"configured","active"}, activate)


def _finish_pause(record):
    pending = record.get("pending")
    if pending and not pending.get("closed"):
        pending.update(closed=True, outcome="agent_paused")
    record.update(state="paused", end_after_fill=None, next_day=None)
    desk._event(record, "paused", "已暫停 NDXBots，保留帳戶、持倉及交易紀錄。")


def pause(key, revision):
    def suspend(record, _):
        scans._configured(record)
        if record.get("end_after_fill"):
            return False
        orders = (record.get("pending") or {}).get("orders", [])
        for order in orders:
            if order["status"] == "awaiting_confirmation":
                order.update(status="expired", reason="Agent 已暫停。 / Agent paused.")
        if any(order["status"] == "approved" for order in orders):
            record["end_after_fill"] = "paused"
            desk._event(record, "request_paused", "已停止新增委託，等待已確認的模擬委託結算。")
        else:
            _finish_pause(record)
    return desk._commit(key, revision, {"active"}, suspend)


def resume(key, revision, confirmed=False):
    if confirmed is not True:
        raise ValueError("請確認恢復這個模擬帳戶。 / Confirm resuming this paper account.")

    def reactivate(record, conn):
        _native(record)
        desk._claim_execution_mode(record, conn, "forward_paper")
        now = desk._now()
        pending = record.get("pending")
        if pending and pending.get("outcome") == "agent_paused" and now < calendar.opens(pending["trade_date"]):
            # This session has not started. Its original plan is still eligible.
            pending.pop("closed", None)
            pending.pop("outcome", None)
        next_session = calendar.following(calendar.latest(now))
        if now >= calendar.opens(next_session):
            next_session = calendar.following(next_session)
        record.update(state="active", resume_at=now.isoformat(), next_day=next_session)
        desk._event(record, "resumed", "已恢復 NDXBots 模擬帳戶。暫停期間錯過的交易時段不會補單。")
    return desk._commit(key, revision, {"paused"}, reactivate)


def confirm_order(key, revision, order_id, confirmed=False):
    if confirmed is not True:
        raise ValueError("請確認這筆模擬委託的帳戶、股票、方向、股數與價格條件。")
    # Continuous mark updates may have advanced revision while the user read the
    # form. The full immutable order hash is the compare-and-swap for this action.
    with desk._conn(True) as conn:
        record = desk._read(conn, key)
        if type(revision) is not int or not 0 < revision <= record["revision"]:
            raise desk.StaleRevisionError("模擬帳戶版本無效。")
        desk._check(record, record["revision"], {"active"})
        if record.get("end_after_fill"):
            raise ValueError("Agent 正在結算已確認的委託。 / The agent is settling previously confirmed orders.")
        _native(record)
        orders = (record.get("pending") or {}).get("orders", [])
        order = next((o for o in orders if o["id"] == order_id), None)
        if not order or order["status"] != "awaiting_confirmation":
            raise ValueError("沒有仍可確認的對應委託。")
        execution.verify_terms(order, record)
        now = desk._now()
        if not datetime.fromisoformat(order["created_at"]) <= now < datetime.fromisoformat(order["expires_at"]):
            raise ValueError("這筆模擬委託已過確認期限。")
        order.update(status="approved", approved_at=now.isoformat())
        desk._event(record, "order_confirmed", order_id)
        record["revision"] += 1
        conn.execute("UPDATE desks SET body=?, digest=? WHERE id=?", (*desk._pack(record), key))
        return record


def _actions(account, events, until):
    """Apply corporate actions before the session's first trade to the overnight book."""
    if until <= account["actions_through"]:
        return
    for code, held in list(account["positions"].items()):
        for day, row in sorted(events[code].items()):
            if not account["actions_through"] < day <= until:
                continue
            ratio, dividend = row.get("split_ratio", 1.), row.get("dividend", 0.)
            if not all(math.isfinite(x) for x in (ratio, dividend)) or ratio <= 0 or dividend < 0:
                raise ValueError(f"{code} 公司行動未能核實。")
            shares = held * ratio
            if abs(shares - round(shares)) > 1e-6:
                raise ValueError(f"{code} 拆股產生碎股，等候核對現金補償。")
            held = round(shares)
            account["positions"][code] = held
            account["marks"][code] /= ratio
            if dividend or ratio != 1:
                amount = dividend * held
                # Local total-return book recognises a dividend on its ex-date, with
                # an equal debit for borrowed stock. Keep the convention auditable.
                account["cash"] += amount
                account["distributions"].append(dict(code=code, date=day, shares=held, dividend=dividend,
                                                       split_ratio=ratio, amount=amount))
    account["actions_through"] = until
    execution.mark_nav(account)


def _daily_actions(account, day):
    from .ndxbots_intraday_quotes import fetch_actions
    if account["actions_through"] >= day:
        return
    first = calendar.following(account["actions_through"])
    codes = list(account["positions"])
    events = fetch_actions(codes, first, day) if codes else {}
    _actions(account, events, day)


def _advance_session(key, record, now):
    from .ndxbots_intraday_quotes import fetch_bars
    pending = record["pending"]
    day = pending["trade_date"]
    plan = pending["plan"]
    opens, closes = calendar.opens(day), execution.session_close(plan)
    if now < opens or pending.get("closed"):
        return record
    approved = [o for o in pending["orders"] if o["status"] == "approved"]
    holdings = record["account"]["positions"]
    due_minutes = [0 if l["urgent"] else (15 if l["action"] == "exit" else 30) for l in plan["legs"]]
    needs_legs = due_minutes and now >= opens + timedelta(minutes=min(due_minutes))
    live = now < closes and bool(holdings or needs_legs)
    if not live and not approved and now < closes:
        return record
    account = record["account"]
    legs = approved if record.get("end_after_fill") else plan["legs"]
    symbols = sorted({leg["code"] for leg in legs} | set(holdings))
    bars = fetch_bars(symbols, day, now=now) if symbols and (live or approved) else {}
    account = deepcopy(account)
    _daily_actions(account, day)
    def apply(current, conn):
        at = desk._now()
        for o in approved:
            series = bars.get(o["code"], [])
            if not series:
                raise ValueError(f"{o['code']} 缺少已核准委託的分鐘行情，等候核對。")
            expiry = datetime.fromisoformat(o["expires_at"])
            if at >= expiry and datetime.fromisoformat(series[-1]["at"]) + timedelta(minutes=1) < expiry:
                raise ValueError(f"{o['code']} 缺少委託到期前的完整分鐘行情，保留待結算委託。")
        current["account"] = account
        if current["pending"]["trade_date"] != day:
            raise ValueError("執行日已變更。")
        # Unadjusted whole shares cannot use pre-split quantities/limits. Preserve
        # the corporate action, and let the next close generate a fresh strategy plan.
        split = any(b and b[-1].get("split_ratio", 1.) != 1 for b in bars.values())
        if split:
            for order in current["pending"]["orders"]:
                if order["status"] in {"awaiting_confirmation", "approved"}:
                    order.update(status="blocked", reason="拆股已改變價格或股數基礎。")
            current["pending"].update(closed=True, outcome="corporate_action")
            desk._event(current, "corporate_action", "拆股已改變價格或股數基礎，等待新收市計劃。")
        else:
            execution.tick(current, bars, at)
            if at >= closes:
                current["pending"].update(closed=True, outcome=current["pending"]["engine"]["last_message"])
        if current.get("end_after_fill") and not any(o["status"] == "approved" for o in current["pending"]["orders"]):
            _finish_pause(current)
    return desk._commit(key, record["revision"], {"active"}, apply)


def _panel(day, refresh):
    from .ndxbots_market import prepare_market
    try:
        panel, market = prepare_market(scans.ROOT, refresh=False)
    except FileNotFoundError:
        if not refresh:
            raise
        panel, market = prepare_market(scans.ROOT, refresh=True)
    if market["as_of"] != day and refresh:
        panel, market = prepare_market(scans.ROOT, refresh=True)
    if market["as_of"] != day:
        raise ValueError(f"等候 {day} 的完整成分股及日線行情。")
    return panel, market


def _prepare_day(key, record, day, refresh):
    import pandas as pd
    from .ndxbots_market import add_held_bars
    pending = record.get("pending")
    if pending and not pending.get("closed"):
        raise ValueError("先前的模擬交易日尚待結算。")
    account = deepcopy(record["account"])
    _daily_actions(account, day)
    panel, market = _panel(day, refresh)
    panel = add_held_bars(panel, market, list(account["positions"]))
    today = panel.loc[pd.to_datetime(panel.date).eq(pd.Timestamp(day))].set_index("code")
    account["marks"] = {s:float(today.at[s,"raw_close"]) for s in account["positions"]}
    if any(not math.isfinite(x) or x <= 0 for x in account["marks"].values()):
        raise ValueError("收市估值資料不完整，保留原帳本。")
    execution.mark_nav(account)
    marking = calendar.opens(day) + timedelta(minutes=210 if day in calendar.EARLY else 390)
    account["marked_at"] = max(datetime.fromisoformat(account["opened_at"]), marking).isoformat()
    account["signals_as_of"] = day
    snapshot = {k: account[k] for k in ("acc_id","positions","cash","nav")}
    previous_state = pending["plan"] if pending else None
    preview = scans.make_preview(record, panel, market, scans.latest_scan(key), account=snapshot, previous_state=previous_state)
    plan = preview["result"]["plan"]
    if preview["result"]["account_basis"] != "provided" or plan["acc_id"] != account["acc_id"]:
        raise ValueError("NDXBots 計劃與模擬帳戶不符。")
    upcoming = execution.new_session(plan)
    def publish(current, conn):
        if calendar.latest(desk._now()) != day:
            raise ValueError("行情更新期間交易日已變更。")
        if pending:
            archive = f"ndxbots-session:{key}:{pending['trade_date']}"
            conn.execute("INSERT INTO plans(id,body,digest) VALUES(?,?,?)", (archive, *desk._pack(pending)))
        conn.execute("INSERT OR REPLACE INTO plans(id,body,digest) VALUES(?,?,?)", ("ndxbots-scan:"+key, *desk._pack(preview)))
        current.update(account=account, pending=upcoming, next_day=upcoming["trade_date"])
        desk._event(current, "ndxbots_signal", f"{day} 收市計劃已按實際模擬帳戶的持倉及淨值計算。")
    return desk._commit(key, record["revision"], {"active"}, publish)


def update(key, *, refresh=True):
    """Advance this one account to wall-clock time. Concurrent callers converge on one ledger."""
    from .news_signal_auto import _machine_lock
    with _machine_lock(scans.ROOT / "data" / "ndxbots_agent_scan") as acquired:
        if not acquired:
            raise ValueError("另一個 NDXBots 帳戶更新正在進行。")
        record = desk.get(key)
        _native(record)
        desk._check(record, record["revision"], {"active"})
        if not record.get("account") or record["mode"] != "forward_paper":
            raise ValueError("請先啟動 NDXBots 模擬帳戶。")
        now = desk._now()
        if record.get("pending"):
            record = _advance_session(key, record, now)
        if record["state"] != "active" or record.get("end_after_fill"):
            return record
        latest = calendar.latest(desk._now())
        if record.get("resume_at") and datetime.fromisoformat(record["resume_at"]) >= calendar.opens(calendar.following(latest)):
            # The resumed agent can act on the next close, never an already missed opening.
            return record
        if record["account"]["signals_as_of"] != latest:
            record = _prepare_day(key, record, latest, refresh)
            if desk._now() >= calendar.opens(record["pending"]["trade_date"]):
                record = _advance_session(key, record, desk._now())
        return record
