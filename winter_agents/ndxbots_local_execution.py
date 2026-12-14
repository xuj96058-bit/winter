"""Connect the native NDXBots execution state machine only to Winter's local ledger."""
from contextlib import nullcontext
from datetime import datetime, timedelta
import math

from . import vibe_paper_desk as desk, vibe_paper_quotes as sessions


class _StopFlag:
    def exists(self):
        return False


class _TransactionStore:
    """The caller's SQLite write transaction owns locking and durable commit."""
    stop_path = _StopFlag()

    def __init__(self, pending):
        self.pending = pending

    def load(self):
        return self.pending.get("engine")

    def save(self, state):
        self.pending["engine"] = state

    def locked(self):
        return nullcontext()


def new_session(plan):
    from ndxbots.paper.engine import install_plan
    pending = dict(trade_date=plan["execution_date"], plan=plan, orders=[])
    install_plan(_TransactionStore(pending), plan)
    return pending


def session_close(plan):
    return sessions.opens(plan["execution_date"]) + timedelta(minutes=plan["close_minute"] - 570)


def verify_terms(order, record):
    original = {k: v for k, v in order.items() if k not in {
        "id", "status", "approved_at", "filled_at", "fill_price", "reason"}}
    if (desk._hash(original) != order["id"] or order["account_id"] != record["id"] or
            order["strategy_id"] != record["candidate"]["id"] or order["plan_id"] != record["pending"]["engine"]["plan_id"]):
        raise ValueError("委託條件或專屬帳戶與原預覽不符。")


