from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest

from winter_agents import a1, portfolio_draft
from winter_agents.coordinator import Coordinator
from winter_agents.department_workflow import DepartmentWorkflow


class PortfolioReviewTests(unittest.TestCase):
    def test_only_supported_weekly_instructions_and_options_are_confirmable(self):
        with TemporaryDirectory() as folder:
            app = Coordinator(folder, start_worker=False)
            try:
                for question in [
                    "每週從 11 隻美國板塊 ETF 選最強 3 隻，不要等權",
                    "每週回測 11 隻板塊 ETF 按成本排名選最強 3 隻",
                    "Buy and hold the top 3 sector ETFs",
                    "Weekly buy and hold the top 3 sector ETFs",
                    *portfolio_draft.PRESET,
                ]:
                    cid = app.create_conversation()["id"]
                    job = app.submit(cid, question)
                    self.assertTrue(app.run_once())
                    status = app.get_job(job["id"])["result"]["strategy_draft"]["status"]
                    self.assertEqual(status, "ready" if question in portfolio_draft.PRESET else "clarify")
                for options in ({"report_id": "A1-example"}, {"research_mode": "investment_research"},
                                {"symbol": "NVDA"}, {"commission_bps": 0}):
                    with self.assertRaises(ValueError):
                        app.submit(cid, portfolio_draft.PRESET[0], options=options)
            finally:
                app.close()

    def test_retests_and_revised_data_with_identical_nav(self):
        spec = portfolio_draft.make_spec()
        nav = [{"date": "2026-01-12", "nav": 100000}]
        book = {"nav": nav, "metrics": {"return_pct": 0.0, "max_drawdown_pct": 0.0}}
        artifact = {"type": "backtest", "rule_spec": spec, "rule_source": "confirmed_draft", "draft_job_id": "draft1",
                    "rule_hash": a1._digest(spec), "strategy_version": portfolio_draft.METHOD,
                    "strategies": {key: book for key in portfolio_draft.STRATEGIES}, "rankings": [],
                    "commission_bps": 5, "slippage_bps": 5, "start": "2026-01-12", "end": "2026-01-12",
                    "qlib_version": "test", "protocol": {}, "history_sources": [{"symbol": "XLK", "sha256": "first"}]}
        def save(book, job):
            body = deepcopy(book)
            body["revision_id"] = a1._digest(body)
            body["id"] = "A3-" + body["revision_id"][:20]
            return workflow.record_backtest(job, body)["id"]
        with TemporaryDirectory() as folder:
            workflow = DepartmentWorkflow(folder)
            initial = save(artifact, "1")
            self.assertEqual(initial, save(dict(artifact, draft_job_id="draft2"), "2"))
            revised = deepcopy(artifact)
            revised["history_sources"][0]["sha256"] = "second"
            self.assertNotEqual(initial, save(revised, "3"))
            rankings = dict(artifact, rankings=[{"signal_date": "2026-01-09", "selected": ["XLK", "XLP", "XLU"]}])
            self.assertNotEqual(initial, save(rankings, "4"))
