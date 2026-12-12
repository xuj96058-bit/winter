"""Offline checks at the last send boundary for non-Commander paths."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import runtime
runtime.configure(preserve_test_env=True)

from early_winter import sector_transport as stream
from early_winter.workbench import chat
from early_winter_news import llm_transport as news
from winter_agents import paid_calls, research_budget as ledger


class CloudGateTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "budget.sqlite"
        self.enterContext(patch.dict(os.environ, WINTER_BUDGET_DB=str(self.db), WINTER_MODEL_RATES_JSON="{}"))
        self.payload = {"model": "gpt-6.2-sol", "max_output_tokens": 1000, "input": "secret prompt"}

    def test_autonomous_chat_does_not_forward_either_key_without_consent(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import chat_ui
        sent = []

        def local_api(path, payload=None, **kwargs):
            if path.endswith("/conversations") and payload:
                return {"id": "offline"}
            if path.endswith("/jobs") and payload:
                sent.append((payload, kwargs))
                return {"id": "job"}
            return []

        with (patch.object(chat_ui, "_api", side_effect=local_api),
              patch("winter_agents.a1.list_editions", return_value=[])):
            app = AppTest.from_string(
                "from winter_agents.chat_ui import show_commander\n"
                "show_commander(openai_key='test-only', research_model='gpt-6.2-sol', autonomous=True)",
                default_timeout=30)
            app.session_state["ai_provider"] = "openai"
            app.session_state["ai_api_key"] = "test-strategy"
            app.run()
            self.assertFalse(app.exception)
            app.chat_input(key="winter_a5_prompt").set_value("整理這季的企業研報").run()
            self.assertFalse(app.exception)
        self.assertEqual(len(sent), 1)
        draft, headers = sent[0]
        self.assertTrue(draft["options"]["autonomous_research"])
        self.assertIs(draft["options"]["allow_paid"], False)
        self.assertIsNone(headers.get("research_key"))
        self.assertIsNone(headers.get("strategy_key"))

    def test_daily_cap_shared_before_sending_chat_sse_and_news_reports(self):
        ledger.reserve_paid_call(self.db, job_id="earlier", stage="a1", requested_usd=5, job_limit_usd=5)
        opener = Mock()
        with patch.object(chat, "_send_json") as send:
            with self.assertRaises(chat.ChatError) as failure:
                chat._post_json("unused", self.payload, {})
            self.assertTrue(failure.exception.budget_blocked)
            send.assert_not_called()
        with self.assertRaises(stream.TransportError) as failure:
            stream.post_responses_stream(stream.RESPONSES_URL, self.payload, {}, opener=opener)
        self.assertEqual(failure.exception.diagnostic["kind"], "budget_blocked")
        opener.open.assert_not_called()
        client = Mock()
        with self.assertRaises(paid_calls.PaidBudgetError):
            news.report_completion(client, dict(model="offline", messages=[], max_tokens=500))
        client.chat.completions.create.assert_not_called()

    def test_lease_lost_before_send_never_becomes_an_uncertain_charge(self):
        send, finish = Mock(), Mock()
        with self.assertRaises(ValueError):
            news.execute_with_retry(send, policy=news.NEWS_ANALYZE_POLICY,
                                    on_before_attempt=lambda n: "expired",
                                    on_in_flight=Mock(side_effect=ValueError("expired")),
                                    on_attempt_outcome=finish)
        send.assert_not_called()
        finish.assert_not_called()

    def test_charge_usage_and_conserve_uncertain_spend_once(self):
        with patch.object(chat, "_send_json", return_value={"usage": {"input_tokens": 200, "output_tokens": 50}}):
            chat._post_json("unused", self.payload, {"Authorization": "secret key"})
        self.assertAlmostEqual(ledger.daily_budget_summary()["settled_usd"], 0.0015)
        rejected = chat.ChatError("denied")
        rejected.http_status = 401
        with self.assertRaises(chat.ChatError):
            paid_calls.send_once(self.payload, Mock(side_effect=rejected))
        with self.assertRaises(TimeoutError):
            paid_calls.send_once(self.payload, Mock(side_effect=TimeoutError()))
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT state, charged_usd, reserved_usd, conservative_estimate "
                              "FROM daily_budget_ledger ORDER BY rowid").fetchall()
            self.assertEqual([row[0] for row in rows], ["settled", "released", "settled"])
            self.assertEqual(rows[1][1], 0)
            self.assertEqual(rows[2][1], rows[2][2])
            self.assertEqual(rows[2][3], 1)
            self.assertNotIn("secret", "".join(db.iterdump()))

    def test_task_cap_covers_all_sends_in_a_report_and_nested_stages_only_pay_once(self):
        ledger.set_task_limit(0.08)
        send = Mock(return_value={})
        with paid_calls.job_scope("report"):
            paid_calls.send_once(self.payload, send)
            with self.assertRaises(paid_calls.PaidBudgetError):
                paid_calls.send_once(self.payload, send)
        send.assert_called_once()
        before = ledger.daily_budget_summary()
        with paid_calls.covered_stage("coordinator-reservation"):
            paid_calls.send_once(self.payload, send)
        self.assertEqual(before, ledger.daily_budget_summary())
        ledger.set_task_limit(0)
        with self.assertRaises(paid_calls.PaidBudgetError):
            paid_calls.send_once(self.payload, send)
        self.assertEqual(send.call_count, 2)

    def test_expired_consumed_or_yesterday_reservation_cannot_send(self):
        for n, moment in enumerate((datetime(2026, 9, 7, 15, 59, 55, tzinfo=timezone.utc),
                                    datetime(2026, 9, 8, 1, 30, tzinfo=timezone.utc))):
            res = ledger.reserve_paid_call(self.db, job_id=str(n), stage="a1", requested_usd=1,
                                           job_limit_usd=1, now=moment)
            with self.assertRaises(ValueError):
                ledger.mark_call_in_flight(self.db, res["reservation_id"],
                                           now=moment + timedelta(seconds=(10, 301)[n]))
        res = ledger.reserve_paid_call(self.db, job_id="once", stage="a1", requested_usd=1, job_limit_usd=1)
        ledger.mark_call_in_flight(self.db, res["reservation_id"])
        with self.assertRaises(ValueError):
            ledger.mark_call_in_flight(self.db, res["reservation_id"])

    def test_report_output_shrinks_to_fit_remaining_funds(self):
        client = Mock()
        ledger.set_task_limit(0.2)
        payload = dict(model="offline", messages=[], max_tokens=16000)
        news.report_completion(client, payload)
        sent = client.chat.completions.create.call_args.kwargs
        self.assertGreaterEqual(sent["max_tokens"], 1024)
        self.assertLess(sent["max_tokens"], 3000)
        self.assertEqual(payload["max_tokens"], 16000)
        self.assertAlmostEqual(ledger.daily_budget_summary()["settled_usd"], 0.2)

    def test_missing_output_limit_or_invalid_rate_does_not_send(self):
        send = Mock()
        with self.assertRaises(paid_calls.PaidBudgetError):
            paid_calls.send_once({}, send)
        with patch.dict(os.environ, WINTER_MODEL_RATES_JSON='{"gpt-6.2-sol":[-1,5]}'):
            with self.assertRaises(paid_calls.PaidBudgetError):
                paid_calls.send_once(self.payload, send)
        send.assert_not_called()
