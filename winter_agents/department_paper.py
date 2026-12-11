"""Manual Futu SIMULATE execution of an authorized Winter sector strategy."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_DOWN
import json
import math
from threading import Lock
from uuid import uuid4
from zoneinfo import ZoneInfo

from ndxbots.order import OrderRequest
from ndxbots.paper.engine import ACTIVE, TERMINAL
from ndxbots.paper.transport import IsolatedPaperBroker

NY = ZoneInfo("America/New_York")
_SCHEMA = """CREATE TABLE IF NOT EXISTS paper_cycles (
    id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, version_id TEXT NOT NULL REFERENCES versions(id),
    account TEXT NOT NULL, signal_date TEXT NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL,
    UNIQUE(strategy_id, signal_date))"""


def _broker(host, port, account):
    from ndxbots.config import load_settings
    from early_winter.workbench.broker import validate_connection
    host, port = validate_connection(host, port)
    if not str(account).isascii() or not str(account).isdecimal() or int(account) < 1:
        raise ValueError("請選擇 Futu 模擬帳戶。 / Select a Futu paper account.")
    return IsolatedPaperBroker(replace(load_settings(), futu_host=host, futu_port=port), int(account), timeout=12)


def _window(calendar, now):
    sessions = sorted(calendar, key=lambda entry: entry["date"])
    for i in range(10, len(sessions) - 1):
        day = date.fromisoformat(sessions[i]["date"])
        subsequent = date.fromisoformat(sessions[i + 1]["date"])
        close = datetime.combine(day, time.min, NY) + timedelta(minutes=sessions[i]["close_minute"])
        opening = datetime.combine(subsequent, time(9, 30), NY)
        if day.isocalendar()[:2] != subsequent.isocalendar()[:2] and close <= now < opening:
            return sessions[i - 10]["date"], day.isoformat(), opening.isoformat()
    raise ValueError("請在一週最後交易日收市後、下個交易日開市前準備訊號。 / "
                     "Prepare after the weekly close and before the next session opens.")


def _data(row):
    return json.loads(row["record"])


class PaperExecution:
    def __init__(self, workflow, *, broker_factory=_broker, clock=None):
        self.workflow = workflow
        self.broker_factory = broker_factory
        self.clock = clock or (lambda: datetime.now(NY))
        self.lock = Lock()
        with workflow._db(write=True) as db:
            db.execute(_SCHEMA)

    @staticmethod
    def _save(db, plan):
        db.execute("""UPDATE paper_cycles SET status=?,record=? WHERE id=?""",
                   (plan["status"], json.dumps(plan, allow_nan=False), plan["id"]))
        return plan

    def list_plans(self, strategy_id):
        with self.workflow._db() as db:
            return [_data(row) for row in db.execute(
                "SELECT record FROM paper_cycles WHERE strategy_id=? ORDER BY rowid DESC", (strategy_id,))]

    def _active(self, db, version_id, authorized_at):
        version = self.workflow._version(db, version_id)
        active = db.execute("SELECT * FROM executors WHERE version_id=?", (version_id,)).fetchone()
        if version["state"] != "approved" or not active or active["authorized_at"] != authorized_at:
            raise ValueError("執行授權已變更，請重新選取已啟用版本。 / Select the currently authorized version.")
        return version

    def prepare(self, version_id, authorized_at, host, port, account):
        with self.workflow._db() as db:
            version = self._active(db, version_id, authorized_at)
        broker = self.broker_factory(host, port, account)
        now = self.clock()
        calendar = broker.calendar((now.date() - timedelta(days=40)).isoformat(),
                                   (now.date() + timedelta(days=12)).isoformat())
        start, signal, opens_at = _window(calendar, now)
        code = "US." + version["symbol"]
        prices_then = broker.raw_closes([code, "US.SPY"], start)
        prices_now = broker.raw_closes([code, "US.SPY"], signal)
        strong = prices_now[code] / prices_then[code] > prices_now["US.SPY"] / prices_then["US.SPY"]
        snapshot = broker.snapshot()
        self._verify_account(snapshot, account)
        target = version["target_pct"] if strong else 0.0
        plan = dict(id=uuid4().hex, code=code, strategy_id=version["strategy_id"], version_id=version_id,
                    authorized_at=authorized_at, account=str(snapshot["acc_id"]), environment="SIMULATE",
                    host=host, port=port, signal_date=signal, lookback_date=start, opens_at=opens_at,
                    closes_then=prices_then, closes_signal=prices_now, target_pct=target, nav=snapshot["nav"],
                    target_dollars=snapshot["nav"] * target / 100, status="prepared", filled_qty=0,
                    prepared_at=self.clock().isoformat())
        if self.clock() >= datetime.fromisoformat(opens_at):
            raise ValueError("已錯過本週訊號的準備時段。 / The preparation window has closed.")
        with self.workflow._db(write=True) as db:
            self._active(db, version_id, authorized_at)
            old = db.execute("SELECT * FROM paper_cycles WHERE strategy_id=? AND signal_date=?",
                             (version["strategy_id"], signal)).fetchone()
            if old:
                previous = _data(old)
                if all(previous[k] == plan[k] for k in ("version_id", "authorized_at", "account", "host", "port")):
                    return previous
                if previous["status"] != "prepared":
                    raise ValueError("此交易週已有執行紀錄。 / This week already has an execution record.")
                db.execute("DELETE FROM paper_cycles WHERE id=?", (previous["id"],))
            db.execute("INSERT INTO paper_cycles VALUES(?,?,?,?,?,?,?)",
                       (plan["id"], version["strategy_id"], version_id, plan["account"], signal,
                        plan["status"], json.dumps(plan, allow_nan=False)))
        return plan

    @staticmethod
    def _verify_account(snapshot, account):
        if snapshot["env"] != "SIMULATE" or str(snapshot["acc_id"]) != str(account):
            raise ValueError("Futu 模擬帳戶與授權不符。 / Futu paper account mismatch.")

    @staticmethod
    def _load(db, plan_id):
        row = db.execute("SELECT record FROM paper_cycles WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise ValueError("找不到模擬執行紀錄。 / Unknown paper execution record.")
        return _data(row)

    def _get(self, plan_id):
        with self.workflow._db() as db:
            return self._load(db, plan_id)

    def _connection(self, plan):
        return self.broker_factory(plan["host"], plan["port"], plan["account"])

    def _check_open(self, plan):
        now = self.clock()
        opened = datetime.fromisoformat(plan["opens_at"])
        if not opened <= now < opened + timedelta(minutes=5):
            raise ValueError("只可在指定美股交易日開市後五分鐘內確認。 / Confirm during the first five minutes of the scheduled session.")
        return now

    def preview(self, plan_id):
        """Quote a single, fully specified order without sending it."""
        return self._quote_or_submit(plan_id, None)

    def submit(self, plan_id, confirmed=False, preview_id=None):
        if confirmed is not True or not isinstance(preview_id, str) or not preview_id:
            raise ValueError("請先取得預覽，並確認該筆 Futu 模擬委託。 / Confirm the specific previewed paper order.")
        return self._quote_or_submit(plan_id, preview_id)

    def _quote_or_submit(self, plan_id, preview_id):
        with self.lock:
            plan = self._get(plan_id)
            if plan["status"] != "prepared":
                return plan
            with self.workflow._db() as db:
                self._active(db, plan["version_id"], plan["authorized_at"])
            self._check_open(plan)
            broker = self._connection(plan)
            snapshot = broker.snapshot()
            self._verify_account(snapshot, plan["account"])
            if any(row["status"] not in TERMINAL for row in snapshot["orders"]):
                raise ValueError("帳戶有未完成委託，請先核對。 / Reconcile open account orders first.")
            code = plan["code"]
            prices = broker.quote([*dict.fromkeys([code, *snapshot["positions"]])])
            now = self._check_open(plan)
            for q in prices.values():
                stamp = datetime.fromisoformat(q["updated_at"])
                if q["suspended"] or not 0 <= (now - stamp).total_seconds() <= 90:
                    raise ValueError("行情已暫停或過期。 / A required quote is suspended or stale.")
            quote = prices[code]
            if not math.isclose(quote["prev_close"], plan["closes_signal"][code], rel_tol=0.0001, abs_tol=0.01):
                raise ValueError("前收市價已變更，請核對公司行動。 / The prior close changed. Check corporate actions.")
            held = snapshot["positions"].get(code, 0)
            with self.workflow._db(write=True) as db:
                plan = self._load(db, plan_id)
                if plan["status"] != "prepared":
                    return plan
                version = self._active(db, plan["version_id"], plan["authorized_at"])
                prior = [_data(row) for row in db.execute(
                    "SELECT record FROM paper_cycles WHERE account=? AND status NOT IN ('prepared','no_order')",
                    (plan["account"],))]
                if any(p["status"] not in TERMINAL for p in prior):
                    raise ValueError("請先核對上一筆模擬委託。 / Reconcile the previous paper order first.")
                owned = sum(p["filled_qty"] * (1 if p["side"] == "BUY" else -1)
                            for p in prior if p["strategy_id"] == plan["strategy_id"])
                if held != owned:
                    raise ValueError("帳戶持倉與策略成交紀錄不符。 / The account position differs from this strategy’s fills.")
                cap = min(json.loads(r[0])["account_limit_pct"] for r in db.execute(
                    "SELECT review FROM versions JOIN executors ON executors.version_id=versions.id"))
                nav = snapshot["nav"]
                # The whole-share limit price bounds spending even if the opening print moves.
                limit = Decimal(str(quote["price"])).quantize(
                    Decimal("0.01") if quote["price"] >= 1 else Decimal("0.0001"), rounding=ROUND_DOWN)
                price = float(limit)
                other_gross = math.fsum(abs(qty) * prices[ticker]["price"] for ticker, qty in
                                        snapshot["positions"].items() if ticker != code)
                if price <= 0:
                    raise ValueError("行情價格不足以產生有效限價。 / Quote is below the supported tick.")
                target = min(plan["target_dollars"] / quote["open"], nav * plan["target_pct"] / 100 / price,
                             nav * version["review"]["position_limit_pct"] / 100 / price,
                             max(0, nav * cap / 100 - other_gross) / price)
                delta = math.floor(target) - held
                side = "BUY" if delta > 0 else "SELL"
                available = (math.floor(snapshot["cash"] / (price * (1 + version["commission_bps"] / 10000)))
                             if delta > 0 else snapshot["sellable"].get(code, 0))
                qty = min(abs(delta), available)
                if qty:
                    qty = min(qty, broker.max_quantity(code, side, price, "LIMIT",
                                                       action="entry" if side == "BUY" else "exit"))
                self._check_open(plan)
                if qty == 0:
                    plan.update(status="no_order", held_qty=held, order_preview=None)
                    return self._save(db, plan)
                terms = dict(account=plan["account"], host=plan["host"], port=plan["port"], mode="SIMULATE",
                             version_id=plan["version_id"], authorized_at=plan["authorized_at"],
                             code=code, side=side, qty=qty, order_type="LIMIT", limit_price=price,
                             estimated_notional=round(qty * price, 4), opens_at=plan["opens_at"])
                preview = plan.get("order_preview") or {}
                if preview.get("terms") != terms:
                    preview = dict(id=uuid4().hex, terms=terms, created_at=self.clock().isoformat())
                    plan["order_preview"] = preview
                    return self._save(db, plan)
                if preview_id is None:
                    return plan
                if preview_id != preview["id"]:
                    raise ValueError("委託預覽已更新，請重新確認。 / Review and confirm the current order preview.")
                request = OrderRequest(code, side, qty, price=price, remark="win-" + plan_id)
                plan.update(status="submitting", qty=qty, side=side, limit_price=price, remark=request.remark,
                            held_before=held, submitted_at=self.clock().isoformat(), confirmed_preview=preview["id"])
                self._save(db, plan)  # commit intent before external submission
            try:
                acknowledgement = broker.place(request)
            except Exception:
                with self.workflow._db(write=True) as db:
                    plan = self._load(db, plan_id)
                    if plan["status"] == "submitting":
                        plan["status"] = "unknown"
                        self._save(db, plan)
                raise ValueError("委託結果待核對，請讀取 Futu 回報。 / Order outcome unknown. Reconcile with Futu.") from None
            with self.workflow._db(write=True) as db:
                plan = self._load(db, plan_id)
                if plan.get("order_id", acknowledgement) != acknowledgement:
                    raise ValueError("Futu 確認的委託編號有差異。 / Broker order acknowledgement mismatch.")
                plan["order_id"] = acknowledgement
                if plan["status"] in {"submitting", "unknown"}:
                    plan["status"] = "submitted"
                return self._save(db, plan)

    def reconcile(self, plan_id):
        with self.lock:
            plan = self._get(plan_id)
            if "remark" not in plan:
                return plan
            snapshot = self._connection(plan).snapshot()
            self._verify_account(snapshot, plan["account"])
            rows = [r for r in snapshot["orders"] if r["remark"] == plan["remark"] or
                    ("order_id" in plan and r["order_id"] == plan["order_id"])]
            if not rows and plan["status"] in TERMINAL:
                return plan
            if len(rows) != 1:
                raise ValueError("找不到唯一對應的委託，請核對 Futu 紀錄。 / Verify this order in the Futu account.")
            order = rows[0]
            with self.workflow._db(write=True) as db:
                plan = self._load(db, plan_id)
                status, filled = order["status"], order["dealt_qty"]
                if (any(order[k] != plan[k] for k in ("code", "side", "qty", "remark"))
                        or order["order_id"] != plan.get("order_id", order["order_id"])
                        or status not in ACTIVE | TERMINAL or not plan["filled_qty"] <= filled <= plan["qty"]
                        or (status == "FILLED_ALL" and filled != plan["qty"])
                        or (plan["status"] in TERMINAL and (status != plan["status"] or filled != plan["filled_qty"]
                            or order["dealt_avg_price"] != plan["average_fill"]))):
                    raise ValueError("Futu 委託回報與原紀錄不符。 / Futu order identity or fills do not match.")
                later = db.execute("""SELECT 1 FROM paper_cycles WHERE account=? AND strategy_id=?
                    AND signal_date>? AND status NOT IN ('prepared','no_order')""",
                    (plan["account"], plan["strategy_id"], plan["signal_date"])).fetchone()
                if later and plan["status"] in TERMINAL:
                    return plan
                expected = plan["held_before"] + filled * (1 if plan["side"] == "BUY" else -1)
                position = snapshot["positions"].get(plan["code"], 0)
                plan.update(status=status, order_id=order["order_id"], filled_qty=filled,
                            average_fill=order["dealt_avg_price"], broker_position=position, expected_position=expected,
                            position_verified=position == expected, reconciled_at=self.clock().isoformat())
                return self._save(db, plan)
