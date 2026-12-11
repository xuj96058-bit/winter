from copy import deepcopy
from datetime import date, datetime, timedelta
import json
import sys
import tempfile
import unittest

from runtime import ENGINE
from winter_agents.department_workflow import DepartmentWorkflow

if __package__:
    from .test_department_workflow import synthetic_backtests
else:
    from test_department_workflow import synthetic_backtests

sys.path.insert(0, str(ENGINE / "vendor/ndxbots/src"))
from winter_agents.department_paper import NY, PaperExecution


class LocalPaperBroker:
    """Offline substitute for the validated, whole-share USD SIMULATE transport."""
    def __init__(self):
        self.now = datetime(2026, 9, 18, 17, 0, tzinfo=NY)
        self.snapshot_data = {"env": "SIMULATE", "acc_id": 17, "nav": 10000.0, "cash": 10000.0,
                              "orders": [], "positions": {}, "sellable": {}}
        self.last_price = 100.0
        self.placed = []
        self.on_place = None
        self.strong = True

    def calendar(self, start, end):
        day = date.fromisoformat(start)
        sessions = []
        while day <= date.fromisoformat(end):
            if day.weekday() < 5:
                sessions.append({"date": day.isoformat(), "close_minute": 960})
            day += timedelta(days=1)
        return sessions

    def raw_closes(self, codes, day):
        signal = day == self.now.date().isoformat()
        return {"US.XLE": (110.0 if self.strong else 80.0) if signal else 100.0, "US.SPY": 100.0}

    def snapshot(self):
        return deepcopy(self.snapshot_data)

    def quote(self, codes):
        return {code: {"price": self.last_price, "open": 100.0, "updated_at": self.now.isoformat(),
                       "suspended": False, "lot_size": 1, "prev_close": 110.0 if self.strong else 80.0}
                for code in codes}

    def max_quantity(self, code, side, price, order_type, *, action):
        return 100

    def place(self, request):
        self.placed.append(request)
        if self.on_place:
            self.on_place(request)
        return "51"

    def report(self, filled, status):
        order = self.placed[-1]
        self.snapshot_data["orders"] = [dict(order_id="51", code=order.code, side=order.side, qty=order.qty,
                                            remark=order.remark, dealt_qty=filled,
                                            dealt_avg_price=self.last_price, status=status)]
        self.snapshot_data["positions"][order.code] = filled
        self.snapshot_data["sellable"][order.code] = filled


class PaperExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = synthetic_backtests()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow = DepartmentWorkflow(self.tmp.name)
        self.broker = LocalPaperBroker()
        self.service = self.new_service()
        self.versions = {}
        for target in (20, 25):
            self.versions[target] = self.workflow.record_backtest(str(target), self.results["XLE", target])["id"]
        self.seed_existing_executor(20)

    def seed_existing_executor(self, target):
        # Execution is tested against a pre-existing approved fixture in this
        # test's private temp directory. The risk department has no review API.
        version_id = self.versions[target]
        stamp = self.broker.now.isoformat()
        with self.workflow._db(write=True) as db:
            strategy_id = self.workflow._version(db, version_id)["strategy_id"]
            limits = {"position_limit_pct": 40, "account_limit_pct": 60}
            db.execute("UPDATE versions SET state='approved',review=? WHERE id=?", (json.dumps(limits), version_id))
            db.execute("INSERT OR REPLACE INTO executors VALUES (?,?,?)", (strategy_id, version_id, stamp))
            db.execute("INSERT INTO history(version_id,action,occurred_at) VALUES (?,?,?)", (version_id, "authorized", stamp))
        self.executor = {"version_id": version_id, "authorized_at": stamp}

    def new_service(self):
        return PaperExecution(self.workflow, broker_factory=lambda *args: self.broker, clock=lambda: self.broker.now)

    def prepare(self):
        return self.service.prepare(self.executor["version_id"], self.executor["authorized_at"], "127.0.0.1", 11111, 17)

    def market_open(self):
        self.broker.now = datetime(2026, 9, 21, 9, 31, tzinfo=NY)

    def test_offline_prepare_limits_cash_submit_and_reconcile(self):
        self.broker.snapshot_data["cash"] = 410.0
        plan = self.prepare()
        self.assertEqual(plan["signal_date"], "2026-09-18")
        self.assertEqual(plan["lookback_date"], "2026-09-04")
        self.assertEqual(self.prepare()["id"], plan["id"])
        self.assertEqual(self.broker.placed, [])
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True)
        self.market_open()
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=False)
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True)
        preview = self.service.preview(plan["id"])["order_preview"]
        self.assertEqual(self.broker.placed, [])
        order = self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        self.assertEqual((order["side"],order["qty"],order["version_id"]), ("BUY", 4, self.versions[20]))
        self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        self.assertEqual(len(self.broker.placed), 1)
        self.broker.report(1, "FILLED_PART")
        self.assertEqual(self.service.reconcile(plan["id"])["filled_qty"], 1)
        self.broker.report(4, "FILLED_ALL")
        final = self.service.reconcile(plan["id"])
        self.assertEqual((final["broker_position"],final["expected_position"]), (4, 4))
        self.assertEqual(self.new_service().list_plans(plan["strategy_id"])[0], final)
        active, = self.workflow.snapshot()["executors"]
        self.assertEqual((active["state"],active["last_cycle_status"],active["filled_qty"]),
                         ("paper_cycle_recorded", "FILLED_ALL", 4))
        self.assertTrue(active["position_verified"])
        self.workflow.deactivate(plan["strategy_id"], version_id=plan["version_id"])
        stored = self.workflow.snapshot()
        history, = stored["paper_cycles"]
        self.assertEqual((history["id"], history["filled_qty"], history["current_authorization"]), (plan["id"], 4, False))
        self.assertTrue(set(history).isdisjoint({"account", "host", "port", "nav"}))
        former = next(v for v in stored["versions"] if v["id"] == plan["version_id"])
        self.assertEqual((former["execution_state"], former["last_authorized_at"]), ("deactivated", plan["authorized_at"]))

    def test_timeout_preserves_order_intent_and_rejects_foreign_fills(self):
        plan = self.prepare()
        self.market_open()
        def timeout(request):
            raise TimeoutError("response lost")
        self.broker.on_place = timeout
        preview = self.service.preview(plan["id"])["order_preview"]
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        pending = self.new_service().submit(plan["id"], confirmed=True, preview_id=preview["id"])
        self.assertEqual(pending["status"], "unknown")
        self.assertEqual(self.workflow.snapshot()["executors"][0]["last_cycle_status"], "unknown")
        self.assertEqual(len(self.broker.placed), 1)
        with self.assertRaises(ValueError):
            self.service.reconcile(plan["id"])
        self.broker.report(2, "FILLED_PART")
        self.broker.snapshot_data["orders"][0]["code"] = "US.SPY"
        with self.assertRaises(ValueError):
            self.service.reconcile(plan["id"])
        self.broker.report(pending["qty"], "FILLED_ALL")
        self.assertEqual(self.service.reconcile(plan["id"])["status"], "FILLED_ALL")
        self.assertEqual(len(self.broker.placed), 1)

    def test_version_change_and_account_identity_invalidate_plan(self):
        self.broker.snapshot_data["env"] = "REAL"
        with self.assertRaises(ValueError):
            self.prepare()
        self.broker.snapshot_data["env"] = "SIMULATE"
        plan = self.prepare()
        self.market_open()
        preview = self.service.preview(plan["id"])["order_preview"]
        self.broker.snapshot_data["acc_id"] = 19
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        self.broker.snapshot_data["acc_id"] = 17
        self.seed_existing_executor(25)
        self.assertEqual(self.workflow.snapshot()["executors"][0]["state"], "awaiting_futu_connection")
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        self.assertEqual(self.broker.placed, [])

    def test_fill_report_observed_during_acknowledgement_never_regresses(self):
        plan = self.prepare()
        self.market_open()
        parallel = self.new_service()
        def concurrent_reconcile(request):
            self.broker.report(request.qty, "FILLED_ALL")
            parallel.reconcile(plan["id"])
        self.broker.on_place = concurrent_reconcile
        preview = self.service.preview(plan["id"])["order_preview"]
        self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])
        final = self.new_service().list_plans(plan["strategy_id"])[0]
        self.assertEqual(final["status"], "FILLED_ALL")
        self.assertEqual(final["filled_qty"], final["qty"])

    def test_current_limit_order_expenditure_cannot_exceed_authorized_allocation(self):
        plan = self.prepare()
        self.market_open()
        old = self.service.preview(plan["id"])["order_preview"]["id"]
        self.broker.last_price = 150.0
        current = self.service.submit(plan["id"], confirmed=True, preview_id=old)["order_preview"]
        self.assertNotEqual(old, current["id"])
        self.assertEqual(self.broker.placed, [])
        with self.assertRaises(ValueError):
            self.service.submit(plan["id"], confirmed=True, preview_id=old)
        order = self.service.submit(plan["id"], confirmed=True, preview_id=current["id"])
        self.assertLessEqual(order["qty"] * order["limit_price"], plan["target_dollars"])

    def test_reconcile_reports_position_discrepancy_and_can_verify_again(self):
        plan = self.prepare()
        self.market_open()
        preview = self.service.preview(plan["id"])["order_preview"]
        qty = self.service.submit(plan["id"], confirmed=True, preview_id=preview["id"])["qty"]
        self.broker.report(qty, "FILLED_ALL")
        self.broker.snapshot_data["positions"]["US.XLE"] = qty - 1
        pending = self.service.reconcile(plan["id"])
        self.assertFalse(pending["position_verified"])
        self.assertEqual(pending["filled_qty"], qty)
        self.broker.snapshot_data["positions"]["US.XLE"] = qty
        self.assertTrue(self.service.reconcile(plan["id"])["position_verified"])
class WinterCliConsentTests(unittest.TestCase):
    def test_standalone_worker_cannot_grant_blanket_consent_through_winter(self):
        from scripts import run_ndx
        from unittest.mock import patch
        with patch.object(sys, "path", list(sys.path)), patch.object(run_ndx.runpy, "run_module", side_effect=AssertionError), patch("builtins.print"):
            self.assertEqual(run_ndx.main(["paper", "run", "--acc-id", "1", "--submit"]), 2)
            self.assertEqual(run_ndx.main(["paper", "tick", "--acc-id", "1", "--sub"]), 2)
