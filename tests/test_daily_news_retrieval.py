import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from winter_agents import a1, daily_news_events as events, daily_news_retrieval as retrieval, department_queries
from winter_agents.department_sources import WorkbenchSources


class DailyNewsRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "news.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(events._SCHEMA)
        self.sources = WorkbenchSources(self.path, self.path.with_suffix(".unused"))
        self.number = 0

    def add(self, symbol, category, *, days=1, extra_symbols=(), title="", published_days=None):
        self.number += 1
        vid = str(self.number)
        now = datetime.now(timezone.utc)
        date = (now - timedelta(days=days)).isoformat()
        published = date if published_days is None else (now - timedelta(days=published_days)).isoformat()
        title = title or f"{symbol} {category}"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO daily_news_versions(version_id,raw_row,source_sha256,source_id,url,
                publisher,title,source_kind,content_scope,article_id,published_at,available_at,major_hint,
                processed_at,event_id,event_type,excerpt) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (vid, self.number, "a"*64, "issuer", f"https://issuer.example/{vid}", "Issuer", title, "company",
                 "full_text", vid, published, date, 1, date, "event-"+vid, category, "Operating profit was $20."))
            db.executemany("INSERT INTO daily_news_symbols VALUES(?,?)", [(vid, s) for s in [symbol, *extra_symbols]])
            db.execute("INSERT INTO daily_news_facts VALUES(?,0,?)", (vid, json.dumps([
                dict(label="earnings", quote="Operating profit was $20.", field="body", offset=17)])))
        return "daily:" + vid

    def select(self, question):
        return department_queries.research_news(None, question, {"research_mode": "investment_research"},
            datetime.now(timezone.utc).isoformat(), self.sources)

    def test_scope_priority_discovery_and_dates(self):
        retrieval.save_symbols("NVDA", "COST", db_path=self.path)
        self.add("NVDA", "company")
        self.add("COST", "company")
        self.add("AMD", "profit_warning")
        self.add("INTC", "other")
        self.add("MSFT", "earnings", days=-1)
        self.add("AVGO", "guidance", published_days=70)
        broad = self.select("最近有什麼推薦的股票？")
        self.assertEqual({r["symbol"] for r in broad["evidence"]}, {"NVDA", "COST", "AMD"})
        self.assertEqual({r["symbol"] for r in self.select("我的持倉有甚麼變化？")["evidence"]}, {"NVDA"})
        self.assertEqual({r["symbol"] for r in self.select("我關注的公司有甚麼變化？")["evidence"]}, {"COST", "NVDA"})
        self.assertEqual({r["symbol"] for r in self.select("自選股有甚麼變化？")["evidence"]}, {"COST"})
        self.assertEqual({r["symbol"] for r in self.select("有哪些科技股值得買？")["evidence"]}, {"NVDA", "AMD"})
        self.assertEqual({r["symbol"] for r in self.select("自選股以外的新機會")["evidence"]}, {"AMD"})
        matched = self.select("分析 NVDA 與 AAPL 的變化")
        self.assertIn("AAPL", matched["summary"])
        self.assertEqual({r["symbol"] for r in matched["evidence"]}, {"NVDA"})

    def test_preferences_snapshot_and_conflict(self):
        blank = retrieval.settings_symbols(db_path=self.path)
        saved = retrieval.save_symbols("HKEX:700", "AAPL MSFT", db_path=self.path, expected=blank)
        self.assertEqual(saved["holdings"], {"0700.HK"})
        with self.assertRaises(ValueError):
            retrieval.save_symbols("", "", db_path=self.path, expected=blank)
        with self.assertRaises(ValueError):
            retrieval.save_symbols("hold $13,000", "", db_path=self.path)
        self.assertEqual(retrieval.tracked_symbols(db_path=self.path, as_of="2001-01-01"), blank)
        self.assertEqual(retrieval.save_symbols("", "", db_path=self.path, expected=saved), blank)

    def test_analyst_targets_and_filing_notices_do_not_count_as_issuer_guidance(self):
        retrieval.save_symbols("NVDA", "", db_path=self.path)
        target = self.add("NVDA", "analyst_target", title="Analyst raises price target on earnings guidance")
        filing = self.add("AMD", "filing_notice", title="AMD earnings guidance filing 8-K")
        for question in ("有甚麼推薦的股票？", "請分析 NVDA 的公司指引", "自選股以外有哪些公司上調指引？"):
            self.assertEqual(self.select(question)["evidence"], [])
        self.assertEqual(self.select("查 NVDA 近期的分析師目標價")["evidence_ids"], [target])
        self.assertEqual(self.select("查 AMD 的 SEC 申報通知")["evidence_ids"], [filing])

    def test_guidance_and_margin_quotes_selected_beyond_first_page(self):
        facts = [dict(label="sales", field="content", offset=i*40, quote=f"Sales observation {i}.") for i in range(7)]
        change = {"previous":"10%", "new":"12%", "unit":"%", "period":"FY2027"}
        facts += [dict(label="guidance", field="content", offset=600, quote="FY2027 guidance raised from 10% to 12%.",
                       guidance_change=change),
                  dict(label="margin", field="content", offset=700, quote="Gross margin was 20%.")]
        selected = retrieval._selected_facts({"facts":facts}, "比較最新公司指引及毛利率")
        self.assertEqual(len(selected), 4)
        self.assertEqual(selected[0], facts[-2])
        self.assertEqual(selected[1], facts[-1])

    def test_raw_paging_is_limited_to_authorized_hashed_sources(self):
        from early_winter.investment_agent import InvestmentResearchTools
        runtime = InvestmentResearchTools(yahoo=None, knowledge_db=None, records_dir=Path(self.temp.name)/"receipts")
        runtime.daily_source_reader = Mock(return_value={"version_id":"v1","source_sha256":"changed","text":"stale"})
        runtime.daily_source_versions["E1"] = ("v1", "original", "2026-01-01T00:00:00Z")
        args = dict(evidence_id="E1", field="content", offset=0, length=200)
        for invalid in (dict(args,evidence_id="E2"), dict(args, length=2401), dict(args,field="filename"),
                        dict(args,url="https://example.org/unselected")):
            with self.assertRaises(ValueError):
                runtime.execute("read_daily_source", invalid)
        runtime.daily_source_reader.assert_not_called()
        self.assertEqual(runtime.execute("read_daily_source", args)["status"], "unavailable")

    def test_explicit_impact_exposes_aggregate_only(self):
        retrieval.save_symbols("NVDA COST SECRET", "", db_path=self.path)
        self.add("NVDA", "merger", extra_symbols=["COST"])
        aggregate = {"status":"available","affected_weight_pct": 19.25,"weights_as_of":"2026-01-01T00:00:00Z"}
        with patch("winter_agents.daily_news_exposure.aggregate_exposure", return_value=aggregate) as calc:
            general = self.select("我的持倉有甚麼變化？")
            calc.assert_not_called()
            personal = self.select("最近的企業消息對我的投資組合影響有多大？")
        self.assertEqual(calc.call_args.args[0], {"NVDA", "COST"})
        ctx = department_queries.research_handoff(personal, "job-test", personal["as_of"])
        self.assertEqual(ctx["portfolio_exposure"], aggregate)
        self.assertNotIn("portfolio_exposure", department_queries.research_handoff(general, "job-test", general["as_of"]))
        self.assertNotIn("SECRET", json.dumps(ctx))
        self.assertIn("Operating profit", ctx["sources"][0]["facts"][0]["quote"])
        report = a1.run_report({"options": {"research_mode":"archive"}, "question": "組合影響", "news_handoff":ctx}, lambda _: None)
        self.assertIn("19.25%", report["markdown"])

    def test_no_list_does_not_return_other_stocks(self):
        self.add("NVDA", "earnings")
        artifact = self.select("自選股和持倉的最新進展")
        ctx = department_queries.research_handoff(artifact, "job-1", artifact["as_of"])
        self.assertTrue(ctx["local_scope_gap"])
        report = a1.run_report({"options":{"research_mode":"investment_research"}, "question":"持倉", "news_handoff":ctx}, lambda _:None)
        self.assertEqual(report["status"], "insufficient_evidence")
        self.assertEqual(report["evidence"], [])

    def test_cloud_transport_receives_citable_selected_facts_and_opt_in_aggregate(self):
        from winter_agents import native_research as native
        from winter_agents.daily_news_exposure import save_weights
        root = Path(self.temp.name)
        knowledge = root / "knowledge.db"
        knowledge.touch()
        retrieval.save_symbols("NVDA LOCALONLYZ", "", db_path=self.path)
        save_weights({"NVDA":20, "LOCALONLYZ":30}, db_path=self.path)
        self.add("NVDA", "earnings")
        question = "最近公告對我的投資組合影響有多大？"
        packet = self.select(question)
        handoff = department_queries.research_handoff(packet, "job-test", packet["as_of"])
        states = []
        def transport(url, payload, headers):
            state = json.loads(next(item["content"] for item in payload["input"] if item["role"] == "user"))
            states.append(state)
            self.assertNotIn("LOCALONLYZ", json.dumps(payload))
            if len(states) == 1:
                self.assertNotIn("additional source sentence", json.dumps(payload))
                definition = next(tool for tool in payload["tools"] if tool["name"] == "read_daily_source")
                self.assertEqual(definition["parameters"]["properties"]["evidence_id"]["enum"], ["E1"])
                name, args = "read_daily_source", dict(evidence_id="E1", field="content", offset=145, length=30)
            else:
                name, args = "finish_incomplete", dict(reason="Additional valuation evidence is required.")
            return {"id":"resp_fixture","status":"completed","output":[{
                "type":"function_call","call_id":f"call_{len(states)}","name":name, "arguments":json.dumps(args)}],
                "usage":{"input_tokens":30,"output_tokens":10}}

        with patch.multiple(native, RUNS=root/"runs", KNOWLEDGE=knowledge), \
             patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available":True}), \
             patch.object(events, "read_source_version", return_value={
                 "version_id":"1","source_sha256":"a"*64,"text":"additional source sentence","total_chars":500}) as reader, \
             patch("early_winter.investment_agent_model.post_responses_stream", side_effect=transport):
            native.run_native_research(dict(job_id="job-test", conversation_id="chat-test", question=question,
                as_of=datetime.now(native._HK).date().isoformat(), options={"research_mode":native.MODE,"allow_paid":True,"max_usd":3.0},
                research_api_key="local-fixture-only", news_handoff=handoff), lambda message:None)
        self.assertTrue(states)
        state = states[0]
        packet = state["news_collection_handoff"]
        self.assertEqual(packet["portfolio_exposure"]["affected_weight_pct"], 20)
        self.assertEqual(packet["sources"][0]["id"], state["evidence_catalog"][0]["id"])
        self.assertIn("Operating profit was $20.", state["evidence_catalog"][0]["content_excerpt"])
        reader.assert_called_once_with("1", handoff["sources"][0]["processed_at"], field="content", offset=145, length=30)
        self.assertIn("additional source sentence", states[1]["evidence_catalog"][1]["content_excerpt"])
