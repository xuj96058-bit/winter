from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import macro_history_jobs as jobs


class HistoricalQueueTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(jobs, "PATH", root / "history.sqlite3"))
        self.connect = self.enterContext(patch.object(jobs.macro_research, "_connection",
                                                      return_value=(jobs.MODEL, "test-fixture-no-network")))
        self.cap = self.enterContext(patch.object(jobs.research_budget, "task_limit", return_value=3))
        self.send = self.enterContext(patch.object(jobs.model_api, "send"))
        self.time = "2025-01-10T16:00:00-05:00"
        row = dict(id="n-1", quote="Original text", available_at=self.time, published_at=self.time, symbols=[])
        self.account = dict(positions={}, pending=[], open_theses=[])
        self.context = dict(as_of=self.time, evidence=[row], universe=jobs.model_api.universe([row], {}),
                            paper_positions=self.account)
        self.idea = dict(action="investigate", symbol="IEF", thesis="Rates", invalidation="Reversal",
                         evidence_ids=["n-1"])
        self.receipt = dict(model=jobs.MODEL, input_tokens=100, output_tokens=50, upper_usd=0.001)

    def put(self):
        jobs.enqueue("history", self.time, "research", self.context)

    def state(self, stage="research"):
        return jobs.result("history", self.time, stage)["state"]

    def test_matching_stages_and_idempotency(self):
        jobs.approve("history", "a"*64, None, "daily")
        self.put()
        self.put()
        self.send.return_value = self.idea, self.receipt
        self.assertTrue(jobs._process())
        self.assertEqual(self.state(), "done")
        self.put()
        self.assertFalse(jobs._process())
        market = dict(symbol="IEF", price=100, as_of=self.time)
        strategy = dict(as_of=self.time, idea=self.idea, market_reference=market,
                        evidence=self.context["evidence"], subsequent_events=[], paper_account=self.account)
        jobs.enqueue("history", self.time, "strategy", strategy)
        decision = dict(action="buy", entry_limit=99, take_profit=104, valid_hours=24, rationale="Pullback")
        self.send.return_value = decision, self.receipt
        self.assertTrue(jobs._process())
        self.assertEqual(jobs.result("history", self.time, "strategy")["answer"], decision)
        self.assertEqual(jobs.summary("history")["charged_or_reserved_usd"], .002)
        self.assertEqual(self.send.call_count, 2)

    def test_same_period_cannot_start_again_or_observe_future(self):
        jobs.approve("history", "a"*64, 3, "weekly")
        self.put()
        for date in ["2025-01-10T17:00:00-05:00", "2025-01-10T15:00:00-05:00"]:
            with self.assertRaises(ValueError):
                jobs.enqueue("history", date, "research", dict(self.context, as_of=date))
        with self.assertRaises(ValueError):
            jobs.approve("history", "a"*64, None, "weekly")
        self.send.assert_not_called()

    def test_locally_enforced_annual_and_per_round_budget(self):
        for name, annual, cap in [("annual", .001, 3), ("round", None, .001)]:
            self.cap.return_value = cap
            jobs.approve(name, "a"*64, annual, "daily")
            jobs.enqueue(name, self.time, "research", self.context)
            self.assertTrue(jobs._process())
            self.assertEqual(jobs.result(name, self.time, "research")["reason"], "replay_budget")
        self.send.assert_not_called()

    def test_failed_auth_then_ambiguous_result_never_auto_replayed(self):
        jobs.approve("history", "a"*64, None, "daily")
        self.put()
        self.connect.return_value = None
        self.assertFalse(jobs._process())
        self.connect.return_value = (jobs.MODEL, "test-fixture-no-network")
        exc = RuntimeError()
        exc.http_status = 401
        self.send.side_effect = exc
        jobs._process()
        self.assertEqual(self.state(), "failed")
        self.assertEqual(jobs.summary("history")["charged_or_reserved_usd"], 0)
        self.assertTrue(jobs.retry_rejection("history", self.time, "research"))
        self.send.side_effect = TimeoutError()
        jobs._process()
        self.assertEqual(self.state(), "uncertain")
        self.assertFalse(jobs.retry_rejection("history", self.time, "research"))
        self.assertFalse(jobs._process())
        self.assertGreater(jobs.summary("history")["charged_or_reserved_usd"], 0)

    def test_interrupted_send_is_marked_uncertain(self):
        jobs.approve("history", "a"*64, 1, "daily")
        self.put()
        with jobs._db(write=True) as db:
            db.execute("UPDATE requests SET state='sending',cost=50000")
        self.assertFalse(jobs._process())
        self.assertEqual(self.state(), "uncertain")
        self.assertEqual(jobs.summary("history")["charged_or_reserved_usd"], .05)
        self.send.assert_not_called()

    def test_invalid_decision_consumes_fee_and_next_period_can_continue(self):
        jobs.approve("history", "a"*64, 3, "daily")
        self.put()
        self.send.return_value = {}, self.receipt
        jobs._process()
        failed = jobs.result("history", self.time, "research")
        self.assertEqual((failed["state"], failed["reason"], failed["receipt"]),
                         ("invalid", "invalid_response", self.receipt))
        self.put()
        self.assertFalse(jobs._process())
        later = "2025-01-13T16:00:00-05:00"
        jobs.enqueue("history", later, "research", dict(self.context, as_of=later))
        self.send.return_value = self.idea, self.receipt
        self.assertTrue(jobs._process())
        self.assertEqual(jobs.result("history", later, "research")["state"], "done")
        self.assertEqual(jobs.summary("history")["charged_or_reserved_usd"], .002)

    def test_overrun_blocks_future_requests(self):
        jobs.approve("history", "a"*64, None, "daily")
        self.put()
        self.send.return_value = self.idea, dict(self.receipt, upper_usd=4.)
        jobs._process()
        self.assertEqual(self.state(), "blocked")
        self.assertEqual(jobs.summary("history")["charged_or_reserved_usd"], 4.)
        later = "2025-01-13T16:00:00-05:00"
        jobs.enqueue("history", later, "research", dict(self.context, as_of=later))
        self.assertFalse(jobs._process())
