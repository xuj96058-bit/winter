from datetime import date, timedelta
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import portfolio_draft, qlib_portfolio_data
from winter_agents.coordinator import Coordinator


class PortfolioIntegrationTests(unittest.TestCase):
    def test_confirmed_chat_persists_three_books_and_one_version(self):
        try:
            qlib_portfolio_data.worker_python()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(51)]
        dates = [day.isoformat() for day in dates if day.weekday() < 5]
        bars = {ticker: [{"date": day, "open": 100 + i, "close": 100.5 + i, "dividend": 0}
                         for i, day in enumerate(dates)] for ticker in portfolio_draft.make_spec()["universe"]}
        with TemporaryDirectory() as directory, patch.object(qlib_portfolio_data, "load_portfolio_data",
                                                            return_value=(bars, [])):
            app = Coordinator(directory, start_worker=False)
            self.addCleanup(app.close)
            cid = app.create_conversation()["id"]
            draft = app.submit(cid, portfolio_draft.PRESET[0], as_of=dates[-1])
            self.assertTrue(app.run_once())
            saved = app.get_job(draft["id"])["result"]["strategy_draft"]
            self.assertEqual(saved["spec"], portfolio_draft.make_spec())
            self.assertFalse(app.workflow.snapshot()["versions"])
            job = app.submit(cid, "確認並回測", options={"confirm_draft_id": draft["id"]})
            self.assertTrue(app.run_once())
            job = app.get_job(job["id"])
            self.assertEqual(job["status"], "completed", job.get("error"))
            result = job["result"]["a3"]
            self.assertEqual(result["draft_job_id"], draft["id"])
            self.assertEqual(set(result["strategies"]), set(portfolio_draft.STRATEGIES))
            self.assertEqual(result["strategies"]["equal_hold"]["metrics"]["trade_count"], 11)
            version, = app.workflow.snapshot()["versions"]
            self.assertEqual(version["artifact_id"], result["id"])
            self.assertEqual(version["full_return_pct"], result["metrics"]["return_pct"])
            self.assertEqual(app.submit(cid, "確認並回測")["id"], job["id"])
