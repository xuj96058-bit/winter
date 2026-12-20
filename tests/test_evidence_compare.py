"""Offline validation. The real transport is replaced, the shared budget ledger is not."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import evidence_compare as compare


class ValidationTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "budget.sqlite3"
        self.cache = self.root / "data/evidence_eval" / compare.VALIDATION
        self.key = "sk-dummy-test-validation"
        self.enterContext(patch.dict(os.environ, WINTER_BUDGET_DB=str(self.db), WINTER_MODEL_RATES_JSON="{}"))
        # AppTest uses a loopback socketpair for its Windows event loop.
        self.net = self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline")))
        self.http = self.enterContext(patch("early_winter.workbench.chat._send_json", side_effect=self.reply))

    def tearDown(self):
        self.net.assert_not_called()

    def reply(self, url, payload, headers):
        self.assertEqual(payload["model"], "gpt-6.2-sol")
        self.assertFalse(payload["store"])
        self.assertNotIn(self.key, str(payload))
        self.assertNotIn("gold", payload["input"])
        self.assertNotIn("answer", payload["input"])
        self.assertEqual(set(json.loads(payload["input"])), {"q1"})
        text = json.dumps({"q1":{"value":"NA", "refs":[]}})
        msg = dict(type="message", role="assistant", content=[dict(type="output_text", text=text)])
        return dict(model=payload["model"], status="completed", output=[msg],
                    usage=dict(input_tokens=1200, output_tokens=200))

    def validate(self, count, cap=3):
        return compare.run_validation(self.root, self.key, count, lambda _:None, max_usd=cap)

    def ledger(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            return db.execute("SELECT * FROM daily_budget_ledger ORDER BY rowid").fetchall()

    def test_extend_to_150_reuses_saved_results_and_preserves_fixed_and_historical_runs(self):
        existing = {"qwen":dict(packet=compare.PACKET, answers={next(iter(compare._cases(1))):dict(value="NA", refs=[])})}
        compare.ev.submit(self.root, compare.LAB, "validation", existing)
        compare.run(self.root, self.key, lambda _:None)
        old = compare.records(self.root)
        self.assertEqual(len(old), 10)
        self.assertEqual(self.validate(1)["submitted"], 1)
        self.assertEqual(self.validate(150)["submitted"], 150)
        self.assertEqual(self.validate(150, 0)["total"], 150)
        self.assertEqual(compare.records(self.root), old)
        self.assertEqual(self.http.call_count, 160)
        rows = self.ledger()
        self.assertEqual(len(rows), 160)
        self.assertEqual({r["job_id"] for r in rows[:10]}, {compare.JOB})
        self.assertNotEqual(rows[10]["job_id"], rows[11]["job_id"])
        self.assertEqual(len({r["job_id"] for r in rows[10:]}), 2)
        self.assertTrue(all(r["job_id"].startswith(compare.VALIDATION) for r in rows[10:]))
        self.assertTrue(all(r["state"] == "settled" and r["charged_usd"] == .008 for r in rows))
        history = compare.ev.history(self.root)
        self.assertEqual(history[-1]["arm"], "qwen")
        self.assertTrue(all(r["tag"] == "validation" for r in history))
        self.assertFalse(any(self.key.encode() in p.read_bytes() for p in self.root.rglob("*") if p.is_file()))

    def test_only_validation_packet_and_explicit_positive_budget_allow_sending(self):
        for n in (0, -1, 151, True, "1", 1.2):
            with self.subTest(count=n), self.assertRaises(ValueError):
                self.validate(n)
        with patch.object(compare.ev, "read", return_value=({"tag":"holdout"}, {"packet":compare.PACKET})):
            with self.assertRaises(ValueError):
                self.validate(12)
        for cap in (0, -1, float("inf"), True):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                self.validate(1, cap)
        compare.budget.set_task_limit(.001)
        with self.assertRaises(compare.paid_calls.PaidBudgetError):
            self.validate(150)
        self.http.assert_not_called()
        self.assertFalse(list(self.cache.glob("*.attempt")))

    def test_day_limit_and_available_budget_are_shared_with_other_jobs(self):
        reservation = compare.budget.reserve_paid_call(self.db, job_id="another-task", stage="test",
                                                       requested_usd=4.999, job_limit_usd=5)
        with self.assertRaises(compare.paid_calls.PaidBudgetError):
            self.validate(2)
        self.http.assert_not_called()
        compare.budget.settle_paid_call(self.db, reservation["reservation_id"], actual_usd=0, released=True)
        self.assertEqual(self.validate(2)["submitted"], 2)
        self.assertEqual(self.http.call_count, 2)

    def test_budget_stop_before_transport_preserves_progress_for_explicit_continuation(self):
        question = next(iter(compare._cases(5).values()))
        x, y, *_ = compare.paid_calls._reserve_cost(compare.cloud.request({"q1":question}, "sol"))
        with self.assertRaises(compare.paid_calls.PaidBudgetError):
            self.validate(5, x + y + .0001)
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(len(list(self.cache.glob("*.attempt"))), 1)
        self.validate(5)
        self.assertEqual(self.http.call_count, 5)
        self.assertNotEqual(self.ledger()[0]["job_id"], self.ledger()[1]["job_id"])

    def test_uncertain_transport_stays_charged_and_never_repeats(self):
        self.http.side_effect = TimeoutError("uncertain")
        with self.assertRaises(TimeoutError):
            self.validate(12)
        with self.assertRaises(ValueError):
            self.validate(12)
        self.http.assert_called_once()
        row, = self.ledger()
        self.assertEqual(row["reserved_usd"], row["charged_usd"])
        self.assertTrue(row["conservative_estimate"])

    def test_corrupt_receipt_is_not_reused_or_replaced(self):
        self.validate(1)
        path, = self.cache.glob("*.json")
        obj = json.loads(path.read_bytes())
        obj["prediction"]["value"] = "1"
        path.write_text(json.dumps(obj), encoding="utf8")
        with self.assertRaises(ValueError):
            self.validate(2)
        self.http.assert_called_once()

    def test_controls_require_a_fresh_button_click(self):
        from streamlit.testing.v1 import AppTest
        script = ("import streamlit as st\nfrom pathlib import Path\n"
                  "from winter_agents.evidence_compare import controls\n"
                  f"st.session_state['ai_api_key'] = {self.key!r}\n"
                  f"controls(st, Path({str(self.root)!r}))")
        with patch("early_winter.workbench.settings.connection_values",
                   return_value=("openai", compare.cloud.MODEL, "", True, "")):
            app = AppTest.from_string(script, default_timeout=20).run()
            app.number_input(key="ev-validation-count").set_value(2).run()
            self.assertFalse(app.exception)
            self.http.assert_not_called()
            app.button[-1].click().run()
            self.assertFalse(app.exception)
            self.assertEqual(self.http.call_count, 2)
            self.assertTrue(app.success)
            app.number_input(key="ev-validation-count").set_value(4).run()
            self.assertEqual(self.http.call_count, 2)
            app.button[-1].click().run()
            self.assertFalse(app.exception)
            self.assertEqual(self.http.call_count, 4)
