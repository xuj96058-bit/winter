import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from early_winter_news.journal import Journal
from winter_agents.coordinator import Coordinator
from winter_agents.department_sources import WorkbenchSources


class DepartmentRoutingTests(unittest.TestCase):
    def test_news_lookup_uses_only_published_verified_pdf_pages_available_to_the_archive(self):
        from datetime import datetime, timedelta, timezone
        from io import BytesIO
        import sys
        from unittest.mock import patch
        from pypdf import PdfWriter
        engine = Path(__file__).resolve().parents[1] / "engine"
        self.enterContext(patch.object(sys, "path", [str(engine / "src"), str(engine), *sys.path]))
        from early_winter.document_library import index_pdf
        from winter_agents.department_queries import news_sources

        folder = self.c.data_root
        db = folder / "knowledge.sqlite"
        published = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        before_index = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        for index, (name, url, stamp) in enumerate((("Issuer.pdf", "https://example.org/current.pdf", published),
                ("Future.pdf", "https://example.org/future.pdf", future), ("Private.pdf", "", ""))):
            writer = PdfWriter()
            writer.add_blank_page(width=200 + index, height=200)
            writer.add_blank_page(width=200 + index, height=200)
            data = BytesIO()
            writer.write(data)
            pages = [{"page": 1, "kind": "text", "text": "Corporate directory", "parser": "fixture"},
                     {"page": 2, "kind": "table", "text": "Repurchases totaled USD 41 million.", "parser": "fixture"}]
            index_pdf(data.getvalue(), name, source_url=url, published_at=stamp, store_path=db, pages=pages)
        self.c.workbench_sources = WorkbenchSources(folder / "absent-news", folder / "absent-research", db)
        now = datetime.now(timezone.utc).isoformat()
        opts = {"news_query": "repurchases", "research_mode": "archive"}
        def lookup(stamp, options):
            return news_sources(self.journal, "", options, stamp, workbench_sources=self.c.workbench_sources)["evidence"]
        self.assertEqual(lookup(before_index, opts), [])
        hit, = lookup(now, opts)
        self.assertEqual((hit["url"], hit["page"], hit["kind"], hit["date"]),
                         ("https://example.org/current.pdf#page=2", 2, "primary", published))
        self.assertEqual(lookup(now, {"news_query": ""}), [])
        self.assertEqual(lookup(before_index, {"news_query": "repurchases"})[0]["id"], hit["id"])
        news = self.send("搜尋「repurchases」新聞的原始來源", as_of=now)["result"]["news"]
        self.assertEqual(news["evidence_ids"], [hit["id"]])
        self.assertIn("#page=2", news["markdown"])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.close)
        self.router = Mock(side_effect=AssertionError("unexpected classifier"))
        self.research = Mock(return_value={"title": "Research", "summary": "Findings"})
        self.backtest = Mock(return_value={"title": "Local test", "symbol": "XLE",
                              "metrics": {"max_drawdown_pct": 7.125, "return_pct": 12.4}})
        self.workflow = Mock()
        self.workflow.snapshot.return_value = {"versions": [], "executors": []}
        self.c = Coordinator(folder.name, news_journal=self.journal, workflow=self.workflow,
                             a1_runner=self.research, a3_runner=self.backtest, intent_classifier=self.router,
                             start_worker=False)
        self.addCleanup(self.c.close)
        self.cid = self.c.create_conversation()["id"]

    def send(self, question, **kwargs):
        job = self.c.submit(self.cid, question, **kwargs)
        self.assertTrue(self.c.run_once())
        job = self.c.get_job(job["id"])
        self.assertEqual(job["status"], "completed", job["error"])
        return job

    def test_news_dispatch_original_sources_and_research_handoff(self):
        article = {"title": "ABC releases annual results", "summary": "Annual results", "publisher": "ABC",
                   "body": "Reported figures.", "kind": "primary", "url": "https://abc.example/results",
                   "published_at": "2026-03-01T09:00:00Z", "event_key": "abc-results", "ticker": "ABC"}
        event_id = self.journal.publish(article)["id"]
        self.journal.publish(dict(article, publisher="Daily", kind="report", url="https://daily.example/abc",
                                  published_at="2026-03-02T09:00:00Z"))
        self.journal.publish(dict(article, publisher="Future", kind="report", url="https://future.example/abc",
                                  published_at="2029-03-02T09:00:00Z"))
        job = self.send("找 ABC 的新聞原文", as_of="2026-10-27", research_api_key="unit-test-only")
        self.assertEqual(job["departments"], ["news"])
        artifact = job["result"]["news"]
        self.assertEqual([s["publisher"] for s in artifact["evidence"]], ["ABC", "Daily"])
        self.assertEqual({s["event_id"] for s in artifact["evidence"]}, {event_id})
        dispatch = next(e for e in self.c.list_events(job["id"]) if e["stage"] == "dispatched")
        self.assertEqual(dispatch["message"], "助手 → 新聞收集部 → 新聞收集經理")
        self.assertEqual(dispatch["agent_label"], "新聞收集經理")
        envelope = self.c.get_trace(job["trace_id"])["messages"][0]
        self.assertEqual((envelope["sender_label"], envelope["recipient_label"]), ("助手", "新聞收集經理"))
        self.router.assert_not_called()
        self.research.assert_not_called()
        follow = self.send("分析這則新聞的投資影響", route="a1")
        self.assertEqual(follow["departments"], ["research"])
        task = self.research.call_args.args[0]
        self.assertEqual(task["news_job_id"], job["id"])
        self.assertIn("https://abc.example/results", task["prior_research_question"])
        self.assertNotIn("future.example", task["prior_research_question"])

    def test_read_saved_metrics_without_dispatching_department_or_model(self):
        self.send("Backtest XLE's relative strength", route="a3", options={"output_language": "en"})
        job = self.send("What was the maximum drawdown in my last XLE backtest?", research_api_key="unit-test-only",
                        options={"output_language": "en"})
        self.assertEqual(job["departments"], [])
        self.assertEqual(job["routing"]["intent"], "backtest_metrics")
        self.assertIn("maximum drawdown 7.125%", job["result"]["chat"])
        self.assertEqual(self.backtest.call_count, 1)
        self.router.assert_not_called()
        self.cid = self.c.create_conversation()["id"]
        result = self.send("請問上次 XLE 回測的最大回撤是多少？")
        self.assertNotIn("7.125", result["result"]["chat"])

    def test_intraday_request_does_not_reuse_news_from_later_the_same_day(self):
        self.journal.publish({"title": "COST results", "summary": "Quarterly sales", "publisher": "Issuer",
                              "ticker": "COST", "kind": "primary", "body": "Results",
                              "url": "https://example.org/sales", "published_at": "2026-03-01T14:00:00+08:00"})
        first = self.send("找 COST 的公告原文", as_of="2026-03-01")
        self.assertEqual(len(first["result"]["news"]["evidence"]), 1)
        prior_morning = self.send("分析這則 COST 公告的影響", as_of="2026-03-01T09:00:00+08:00")
        self.assertEqual(prior_morning["departments"], ["news", "research"])
        self.assertEqual(prior_morning["result"]["news"]["evidence_ids"], [])
        self.assertEqual(self.research.call_args.args[0]["news_job_id"], prior_morning["id"])

    def test_chinese_status_queries_read_workflow_without_mutation(self):
        self.workflow.snapshot.return_value = {
            "versions": [{"id": "XLE-sector_relative_strength_v1-v1", "strategy_id": "XLE-sector_relative_strength_v1",
                          "review": {"decision": "rejected", "reasons": [{"code": "position", "actual_pct": 25, "limit_pct": 20}]}}],
            "executors": []}
        j = self.send("為甚麼上次 XLE 的風控拒絕了？", research_api_key="unit-test-only")
        self.assertEqual(j["departments"], [])
        self.assertIn("倉位 25% 超過上限 20%", j["result"]["chat"])
        self.assertEqual(j["routing"]["intent"], "risk_status")
        j = self.send("查 Futu 模擬交易狀態", research_api_key="unit-test-only")
        self.assertIn("沒有符合", j["result"]["chat"])
        self.assertEqual(j["routing"]["intent"], "execution_status")
        self.router.assert_not_called()
        self.workflow.authorize.assert_not_called()
        self.backtest.assert_not_called()

    def test_explicit_role_is_shown_only_when_dispatched(self):
        job = self.send("Analyze ABC", route="a1", options={"output_language": "en", "allow_paid": True})
        events = [e for e in self.c.list_events(job["id"]) if e["stage"] == "dispatched"]
        self.assertEqual([e["agent"] for e in events], ["News", "A1"])
        self.assertEqual(events[1]["message"], "Assistant → Investment Analysis → Investment Analysis Manager")
        self.assertEqual(self.research.call_args.args[0]["news_handoff"]["sources"], [])
        self.assertEqual(self.c.list_messages(self.cid)[-1]["agent_label"], "Investment Analysis Manager")
        trace = self.c.get_trace(job["trace_id"])["messages"]
        self.assertEqual(trace[-1]["recipient_label"], "Assistant")
        self.assertNotIn("Futu", events[1]["message"])

    def test_first_investment_question_hands_dated_news_to_analysis_and_then_strategy(self):
        for symbol, date in (("NVDA", "2026-01-01"), ("AMD", "2026-01-02"), ("NVDA", "2099-01-01")):
            self.journal.publish({"title": f"{symbol} earnings {date}", "summary": "Company results",
                                  "publisher": symbol, "ticker": symbol, "body": "Quarterly data", "kind": "primary",
                                  "url": f"https://issuer.example/{symbol}/{date}", "published_at": date + "T09:00:00Z"})
        job = self.send("分析 NVDA 與 AMD 的公告對投資的影響，然後回測其假設", options={"allow_paid": True})
        self.assertEqual(job["departments"], ["news", "research", "strategy"])
        self.assertEqual(job["route"], "a1_a3")
        self.assertEqual([m["recipient"] for m in self.c.get_trace(job["trace_id"])["messages"]
                          if m["type"] == "request"], ["News", "A1", "A3"])
        self.assertEqual(job["result"]["news"]["evidence_ids"], self.research.call_args.args[0]["news_evidence_ids"])
        handoff = self.research.call_args.args[0]["news_handoff"]
        self.assertEqual(handoff["job_id"], job["id"])
        dispatch = next(e for e in self.c.list_events(job["id"]) if e["stage"] == "dispatched" and e["agent"] == "A1")
        self.assertEqual(dispatch["details"]["news_source_count"], 2)
        self.assertEqual({a["publisher"] for a in handoff["sources"]}, {"NVDA", "AMD"})
        self.assertNotIn("2099-01-01", str(handoff))
        self.assertEqual(self.backtest.call_args.args[0]["report"], job["result"]["a1"])
        archive = self.send("讀取指定週報", route="a1", options={"report_id": "older"})
        self.assertEqual(archive["departments"], ["research"])
        self.assertNotIn("news_handoff", self.research.call_args.args[0])

    def test_pending_strategy_remains_pending_when_manager_receives_chat_handoff(self):
        version = {"id": "XLE-sector_relative_strength_v1-v1", "symbol": "XLE",
                   "state": "selected", "target_pct": 20, "review": None}
        self.workflow.snapshot.return_value = {"versions": [version], "executors": []}
        result = self.send("請風控部審查這個策略版本", research_api_key="unit-test-only")
        self.assertEqual(result["departments"], ["risk"])
        item = result["result"]["risk"]
        self.assertEqual(item["workspace"], "策略審批")
        self.assertEqual(item["versions"][0]["state"], "selected")
        self.assertIn("這次查詢不會批准策略", item["summary"])
        j = self.send("把獲批版本交給模擬交易執行部", research_api_key="unit-test-only")
        self.assertEqual(j["departments"], ["execution"])
        self.assertEqual(j["result"]["execution"]["versions"], [])
        self.workflow.review.assert_not_called()
        self.workflow.authorize.assert_not_called()
        self.router.assert_not_called()

    def test_saved_execution_cycle_uses_signal_date_status_and_actual_fills(self):
        self.workflow.snapshot.return_value = {"versions": [], "executors": [{
            "strategy_id": "XLE-sector_relative_strength_v1", "version_id": "XLE-sector_relative_strength_v1-v2",
            "state": "paper_cycle_recorded", "last_cycle_status": "FILLED_PART",
            "last_signal_date": "2026-11-20", "filled_qty": 3}]}
        j = self.send("查 Futu 模擬交易狀態")
        for value in ("2026-11-20", "FILLED_PART", "3 股"):
            self.assertIn(value, j["result"]["chat"])

    def test_permanent_news_store_search_is_read_only_and_deduplicates_journal(self):
        from engine.modules.news.early_winter_news.news_store import NewsStore
        path = Path(self.c.data_root) / "public.sqlite3"
        with NewsStore(path) as store:
            articles = [{"source_id": "publisher", "source_name": "Example Issuer", "source_kind": "official",
                         "title": f"ABC financial results {name}", "url": f"https://abc.example/{name}?utm_source=feed",
                         "published_at": stamp, "summary": "Original announcement.", "content": "", "content_scope": "summary"}
                        for name, stamp in (("earnings", "2026-01-20T18:00:00Z"), ("supplement", "2026-01-21T12:00:00Z"),
                                            ("later", "2027-01-21T12:00:00Z"))]
            store.ingest(articles)
        self.journal.publish({"title": "ABC earnings", "summary": "Earnings", "body": "Complete announcement",
                              "publisher": "ABC", "kind": "primary", "ticker": "ABC",
                              "url": "https://abc.example/earnings", "published_at": "2026-01-20T18:00:00Z"})
        self.c.workbench_sources = WorkbenchSources(path, path.parent / "unused.sqlite3")
        evidence = self.send("找 ABC 的公告原文", as_of="2026-10-01")["result"]["news"]["evidence"]
        self.assertEqual({v["url"] for v in evidence}, {"https://abc.example/earnings", "https://abc.example/supplement"})
        self.assertEqual(len(evidence), 2)
        self.assertFalse((path.parent / "unused.sqlite3").exists())
