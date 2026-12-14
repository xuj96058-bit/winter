import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from winter_agents import department_tools as tools, vibe_research_hub


class DepartmentCommandTests(unittest.TestCase):
    def run_question(self, question, day="2026-11-20"):
        options = {"autonomous_research": True, "output_language": "zh-Hant"}
        job = dict(question=question, as_of=day, options=options)
        route = tools.dispatch(question, options=options)
        self.assertIsNotNone(route)
        result = tools.run(route, job, lambda *_: None)
        return result

    def test_bond_conditions_and_original_numeric_receipt(self):
        question = "債券估值，面值100，票息5%，到期收益率4%，5年，半年付息"
        result = self.run_question(question)
        self.assertEqual(result["status"], "completed", result["summary"])
        price = sum(2.5 / 1.02 ** t for t in range(1, 11)) + 100 / 1.02 ** 10
        self.assertAlmostEqual(result["detail"]["price"], price)
        self.assertEqual(result["department"], "risk")
        self.assertEqual(result["department_references"][0]["version"], result["revision_id"])
        self.assertIsNone(tools.dispatch("按這個債券估值下單", options={"autonomous_research": True}))

    def test_supplied_etf_scenario_is_local_and_named_analyst_gets_historical_risk(self):
        q = '試算 ETF {"weights_pct":[35,15],"daily_multiples":[2,-2],"returns_pct":[-10,10]}'
        result = self.run_question(q)
        self.assertEqual(result["status"],"completed",result["summary"])
        self.assertEqual(result["department"],"research")
        self.assertEqual(result["detail"]["funds_pct"],[-4,-4])
        self.assertIn("40.00% / 100.00%",result["markdown"])
        self.assertIn("35% × +2 → -4.00%",result["markdown"])
        self.assertIn("本機試算",result["markdown"])
        self.assertTrue(result["detail"]["hypothetical"])
        self.assertNotEqual(self.run_question(q.replace("35,15","110,15"))["status"],"completed")
        config={"autonomous_research":True,"research_mode":"investment_research"}
        self.assertIsNone(tools.dispatch("請分析師計算 AAPL 的 VaR",options=config))
        self.assertIsNone(tools.dispatch("請 Taleb 計算 AAPL 的 VaR",options=config))
        self.assertIsNone(tools.dispatch("請 Taleb 覆核 "+q,options=config))
        self.assertEqual(tools.dispatch("計算組合 VaR",options=config)["department"],"risk")

    def test_archive_risk_uses_only_price_window_at_cutoff(self):
        result = self.run_question("計算VaR，XLK 60%、XLV 40%，使用60個交易日", "2024-05-05")
        self.assertEqual(result["status"], "completed", result["summary"])
        self.assertEqual(result["inputs"]["observations"], 60)
        self.assertLessEqual(result["inputs"]["last"], "2024-05-05")
        self.assertEqual(result["department_references"][0]["usage"], "cited")

    def test_cashflow_and_options_accept_plain_text(self):
        account = self.run_question("計算出入金績效，USD，2024-01-01估值100，2024-07-01入金50，2024-07-01估值160，2025-01-01估值176")
        self.assertEqual(account["status"], "completed", account["summary"])
        self.assertAlmostEqual(account["detail"]["summary"]["time_weighted_return"], .21)
        options = self.run_question("期權情境，比較單一認購和價差，現價100，60天到期，波動率25%，買入100權利金4，賣出110權利金1")
        self.assertEqual(options["status"], "completed", options["summary"])
        self.assertEqual(options["detail"]["strategies"][1]["summary"]["max_loss"], -300)

    def test_portfolio_lookthrough_reports_only_resolvable_exposure(self):
        with patch("winter_agents.vibe_exposure.history", return_value=[]):
            item = self.run_question("查 ETF 穿透持股，基金 QQQ 80%、股票 AAPL 20%")
        self.assertEqual(item["status"], "completed", item["summary"])
        self.assertEqual(item["detail"]["unclassified_pct"], 80)
        self.assertEqual(item["detail"]["known_equity_pct"], 20)

    def test_read_performance_excludes_proposals_and_preserves_version(self):
        headers = [dict(id="ledger-123", revision="sha"), dict(id="ledger-456", revision="empty")]
        archived = [dict(detail=dict(id="PA-test", revision=7, mode="forward_paper",
                         account=dict(nav=125., capital=100.), journal=[])), dict(detail=dict(account=None))]
        with patch("winter_agents.research_archives.list_archives", return_value=headers), \
                patch("winter_agents.research_archives.read_archive", side_effect=archived):
            item = self.run_question("查看模擬交易表現")
        self.assertEqual(item["status"], "completed", item["summary"])
        self.assertEqual(item["detail"]["accounts"][0]["return_pct"], 25.)
        self.assertEqual(item["department_references"][1]["version"], "sha")

    def test_archived_public_request_never_fetches_newer_vintage(self):
        question = "查FRED序列DGS10在2024-01-01到2024-01-31"
        row = dict(kind_name="fred", query=dict(series="DGS10", start="2024-01-01", end="2024-01-31"),
                   retrieved_at="2024-02-01", source="https://fred.stlouisfed.org", id="snapshot-version",
                   result=dict(data=dict(observations=[dict(date="2024-01-31", value=3.5)])))
        with patch.object(vibe_research_hub, "records", return_value=[row]), patch.object(vibe_research_hub, "capture", side_effect=AssertionError):
            early = self.run_question(question, "2024-01-31")
            available = self.run_question(question, "2024-02-01")
        self.assertEqual(early["status"], "incomplete")
        self.assertEqual(available["status"], "completed", available["summary"])
        self.assertEqual(available["department_references"][0]["version"], row["id"])

    def test_attached_trade_journal_is_matched_locally_in_its_topic(self):
        from io import BytesIO
        from early_winter import task_documents
        from winter_agents.coordinator import Coordinator
        from winter_agents.department_sources import WorkbenchSources
        upload = BytesIO(b"datetime,symbol,side,quantity,price,fee\n2024-01-04 10:00:00,AAPL,buy,2,100,.1\n2024-01-05 14:00:00,AAPL,sell,2,105,.1")
        upload.name = "account.csv"
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            sources = WorkbenchSources(folder/"news",folder/"research",folder/"knowledge.db")
            app = Coordinator(folder/"commander", workbench_sources=sources, start_worker=False)
            try:
                cid = app.create_conversation()["id"]
                documents = task_documents.prepare([upload])
                task_documents.save(sources.knowledge_db, cid, documents)
                job = app.submit(cid, "分析本題交易日誌和影子規則", options=dict(autonomous_research=True,max_usd=0))
                app.run_once()
                item = app.get_job(job["id"])["result"]["execution"]
                self.assertEqual(item["status"], "completed", item.get("summary"))
                self.assertEqual(item["detail"]["fills"], 2)
                self.assertAlmostEqual(item["detail"]["profiles"][0]["total_pnl"], 9.8)
                self.assertIn("account.csv", [r["title"] for r in item["department_references"]])
                self.assertEqual(task_documents.search(sources.knowledge_db, "other", "交易日誌", cutoff=datetime.now(timezone.utc)), [])
                with patch.object(sources, "read_department_reference", return_value=None):
                    self.assertEqual(app.get_job(job["id"])["result"]["execution"]["type"], "source_unavailable")
            finally:
                app.close()
