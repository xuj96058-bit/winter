"""End-to-end local research and supplement routing. Temporary roots only."""
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from winter_agents import department_tools
from winter_agents.department_sources import WorkbenchSources
from winter_agents.market_hub import client, finance_tools, local_disclosures, questions, supplement, unified
from tests.test_hub_supplement import BALANCE, FAKE_KEY, response


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(self.root)))
        self.net = self.enterContext(patch.object(supplement, "_request", side_effect=AssertionError("No external calls")))
        self.worker = self.enterContext(patch.object(client, "_call", side_effect=ValueError("Fixture: no core tables")))

    def test_missing_sources_do_not_charge_or_create_any_store(self):
        directory = client.query("source_catalog")
        self.assertEqual({r["key"] for r in directory["rows"]},set(unified.KEYS))
        result = client.query("research_overview",symbol="NVDA")
        self.assertFalse(result["execution_approved"])
        self.assertFalse(result["point_in_time_verified"])
        states = {r["key"]: r["status"] for r in result["rows"]}
        self.assertEqual(states["short_interest"], "可按需補查")
        self.assertEqual(states["price_sources"],"待檢查")
        self.assertEqual(states["off_exchange"],"未見紀錄")
        self.assertNotIn("hk_fulltext",states)
        self.assertFalse(supplement._path(self.root).exists())
        self.net.assert_not_called()

    def test_chinese_routes_and_existing_search(self):
        for q, key in (("未平倉淡倉","short_interest"), ("沽空成交量","off_exchange"),
                       ("QQQ 權重","qqq_holdings"),("借券費率","borrow"),("Yahoo 盈利預期","yahoo_estimates"),
                       ("逐字稿","transcript"),("暗池","ats_weekly"),("基金投資信","fund_letters"),
                       ("指引核對","guidance_review"),("評級共識","ratings_consensus"),("研究總覽","research_overview")):
            with self.subTest(q=q):
                self.assertEqual(questions.parse("數據中心 NVDA "+q),{"table":key,"symbol":"NVDA"})
        self.assertEqual(questions.parse("數據中心 700.HK 公告"),dict(table="hk_announcements",symbol="0700.HK"))
        self.assertEqual(questions.parse("數據中心 HK.00700 公告全文"),dict(table="hk_fulltext",symbol="0700.HK"))
        self.assertEqual(questions.parse("數據中心 BATS 最新報價")["table"], "price_sources")
        self.assertEqual(questions.parse("數據中心 QQQ 持倉")["symbol"], "QQQ")
        self.assertEqual(questions.parse("數據中心 13F 1067983 持股變化")["table"],"manager_changes")

    def test_invalid_filters_are_rejected(self):
        for options in ({"symbol":"600519.SH"},{"symbol":"NVDA MSFT"},{"limit":True},{"limit":101},
                        {"symbol":"0700.HK"},{"sql":"select 1"},{"api_key":"dummy"},
                        {"known_at":"2001-01-01"},{"known_at":(datetime.now(UTC)+timedelta(days=1)).isoformat()}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                client.query("short_interest",**options)
        with self.assertRaises(ValueError):
            client.query("source_catalog",cutoff="2018-12-30")
        self.net.assert_not_called()

    def test_chat_returns_receipt_and_no_credit_side_effect_on_miss(self):
        opts = {"autonomous_research": True}
        for topic, expected in [("NVDA 指引核對","incomplete"),("NVDA 逐字稿","incomplete"),
                                ("資料目錄","completed"),("2252.HK 研究總覽","completed")]:
            q = "數據中心 "+topic
            route = department_tools.dispatch(q,options=opts)
            result = department_tools.run(route,dict(question=q,as_of=datetime.now(UTC).isoformat(),options=opts),
                                          lambda *_: None)
            self.assertEqual(result["status"],expected)
            if expected=="completed":
                self.assertEqual(result["evidence"][0]["id"],result["detail"]["id"])
        self.net.assert_not_called()

    def test_quote_match_or_recent_rating_prevents_even_the_preflight(self):
        for k,symbol,fields in (("hk_fulltext","700.HK",{"keyword":"回購"}),
                                ("ratings_consensus","AAPL",{})):
            hit = dict(excerpt="回購股份",basis="目標價快照",mean=67,received_at=datetime.now(UTC).isoformat())
            with patch.object(local_disclosures,"fetch",return_value=[hit]):
                self.assertEqual(supplement.plan(self.root,k,symbol,fields)["cost"],0)
                with self.assertRaises(ValueError):
                    supplement.acquire(self.root,k,symbol,fields,secret=FAKE_KEY,confirmed=True,allow_storage=True)
        self.net.assert_not_called()

    def _simulate(self, key, symbol, fields, data):
        tool = finance_tools.TOOLS[key]
        options = finance_tools.make_options(key,symbol,fields)
        item = dict(provider=tool["provider"],capability=tool["capability"],perRecord=False,
                    creditsCost=tool["cost"],options=[dict(name=name,type="string") for name in options])
        self.net.side_effect = [BALANCE,response("firecrawl","find-tools",0,{"items":[item]}),
                                BALANCE,response(tool["provider"],tool["capability"],tool["cost"],data)]
        obj = supplement.acquire(self.root,key,symbol,fields,secret=FAKE_KEY,confirmed=True,allow_storage=True)
        self.assertEqual(obj["options"],options)
        self.assertNotIn(FAKE_KEY,json.dumps(obj))
        self.net.side_effect = AssertionError("Only a cached read is allowed")
        return obj

    def test_six_contracts_to_department_snapshots_with_timestamp_boundary(self):
        tools = [("transcript","NVDA",{"quarter":"q3-2026","exchange":"NASDAQ"}),
                 ("fund_letters","NVDA",{"exchange":"NASDAQ"}),("ats_weekly","NVDA",{}),
                 ("short_interest","NVDA",{}),("hk_fulltext","2252.HK",{"keyword":"回購"}),
                 ("ratings_consensus","NVDA",{})]
        sources = WorkbenchSources(self.root/"articles",self.root/"research")
        for key,symbol,fields in tools:
            with self.subTest(key=key):
                obj = self._simulate(key,symbol,fields,{"symbol":symbol,"summary":"public example"})
                before = datetime.fromisoformat(obj["received_at"])-timedelta(microseconds=1)
                self.assertEqual(sources.market_data(key,before,symbol=symbol,historical=True)["rows"],[])
                row = sources.market_data(key,obj["received_at"],symbol=symbol)["rows"][0]
                self.assertEqual(row["evidence_id"],obj["id"])
                self.assertEqual(supplement.plan(self.root,key,symbol,fields)["cost"],0)
        self.assertEqual(supplement.budget(self.root)["reserved"],90)
        self.assertEqual(supplement.budget(self.root)["unresolved"],0)

    def test_mismatch_is_quarantined_and_not_retried(self):
        with self.assertRaises(ValueError):
            self._simulate("short_interest","NVDA",{},{"records":[{"symbol":"MSFT"}]})
        self.assertEqual(supplement.budget(self.root)["unresolved"],1)
        self.assertEqual(client.query("short_interest",symbol="NVDA")["rows"],[])

    def test_body_search_respects_cutoff_does_not_refetch(self):
        before = datetime.now(UTC).isoformat()
        fields = {"quarter":"q2-2026","exchange":"NASDAQ"}
        self._simulate("transcript","NVDA",fields,{"transcript":[{"text":"First remarks."},
                       {"text":"The revenue outlook is $42 million."}]})
        p = questions.parse("數據中心 NVDA 逐字稿「outlook」")
        self.assertEqual(client.query(**p,known_at=before)["rows"],[])
        self.assertIn("42 million",client.query(**p)["rows"][0]["excerpt"])
        self.assertEqual(client.query(**dict(p,keyword="different"))["rows"],[])
        self.assertEqual(supplement.budget(self.root)["reserved"],30)
        self.assertEqual(self.net.call_count,4)

    def test_budget_uncertainty_and_missing_total(self):
        with self.assertRaises(ValueError):
            supplement._single({"alexandria":[{"provider":"finra-org","capability":"test",
                                "data":{},"creditsCost":5}]},"finra-org","test",5)
        self.assertEqual(supplement.budget(self.root)["reserved"],0)

    def test_manager_requires_unique_mapping_and_explicit_manager(self):
        with patch.object(client,"query",return_value={"truncated":False,"rows":[{"alternatives":2}]}):
            with self.assertRaises(ValueError):
                unified.institution("AAPL","1067983","2026-12-17")
        self.net.assert_not_called()

    def test_browser_works_offline(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string("from winter_agents.market_hub.ui import render\nrender(lambda a,b:a)",
                                  default_timeout=25).run()
        for page in ("directory","research","guidance","gaps"):
            app.segmented_control[0].set_value(page).run()
            self.assertFalse(app.exception)
            if page=="research":
                app.button(key="mh_unified_read").click().run()
                self.assertTrue(app.dataframe)
            if page=="gaps":
                app.selectbox(key="mh_fc_tool").set_value("short_interest").run()
                self.assertEqual(len(app.button),2)
                app.button[0].click().run()
                self.assertTrue(app.warning)
                self.assertFalse(app.exception)
        self.net.assert_not_called()

    def test_browser_reuses_mocked_result_without_resubmission(self):
        from streamlit.testing.v1 import AppTest
        self._simulate("short_interest","NVDA",{},[{"symbol":"NVDA","shares":400}])
        app = AppTest.from_string("from winter_agents.market_hub.ui import render\nrender(lambda a,b:a)",
                                  default_timeout=25).run()
        app.segmented_control[0].set_value("gaps").run()
        app.selectbox(key="mh_fc_tool").set_value("short_interest").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("0 點" in x.value for x in app.success))
        self.assertFalse(app.button)
        app.segmented_control[0].set_value("research").run()
        app.selectbox(key="mh_unified_key").set_value("short_interest").run()
        app.button(key="mh_unified_read").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertTrue(app.dataframe)
        self.assertEqual(self.net.call_count,4)
