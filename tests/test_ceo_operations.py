"""Read-only CEO projections from disposable, synthetic local receipts."""
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch
import zlib

from winter_agents import ceo_operations as ops, research_budget


class Operations(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(ops, "storage_root", return_value=self.root))
        self.now = datetime(2026, 12, 13, 16, 0, tzinfo=ops.UTC)
        self.day = self.now.astimezone(ops.HK).date()

    def iso(self, seconds=0):
        return (self.now + timedelta(seconds=seconds)).isoformat()

    def store(self, name, schema):
        path = self.root / ops.STORES[name]
        path.parent.mkdir(exist_ok=True, parents=True)
        db = self.enterContext(closing(sqlite3.connect(path, isolation_level=None)))
        db.executescript(schema)
        return db

    def receipt(self, relative, **values):
        path = self.root / "data/ops" / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(values), encoding="utf-8")
        return path

    def view(self):
        result = ops.snapshot(self.now)
        self.assertNotIn("PRIVATE_DIAGNOSTIC", json.dumps(result))
        for alert in result["alerts"]:
            self.assertEqual(set(alert), {"code", "level", "zh", "en", "target"})
            self.assertIn(alert["target"], {"automation", "auto-run", "execution", "settings", "news", "strategy", "risk"})
        return result, {item["code"] for item in result["alerts"]}

    def test_empty_install_stays_empty_and_unknown(self):
        with patch.object(ops.sqlite3, "connect", side_effect=AssertionError):
            view, codes = self.view()
        self.assertIsNone(view["budget"]["spent"])
        self.assertIsNone(view["budget"]["available"])
        self.assertIsNone(view["workers_ok"])
        self.assertIsNone(view["supervisor"])
        self.assertIsNone(view["auto_enabled"])
        self.assertIsNone(view["macro_state"])
        self.assertNotIn("macro_waiting_cloud", codes)
        self.assertEqual(list(self.root.iterdir()), [])
        with self.assertRaises(ValueError):
            ops.snapshot(self.now.replace(tzinfo=None))

    def test_budget_matches_hong_kong_ledger_without_sweeps_or_schema_writes(self):
        db = self.store("commander", research_budget.DAILY_LEDGER_SCHEMA)
        for i, (state, reservation, charge, estimate, expiry, day) in enumerate([
            ("settled", 2, 0.4, 0, 0, 0), ("settled", 1, 0.1, 1, 0, 0),
            ("reserved_unsubmitted", 1, None, 0, 0, 0), ("reserved_unsubmitted", 0.6, None, 0, 30, 0),
            ("in_flight", 0.4, None, 0, -1, 0), ("in_flight", 0.8, None, 0, 1, 0),
            ("expired_uncertain", 0.3, 0.3, 1, 0, 0), ("released", 3, 0, 0, 0, 0),
            ("settled", 4, 4, 0, 0, -1),
        ]):
            db.execute("INSERT INTO daily_budget_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (str(i), (self.day + timedelta(days=day)).isoformat(), "job", "stage", 1, state,
                        reservation, charge, estimate, self.iso(expiry), self.iso(), self.iso()))
        before = list(db.iterdump())
        original, statements = sqlite3.connect, []

        def connect(database, **kwargs):
            self.assertTrue(database.endswith("?mode=ro"))
            self.assertTrue(kwargs["uri"])
            conn = original(database, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        with patch.object(ops.sqlite3, "connect", side_effect=connect):
            view, codes = self.view()
        self.assertTrue(statements)
        self.assertTrue(all(q.startswith(("PRAGMA query_only=ON", "BEGIN", "SELECT")) for q in statements))
        self.assertEqual(before, list(db.iterdump()))
        self.assertEqual(view["budget"], dict(spent=1.2, reserved=1.4, estimated=0.8, available=2.4, limit=5.0))
        self.assertIn("budget_estimated", codes)
        db.execute("UPDATE daily_budget_ledger SET charged_usd=4 WHERE reservation_id='0'")
        view, codes = self.view()
        self.assertEqual(view["budget"]["available"], 0.0)
        self.assertIn("budget_full", codes)

    def test_supervisor_offline_and_stale_worker_statuses_are_independent(self):
        self.receipt("status.json", mode="managed", observed_at=self.iso(),
                     alerts=[dict(level="error", message="PRIVATE_DIAGNOSTIC", code="PRIVATE_DIAGNOSTIC")])
        db = self.store("automation", "CREATE TABLE heartbeat(name, updated_at, state, detail);")
        for name, state, seconds in [("quant", "running", -1799), ("news", "ok", -301),
                                     ("paper", "failed", 0), ("strategy", "ok", 121), ("other", "ok", 0)]:
            db.execute("INSERT INTO heartbeat VALUES(?,?,?,?)", (name, self.iso(seconds), state, "PRIVATE_DIAGNOSTIC"))
        view, codes = self.view()
        self.assertEqual((view["workers_ok"], view["workers_total"]), (1, 4))
        self.assertEqual(view["supervisor"], "managed")
        self.assertEqual(view["alerts"][0]["level"], "error")
        self.assertIn("worker_health", codes)
        self.receipt("status.json", mode="observing", observed_at=self.iso(-ops.STALE - 1))
        db.execute("UPDATE heartbeat SET state='ok',updated_at=?", (self.iso(),))
        view, codes = self.view()
        self.assertEqual(view["workers_ok"], 4)
        self.assertEqual(view["supervisor"], "offline")
        self.assertNotIn("worker_health", codes)

    def test_live_budget_uses_committed_wal_without_mutating_the_ledger(self):
        db = self.store("commander", "PRAGMA journal_mode=WAL;" + research_budget.DAILY_LEDGER_SCHEMA)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO daily_budget_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("today", self.day.isoformat(), "job", "stage", 1, "settled", 2, 0.5, 0,
                    self.iso(), self.iso(), self.iso()))
        path = self.root / ops.STORES["commander"]
        wal = Path(str(path) + "-wal")
        self.assertGreater(wal.stat().st_size, 0)
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE daily_budget_ledger SET charged_usd=1")
        before = (path.read_bytes(), wal.read_bytes())
        self.assertEqual(self.view()[0]["budget"]["spent"], 0.5)
        self.assertEqual(before, (path.read_bytes(), wal.read_bytes()))
        db.commit()
        self.assertEqual(self.view()[0]["budget"]["spent"], 1.0)

    def test_backup_receipt_requires_matching_archive_and_registration(self):
        slot = f"winter-{self.day.toordinal() % 7}.zip"
        receipt = self.receipt("backups/latest.json", verified_at=self.iso(), day=self.day.isoformat(),
                               file=slot, stores=2, covered=["paper", "commander"])
        self.assertIsNone(self.view()[0]["backup_at"])
        (receipt.parent / slot).write_bytes(b"archive fixture")
        view, codes = self.view()
        self.assertEqual(view["backup_at"], self.iso())
        self.assertEqual(view["backup_stores"], 2)
        self.assertNotIn("backup_pending", codes)
        self.now += timedelta(days=1)
        self.assertIn("backup_pending", self.view()[1])
        receipt.write_text("PRIVATE_DIAGNOSTIC", encoding="utf-8")
        self.assertIsNone(self.view()[0]["backup_at"])

    def test_news_cycle_does_not_report_a_past_due_as_next_while_running(self):
        db = self.store("intents", "CREATE TABLE auto_control(id PRIMARY KEY,value);")

        def schedule(state, enabled=True, error=None):
            value = dict(enabled=enabled, state=state, last_error=error, next_due_at=self.iso(-1201),
                         heartbeat_at=self.iso(-1201), last_cycle={"detail": "PRIVATE_DIAGNOSTIC"})
            db.execute("INSERT OR REPLACE INTO auto_control VALUES(1,?)", (json.dumps(value),))
            return self.view()

        view, codes = schedule("partial")
        self.assertTrue(view["auto_enabled"])
        self.assertEqual(view["next_at"], self.iso(-1201))
        self.assertTrue({"auto_partial", "auto_overdue"} <= codes)
        view, codes = schedule("running")
        self.assertIsNone(view["next_at"])
        self.assertIn("auto_stalled", codes)
        self.assertIn("auto_failed", schedule("failed", error="PRIVATE_DIAGNOSTIC")[1])
        view, codes = schedule("manual", enabled=False)
        self.assertFalse(view["auto_enabled"])
        self.assertIsNone(view["next_at"])
        self.assertNotIn("auto_overdue", codes)

    def test_daily_news_is_independent_of_retired_proposal_schedule(self):
        daily = self.store("news_schedule","CREATE TABLE settings(name PRIMARY KEY,value);")
        for k, v in dict(enabled=True,state="complete",next_process_at=self.iso(120),
                         next_collection_at=self.iso(180),last_batch="PRIVATE_DIAGNOSTIC").items():
            daily.execute("INSERT INTO settings VALUES(?,?)",(k,json.dumps(v)))
        before = list(daily.iterdump())
        view, codes = self.view()
        self.assertTrue(view["daily_enabled"])
        self.assertNotIn("auto_unknown",codes)
        db = self.store("intents","CREATE TABLE auto_control(id PRIMARY KEY,value);")
        db.execute("INSERT INTO auto_control VALUES(1,?)",(json.dumps(dict(
            enabled=False,state="manual",next_due_at=self.iso(-1500),last_error="PRIVATE_DIAGNOSTIC")),))
        view, codes = self.view()
        self.assertTrue(view["daily_enabled"])
        self.assertEqual(view["daily_state"],"complete")
        self.assertFalse(view["auto_enabled"])
        self.assertFalse(any(code.startswith("auto_") for code in codes))
        self.assertEqual(before,list(daily.iterdump()))
        daily.execute("UPDATE settings SET value=? WHERE name='next_process_at'",(json.dumps(self.iso(-1201)),))
        self.assertIn("daily_overdue",self.view()[1])
        daily.execute("UPDATE settings SET value='false' WHERE name='enabled'")
        view, codes = self.view()
        self.assertFalse(view["daily_enabled"])
        self.assertNotIn("daily_overdue",codes)

    def test_macro_status_only_for_current_verified_accounts(self):
        desk = self.store("paper", """CREATE TABLE realtime_accounts(desk_id PRIMARY KEY);
            CREATE TABLE desks(id PRIMARY KEY,body,digest);
            INSERT INTO realtime_accounts VALUES('active'),('closed'),('inactive'),('other');""")
        research = self.store("research", "CREATE TABLE macro_status(account_id PRIMARY KEY,result);")
        for key in ("active", "closed", "inactive", "other", "unclaimed"):
            body = dict(id=key, state="paused" if key == "inactive" else "active", mode="forward_paper",
                        strategy_kind="ndxbots" if key == "other" else "macro",
                        resume_at=self.iso(-100), deleted_at=self.iso() if key == "closed" else None)
            raw = json.dumps(body).encode()
            desk.execute("INSERT INTO desks VALUES(?,?,?)", (key, zlib.compress(raw), sha256(raw).hexdigest()))
            if key != "active":
                research.execute("INSERT INTO macro_status VALUES(?,?)",
                                 (key, json.dumps(dict(state="waiting_cloud", updated_at=self.iso()))))
        view, codes = self.view()
        self.assertIsNone(view["macro_state"])
        self.assertNotIn("macro_waiting_cloud", codes)
        for state, target in [("waiting_cloud", "automation"), ("waiting_budget", "settings"),
                              ("waiting_news", "news"), ("waiting_market", "execution")]:
            result = dict(state=state, updated_at=self.iso(), reason="PRIVATE_DIAGNOSTIC")
            research.execute("INSERT OR REPLACE INTO macro_status VALUES('active',?)", (json.dumps(result),))
            view, codes = self.view()
            self.assertEqual(view["macro_state"], state)
            self.assertEqual(next(a["target"] for a in view["alerts"] if a["code"] == "macro_" + state), target)
        research.execute("UPDATE macro_status SET result=? WHERE account_id='active'",
                         (json.dumps(dict(state="waiting_cloud", updated_at=self.iso(-101))),))
        self.assertIsNone(self.view()[0]["macro_state"])
        desk.execute("UPDATE desks SET digest='PRIVATE_DIAGNOSTIC' WHERE id='active'")
        self.assertIn("macro_unknown", self.view()[1])