class _LocalBook:
    """The native engine's 'place' produces an unsigned proposal. Only settle() can trade."""
    def __init__(self, record, bars, at):
        self.record = record
        self.account = record["account"]
        self.pending = record["pending"]
        self.plan = self.pending["plan"]
        self.at = at
        self.bars = bars
        self.fee = self.plan["cost_bps"] / 10000

    def quote(self, codes):
        result = {}
        for code in codes:
            rows = self.bars.get(code, [])
            if not rows or datetime.fromisoformat(rows[0]["at"]) != sessions.opens(self.pending["trade_date"]):
                raise ValueError(f"{code} 缺少正常交易時段的開市分鐘線。")
            last = rows[-1]
            completed = datetime.fromisoformat(last["at"]) + timedelta(minutes=1)
            result[code] = dict(updated_at=completed.isoformat(), open=rows[0]["open"],
                                price=last["close"], prev_close=last["prev_close"], lot_size=1, suspended=False)
        return result

    def snapshot(self):
        observed = []
        statuses = dict(awaiting_confirmation="SUBMITTED", approved="SUBMITTED", filled="FILLED_ALL",
                        expired="CANCELLED_ALL", blocked="FAILED")
        for order in self.pending["orders"]:
            verify_terms(order, self.record)
            observed.append(dict(order_id=order["local_id"], remark=order["remark"], code=order["code"],
                                 side=order["side"], qty=order["quantity"], status=statuses[order["status"]],
                                 dealt_qty=order["quantity"] if order["status"] == "filled" else 0,
                                 dealt_avg_price=order.get("fill_price", 0.0)))
        return dict(env="SIMULATE", acc_id=self.account["acc_id"], positions=self.account["positions"],
                    cash=self.account["cash"], nav=self.account["nav"], orders=observed)

    def max_quantity(self, code, side, price, kind, *, action):
        if action == "exit":
            return abs(self.account["positions"].get(code, 0))
        if side == "BUY":
            return math.floor(max(0.0, self.account["cash"]) / (price * (1 + self.fee)))
        return 2**53 - 1  # Local simulated borrow; the native plan caps exposure and name count.

    def place(self, request):
        state = self.pending["engine"]
        intent = state["orders"][-1]
        leg = next(l for l in self.plan["legs"] if l["key"] == intent["leg"])
        order_type = request.order_type
        closes = session_close(self.plan)
        expires = closes - timedelta(minutes=5) if intent["phase"] in ("atr_limit", "initial") else closes
        condition = ("確認後第一個有成交量的完整分鐘，以該分鐘開市價模擬成交。 / "
                     "Fill at the open of the first subsequent completed minute with volume." if order_type == "MARKET"
                     else f"確認後從下一個完整分鐘起，以 USD {request.price:g} 的限價或更佳價模擬成交。 / "
                          f"From the next full minute with volume, fill at USD {request.price:g} or better.")
        terms = dict(account_id=self.record["id"], strategy_id=self.record["candidate"]["id"],
                     local_id=str(len(self.pending["orders"]) + 1), remark=request.remark,
                     plan_id=state["plan_id"], code=request.code, side=request.side, quantity=request.qty,
                     order_type=order_type, limit_price=request.price, action=leg["action"], phase=intent["phase"],
                     sizing_price=intent.get("sizing_price") or self.quote([leg["code"]])[leg["code"]]["price"],
                     price_condition=condition, created_at=self.at.isoformat(), expires_at=expires.isoformat(),
                     execution_date=self.plan["execution_date"])
        from . import paper_mandates
        order = dict(terms, id=desk._hash(terms), status="awaiting_confirmation", approved_at=None)
        paper_mandates.apply(self.record, order, self.at)
        self.pending["orders"].append(order)
        return terms["local_id"]

    def cancel(self, order_id):
        order = next(o for o in self.pending["orders"] if o["local_id"] == order_id)
        if order["status"] in ("awaiting_confirmation", "approved"):
            order["status"] = "expired"

    def settle(self):
        for order in self.pending["orders"]:
            verify_terms(order, self.record)
            expiry = datetime.fromisoformat(order["expires_at"])
            if order["status"] == "approved":
                self._match(order, expiry)
            if self.at >= expiry and order["status"] in ("approved", "awaiting_confirmation"):
                order["status"] = "expired"

    def _match(self, order, expiry):
        approved = datetime.fromisoformat(order["approved_at"])
        limit = order["limit_price"]
        buy = order["side"] == "BUY"
        # A regular bar's OHLC is observable only after it closes. A bar that
        # had already begun at authorisation can never be used as a fill.
        for b in self.bars.get(order["code"], []):
            at = datetime.fromisoformat(b["at"])
            if not approved < at < expiry or at + timedelta(minutes=1) > self.at or b["volume"] <= 0:
                continue
            price = b["open"]
            if limit is not None:
                if (buy and b["low"] > limit) or (not buy and b["high"] < limit):
                    continue
                price = min(price, limit) if buy else max(price, limit)
            from . import paper_mandates
            if not paper_mandates.fill_allowed(self.record, order, price, at):
                order.update(status="blocked", reason="local_mandate_expired_or_limit")
                return
            self._fill(order, price, at)
            return

    def _fill(self, order, price, bar_start):
        code, quantity = order["code"], order["quantity"]
        delta = quantity if order["side"] == "BUY" else -quantity
        held = self.account["positions"].get(code, 0)
        fee = quantity * price * self.fee
        cash = self.account["cash"] - delta * price - fee
        slots = len(self.account["positions"])
        if (cash < -1e-7 or (order["action"] == "exit" and (held * delta >= 0 or quantity > abs(held)))
                or (order["action"] == "entry" and (held * delta < 0 or (not held and slots >= self.plan["max_hold"])))):
            order.update(status="blocked", reason="實際價格、資金或持倉不符合已確認條件。")
            return
        self.account["cash"] = max(0.0, cash)
        if held + delta:
            self.account["positions"][code] = held + delta
            self.account["marks"][code] = price
        else:
            self.account["positions"].pop(code, None)
            self.account["marks"].pop(code, None)
        order.update(status="filled", filled_at=bar_start.isoformat(), fill_price=price)
        self.record["journal"].append(dict(order_id=order["id"], account_id=order["account_id"], code=code,
                                           side=order["side"], action=order["action"], quantity=quantity,
                                           price=price, fee=fee, filled_at=bar_start.isoformat(),
                                           observed_at=self.at.isoformat(), cash_after=self.account["cash"]))


def mark_nav(account):
    account["nav"] = account["cash"] + sum(q * account["marks"][s] for s,q in account["positions"].items())


def tick(record, bars, at):
    from ndxbots.paper.engine import PaperEngine, plan_id
    from ndxbots.paper.validation import validate_state
    pending = record["pending"]
    plan = pending["plan"]
    validate_state(pending["engine"])
    if (plan != pending["engine"]["plan"] or plan_id(plan) != pending["engine"]["plan_id"]
            or plan["acc_id"] != record["account"]["acc_id"]):
        raise ValueError("NDXBots 執行計劃與已保存版本不符。")
    local = _LocalBook(record, bars, at)
    local.settle()
    # No broker SDK, credentials or external trade connection exists on this adapter.
    if not record.get("end_after_fill"):
        engine = PaperEngine(_TransactionStore(pending), local)
        engine.tick(at, submit=True)
    observed = {}
    for code in record["account"]["positions"]:
        rows = bars.get(code, [])
        if rows:
            record["account"]["marks"][code] = rows[-1]["close"]
            observed[code] = datetime.fromisoformat(rows[-1]["at"]) + timedelta(minutes=1)
    if observed and len(observed) == len(record["account"]["positions"]):
        record["account"]["marked_at"] = min(observed.values()).isoformat()
    mark_nav(record["account"])
