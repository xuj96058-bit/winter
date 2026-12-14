"""USD paper-only macro trader, using the execution roster's transactional, per-agent ledger."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from math import floor, isfinite
import re
from uuid import uuid4

from . import ndxbots_intraday_quotes as quotes
from . import vibe_paper_desk as desk, vibe_paper_quotes as calendar


INITIAL_CASH = 20_000.0
MAX_WEIGHT_PCT = 35.0
MAX_STOP_RISK_PCT = 2.0
COST_BPS = 10.0
FEE = COST_BPS / 10_000
FRESHNESS = timedelta(minutes=3)
MINUTE = timedelta(minutes=1)
NAME = "宏觀投資交易員"
VERSION = "macro-news-usd-v1"
ACTIVE_PLANS = ("pending", "open")


def _timestamp(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("宏觀交易計畫需要帶時區的時間。")
    return value.astimezone(timezone.utc)


def _ticker(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", value):
        raise ValueError("宏觀帳戶需要美股或 ETF 代號。")
    return value


def _positive(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("交易價格及倉位必須是有限正數。")
    return float(value)


def _macro_chart(symbol, start, stop, interval):
    return quotes._chart(symbol, start, stop, interval, allow_etfs=True)


def _closing(day):
    return calendar.opens(day).replace(hour=13 if day in calendar.EARLY else 16, minute=0)


def reference(symbol, *, now=None):
    """A dated actionable reference and trailing indicators from completed USD daily bars."""
    symbol = _ticker(symbol)
    now = _timestamp(now or desk._now())
    day = calendar.latest(now)
    last = date.fromisoformat(day)
    start = max(date(2026, 1, 1), last - timedelta(days=36))
    series = _macro_chart(symbol, datetime.combine(start, time(), calendar.NY),
                          datetime.combine(last + timedelta(days=1), time(), calendar.NY), "1d")
    q = series["indicators"]["quote"][0]
    rows = {}
    for stamp, high, low, close in zip(series["timestamp"], q["high"], q["low"], q["close"], strict=True):
        d = quotes._local(stamp).date()
        if not start <= d <= last:
            continue
        if d in rows or not calendar.session(d):
            raise ValueError(f"{symbol} 日線日期無效。")
        high, low, close = map(_positive, (high, low, close))
        if not low <= close <= high:
            raise ValueError(f"{symbol} 日線高低及收市價不一致。")
        rows[d] = (high, low, close)
    if last not in rows:
        raise ValueError(f"{symbol} 缺少最新已收市交易日行情。")
    recent = []
    d = last
    while d in rows and len(recent) < 15:
        recent.append(rows[d])
        if d <= start:
            break
        d -= timedelta(days=1)
        while d >= start and not calendar.session(d):
            d -= timedelta(days=1)
    recent.reverse()
    close = recent[-1][2]
    ranges = [max(h - lo, abs(h - prior[2]), abs(lo - prior[2]))
              for prior, (h, lo, _) in zip(recent, recent[1:])]
    info = dict(symbol=symbol, price=close, as_of=_closing(day).isoformat(), currency="USD",
                price_type="regular_daily_close", previous_close=recent[-2][2] if len(recent) >= 2 else None,
                daily_close=close, daily_as_of=_closing(day).isoformat(),
                source="Yahoo Finance", url=f"https://finance.yahoo.com/quote/{symbol}/",
                atr14=sum(ranges) / 14 if len(ranges) == 14 else None,
                change_1d_pct=(close / recent[-2][2] - 1) * 100 if len(recent) >= 2 else None,
                change_5d_pct=(close / recent[-6][2] - 1) * 100 if len(recent) >= 6 else None)
    today = now.astimezone(calendar.NY).date()
    if calendar.session(today) and today.isoformat() != day:
        opening, closing = calendar.opens(today.isoformat()), _closing(today.isoformat())
        if opening <= now:
            cutoff = min(now, closing)
            intraday = _macro_chart(symbol, opening, closing, "1m")
            minute_rows = quotes._minute_rows(intraday, opening, closing, cutoff)
            last_traded = next((row for row in reversed(minute_rows) if row["volume"] > 0), None)
            if not last_traded or cutoff - (_timestamp(last_traded["at"]) + MINUTE) > FRESHNESS:
                raise ValueError(f"{symbol} 盤中缺少近期已完成的成交報價。")
            stamp = _timestamp(last_traded["at"]) + MINUTE
            info.update(price=last_traded["close"], as_of=stamp.isoformat(),
                        price_type="regular_minute_close", previous_close=close)
    return info


def _native(record):
    if record.get("strategy_kind") != "macro" or record["candidate"]["version"] != VERSION:
        raise ValueError("請選擇宏觀投資交易員的專屬模擬帳戶。")


def create(name=NAME):
    spec = dict(strategy_kind="macro", version=VERSION, capital=INITIAL_CASH, currency="USD",
                max_weight_pct=MAX_WEIGHT_PCT, max_stop_risk_pct=MAX_STOP_RISK_PCT, cost_bps=COST_BPS)
    spec["id"] = "PS-" + desk._hash(spec)
    with desk._conn(True) as conn:
        agent = desk._bind_agent({"candidate": spec})
        existing = desk._realtime_claims(conn).get(agent)
        if existing:
            return desk._read(conn, existing)
        record = dict(id="PA-" + uuid4().hex, agent_id=agent, strategy_kind="macro", candidate=spec,
                      factor_id="Macro", state="configured", mode=None, account=None, report_id=None,
                      start=None, end=None, review=None, risk_supervision=True, revision=1,
                      macro_plans=[], journal=[], activity=[], next_day=None, pending=None,
                      end_after_fill=None, safety_lock=False)
        desk._save_agent_name(record, conn, name)
        desk._event(record, "configured", "已建立宏觀策略的專屬模擬帳戶設定。")
        conn.execute("INSERT INTO desks VALUES (?,?,?,?)", (record["id"], None, *desk._pack(record)))
        desk._save_realtime_claim(conn, record)
        return record


def start(key, revision, confirmed=False):
    if confirmed is not True:
        raise ValueError("請先開啟宏觀模擬帳戶的執行開關。")
    def activate(record, conn):
        from . import macro_review
        _native(record)
        desk._claim_execution_mode(record, conn, "forward_paper", opening=True)
        now = desk._now()
        account = dict(strategy_id=record["candidate"]["id"], currency="USD", initial_cash=INITIAL_CASH,
                       cash=INITIAL_CASH, nav=INITIAL_CASH, positions={}, marks={}, last_bars={},
                       actions_through={}, opened_at=now.isoformat(), realized_pnl=0., total_fees=0.,
                       distributions=[])
        record.update(account=account, state="active", mode="forward_paper", authorized_at=now.isoformat(),
                      start=now.astimezone(calendar.NY).date().isoformat())
        macro_review.begin(conn, key, now)
        desk._event(record, "authorized", "已啟動宏觀自動模擬交易。")
    return desk._commit(key, revision, {"configured"}, activate)


def pause(key, revision):
    def suspend(record, _):
        _native(record)
        for plan in record["macro_plans"]:
            if plan["status"] == "pending":
                plan.update(status="cancelled", outcome="agent_paused")
        record.update(state="paused")
        desk._event(record, "paused", "已暫停，待入場與待減倉計畫已取消，持倉及止盈止損條件已保存。")
    return desk._commit(key, revision, {"active"}, suspend)


def _hold_entries(record, reason):
    """Called inside the account transaction. Keep exits and their price protection alive."""
    if record.get("entry_paused"):
        return False
    record.update(entry_paused=True, entry_pause_reason=reason, entry_epoch=uuid4().hex)
    for plan in record["macro_plans"]:
        if plan["status"] == "pending" and plan["side"] == "buy":
            plan.update(status="cancelled", outcome=reason)
    desk._event(record, "entries_paused", "已停止新倉，繼續監察現有持倉及退出計劃。")
    return True


def set_entry_pause(key, revision, paused, *, confirmed=False):
    """Releasing a hold never revives a cancelled proposal or a stale model answer."""
    if type(paused) is not bool or (not paused and confirmed is not True):
        raise ValueError("請核對風險後確認恢復新倉。 / Confirm before resuming entries.")

    def change(record, conn):
        _native(record)
        if paused:
            return _hold_entries(record, "operator_hold")
        if not record.get("entry_paused"):
            return False
        from . import macro_review
        if macro_review.reconcile(record):
            raise ValueError("帳本未能核對，暫不可恢復新倉。 / Resolve ledger discrepancies first.")
        record.update(entry_paused=False, entry_pause_reason=None, entry_epoch=uuid4().hex)
        desk._event(record, "entries_resumed", "已恢復新倉，已取消的計劃不會重新啟用。")

    return desk._commit(key, revision, {"active"}, change)


def _can_match(now, expiry):
    """Require at least one full regular-session minute after creation and before expiry."""
    local = now.astimezone(calendar.NY)
    day = local.date().isoformat()
    first = local.replace(second=0, microsecond=0)
    if first < local:
        first += MINUTE
    if not calendar.session(local.date()) or first + MINUTE > _closing(day):
        day = calendar.following(day)
    return max(first, calendar.opens(day)) + MINUTE <= expiry


def resume(key, revision, confirmed=False):
    if confirmed is not True:
        raise ValueError("請開啟執行開關以恢復模擬。")
    def reactivate(record, conn):
        _native(record)
        desk._claim_execution_mode(record, conn, "forward_paper")
        record.update(state="active", resume_at=desk._now().isoformat())
        desk._event(record, "resumed", "已恢復宏觀模擬，自此繼續監察新行情。")
    return desk._commit(key, revision, {"paused"}, reactivate)


def _quantity(nav, cash, price, stop, weight_pct):
    loss_per_share = price - stop + FEE * (price + stop)
    return max(0, min(floor(min(nav * weight_pct / 100, cash) / (price * (1 + FEE))),
                      floor(nav * MAX_STOP_RISK_PCT / 100 / loss_per_share)))


def _write(conn, record):
    record["revision"] += 1
    conn.execute("UPDATE desks SET body=?, digest=? WHERE id=?", (*desk._pack(record), record["id"]))


def submit_plan(key, *, idea_id, symbol, entry_limit, take_profit, stop_loss, weight_pct,
                expires_at, thesis, evidence, side="buy", epoch=None, entry_epoch=None):
    """Commit the fully specified strategy and its risk-sized ticket once per research idea."""
    symbol = _ticker(symbol)
    if not isinstance(idea_id, str) or not idea_id.strip() or len(idea_id) > 250:
        raise ValueError("缺少研究想法的唯一識別碼。")
    with desk._conn(True) as conn:
        record = desk._read(conn, key)
        _native(record)
        desk._check(record, record["revision"], {"active"})
        if epoch is not None and epoch != (record.get("resume_at") or record["authorized_at"]):
            raise ValueError("研究期間執行開關已更新，請用新的研究結果。")
        existing = next((p for p in record["macro_plans"] if p["id"] == idea_id), None)
        if existing:
            return existing
        now, expiry = desk._now(), _timestamp(expires_at)
        if (expiry <= now or not isinstance(thesis, str) or not thesis.strip()
                or not isinstance(evidence, list) or not evidence):
            raise ValueError("研究計畫需要有效期、投資理據與來源。")
        if side not in ("buy", "sell"):
            raise ValueError("宏觀模擬策略只接受買入或賣出已有持倉。")
        if side == "buy" and (record.get("entry_paused") or
                              (entry_epoch is not None and entry_epoch != record.get("entry_epoch", "initial"))):
            raise ValueError("新倉已暫停或研究期間授權已變更。")
        if not _can_match(now, expiry):
            raise ValueError("計劃到期前沒有可用的正常交易分鐘。")
        account = record["account"]
        entry_limit = _positive(entry_limit)
        held = account["positions"].get(symbol, 0)
        if any(p["status"] == "pending" and p["symbol"] == symbol for p in record["macro_plans"]):
            raise ValueError("同一標的已有待執行計畫。")
        if side == "buy":
            stop_loss, take_profit = _positive(stop_loss), _positive(take_profit)
            if not stop_loss < entry_limit < take_profit or held:
                raise ValueError("買入需要空倉及有效的止損、入場、止盈次序。")
            weight_pct = min(_positive(weight_pct), MAX_WEIGHT_PCT)
            quantity = _quantity(account["nav"], account["cash"], entry_limit, stop_loss, weight_pct)
        else:
            quantity = held
            take_profit, stop_loss, weight_pct = None, None, None
        if quantity <= 0:
            raise ValueError("可用現金、風險額度或可賣股數不足一股。")
        plan = dict(id=idea_id, symbol=symbol, side=side, entry_limit=entry_limit, take_profit=take_profit,
                    stop_loss=stop_loss, weight_pct=weight_pct, quantity=quantity, status="pending",
                    expires_at=expiry.isoformat(), created_at=now.isoformat(), thesis=thesis, evidence=evidence)
        record["macro_plans"].append(plan)
        local = now.astimezone(calendar.NY)
        if not held:
            day = local.date()
            since = (day.isoformat() if calendar.session(day) and now >= calendar.opens(day.isoformat())
                     else calendar.latest(now))
            account["actions_through"][symbol] = since
        desk._event(record, "plan", f"{symbol} · {side} · {quantity} 股，等待價格條件。")
        _write(conn, record)
        return plan


def _market(symbol, since, now):
    local = now.astimezone(calendar.NY)
    day = local.date()
    opening, closing = calendar.opens(day.isoformat()), _closing(day.isoformat())
    cutoff = min(closing, local)
    series = _macro_chart(symbol, opening, closing, "1m")
    rows = quotes._minute_rows(series, opening, closing, cutoff)
    recent = [row for row in rows if local - (_timestamp(row["at"]) + MINUTE) <= FRESHNESS]
    if not recent:
        raise ValueError(f"{symbol} 缺少近期已完成的美股交易分鐘報價。")
    actions = {}
    if since < day.isoformat():
        first = date.fromisoformat(calendar.following(since))
        _, actions = quotes._daily_reference(symbol, first, day, chart=_macro_chart)
    return recent, actions


def _actions(record, symbol, actions, through):
    account = record["account"]
    last = account["actions_through"][symbol]
    for day, event in sorted(actions.items()):
        if not last < day <= through:
            continue
        held = account["positions"].get(symbol, 0)
        ratio, dividend = event["split_ratio"], event["dividend"]
        if ratio != 1:
            shares = held * ratio
            if abs(shares - round(shares)) > 1e-7:
                raise ValueError(f"{symbol} 拆股後出現碎股，需核實現金補償。")
            for plan in record["macro_plans"]:
                if plan["symbol"] != symbol:
                    continue
                if plan["status"] == "pending":
                    plan.update(status="cancelled", outcome="stock_split")
                elif plan["status"] == "open":
                    for field in ("entry_price", "stop_loss", "take_profit", "cost_basis"):
                        plan[field] /= ratio
            if held:
                held = account["positions"][symbol] = round(shares)
                account["marks"][symbol] /= ratio
        if held and (dividend or ratio != 1):
            amount = held * dividend
            account["cash"] += amount
            account["distributions"].append(dict(symbol=symbol, day=day, shares=held,
                                                  dividend=dividend, split_ratio=ratio, amount=amount))
    account["actions_through"][symbol] = through


def _nav(account):
    account["nav"] = account["cash"] + sum(n * account["marks"][s] for s, n in account["positions"].items())


def _fill(record, plan, side, quantity, price, bar, reason):
    account, symbol = record["account"], plan["symbol"]
    fee = quantity * price * FEE
    change = quantity if side == "buy" else -quantity
    held = account["positions"].get(symbol, 0) + change
    account["cash"] -= change * price + fee
    account["total_fees"] += fee
    if held:
        account["positions"][symbol] = held
    else:
        account["positions"].pop(symbol, None)
    end = (_timestamp(bar["at"]) + MINUTE).isoformat()
    pnl = None
    if side == "buy":
        plan.update(status="open", entry_price=price, filled_quantity=quantity, opened_at=end,
                    cost_basis=price * (1 + FEE))
    else:
        origin = next(p for p in record["macro_plans"] if p["symbol"] == symbol and p["status"] == "open")
        pnl = quantity * (price - origin["cost_basis"]) - fee
        account["realized_pnl"] += pnl
        if not held:
            origin.update(status="closed", closed_at=end, outcome=reason)
            for pending in record["macro_plans"]:
                if pending["symbol"] == symbol and pending["side"] == "sell" and pending["status"] == "pending":
                    if pending["id"] == plan["id"]:
                        pending.update(status="filled", outcome=reason)
                    else:
                        pending.update(status="cancelled", outcome="position_closed")
        elif reason == "stop_loss":
            # Once triggered, a partially executed stop remains marketable.
            origin["stop_triggered"] = True
    record["journal"].append(dict(plan_id=plan["id"], symbol=symbol, side=side, quantity=quantity,
                                  price=price, fee=fee, realized_pnl=pnl, reason=reason,
                                  bar_start=bar["at"], at=end, cash_after=account["cash"]))
    desk._event(record, "paper_fill", f"{symbol} · {side} {quantity} @ {price:.4f} · {reason}")
    _nav(account)


def _step(record, symbol, bar, opening_nav, spendable_cash):
    account = record["account"]
    at, end = _timestamp(bar["at"]), _timestamp(bar["at"]) + MINUTE
    eligible = [p for p in record["macro_plans"] if p["symbol"] == symbol and p["status"] in ACTIVE_PLANS
                and _timestamp(p["created_at"]) <= at
                and (p["status"] == "open" or end <= _timestamp(p["expires_at"]))]
    op, hi, lo = (bar[k] for k in ("open", "high", "low"))
    available = int(bar["volume"])
    account["marks"][symbol] = bar["close"]
    account["last_bars"][symbol] = bar["at"]
    spent = 0.
    position = next((p for p in eligible if p["status"] == "open"), None)
    buy = next((p for p in eligible if p["status"] == "pending" and p["side"] == "buy"), None)
    entered_at_limit = False
    if buy and not record.get("entry_paused") and lo <= buy["entry_limit"] and available:
        if op <= buy["stop_loss"]:
            buy.update(status="cancelled", outcome="opened_below_invalidation")
        else:
            price = min(op, buy["entry_limit"])
            size = min(buy["quantity"], available,
                       _quantity(opening_nav, spendable_cash, price, buy["stop_loss"], buy["weight_pct"]))
            if size:
                _fill(record, buy, "buy", size, price, bar, "entry_limit")
                spent = size * price * (1 + FEE)
                available -= size
                position = buy
                entered_at_limit = op > buy["entry_limit"]
    if position is buy and buy is not None and not available and lo <= buy["stop_loss"]:
        # The entry used all observed volume. Latch the stop for the next tradable print.
        position["stop_triggered"] = True
    if position and available:
        stop, target = position["stop_loss"], position["take_profit"]
        exit_plan = next((p for p in eligible if p["side"] == "sell" and p["status"] == "pending"), None)
        # A gap at the open comes first. If both exits are touched in an ambiguous minute,
        # assume the protective stop first. An intrabar limit entry cannot claim an earlier high.
        if position.get("stop_triggered") or op <= stop:
            price, reason = op, "stop_loss"
        elif op >= target and position is not buy:
            price, reason = op, "take_profit"
        elif exit_plan and op >= exit_plan["entry_limit"]:
            price, reason = op, "strategy_exit"
        elif lo <= stop:
            price, reason = stop, "stop_loss"
        elif (exit_plan and hi >= exit_plan["entry_limit"]
              and (entered_at_limit or hi < target or exit_plan["entry_limit"] <= target)):
            price, reason = exit_plan["entry_limit"], "strategy_exit"
        elif hi >= target and not entered_at_limit:
            price, reason = target, "take_profit"
        else:
            price, reason = None, None
        if price is not None:
            qty = min(account["positions"][symbol], available)
            _fill(record, exit_plan if reason == "strategy_exit" else position, "sell", qty, price, bar, reason)
    _nav(account)
    return spent


def update(key):
    """Poll liquid regular-session minute bars; paused intervals and stale quotes cannot create fills."""
    from . import macro_review
    original = desk.get(key)
    _native(original)
    if original.get("deleted_at") or original["state"] != "active":
        return original
    now = desk._now()
    local = now.astimezone(calendar.NY)
    session_day = local.date().isoformat()
    watch = {p["symbol"] for p in original["macro_plans"] if p["status"] in ACTIVE_PLANS}
    market, errors = {}, {}
    if (watch and calendar.session(local.date()) and
            calendar.opens(session_day) + MINUTE <= now <= _closing(session_day) + FRESHNESS):
        with ThreadPoolExecutor(max_workers=min(6, len(watch))) as pool:
            futures = {pool.submit(_market, symbol, original["account"]["actions_through"][symbol], now): symbol
                       for symbol in watch}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    market[symbol] = future.result()
                except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
                    errors[symbol] = f"{symbol} 行情未能核實 · {str(exc)[:240]}"
    with desk._conn(True) as conn:
        record = desk._read(conn, key)
        if (record.get("deleted_at") or record["state"] != "active" or
                record.get("resume_at") != original.get("resume_at")):
            return record
        macro_review.close_due(conn, record, now)
        account = record["account"]
        epoch = _timestamp(record.get("resume_at") or record["authorized_at"])
        changed, ticks = False, []
        for symbol, (bars, actions) in market.items():
            if account["actions_through"][symbol] < session_day:
                _actions(record, symbol, actions, session_day)
                changed = True
            prior = account["last_bars"].get(symbol)
            for bar in bars:
                at = _timestamp(bar["at"])
                if (epoch <= at and (not prior or at > _timestamp(prior)) and
                        timedelta(0) <= desk._now() - (at + MINUTE) <= FRESHNESS):
                    ticks.append((at, symbol, bar))
        changed |= macro_review.observe(conn, record, now, ticks, errors)
        for _, same_minute in groupby(sorted(ticks, key=lambda item: (item[0], item[1])), key=lambda item: item[0]):
            # No entry uses another instrument's closing mark or exit proceeds from this same minute.
            opening_nav, spendable = account["nav"], account["cash"]
            for _, symbol, bar in same_minute:
                spendable -= _step(record, symbol, bar, opening_nav, spendable)
            changed = True
        for plan in record["macro_plans"]:
            if plan["status"] == "pending" and _timestamp(plan["expires_at"]) <= now:
                plan.update(status="expired", outcome="validity_ended")
                changed = True
        if changed:
            _write(conn, record)
    if errors:
        raise ValueError(" / ".join(errors[s] for s in sorted(errors)))
    return record
