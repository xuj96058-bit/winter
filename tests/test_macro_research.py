import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter.workbench import chat
from winter_agents import macro_news, macro_paper, macro_research as research


class MacroResearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = datetime(2026,12,7,15,40,tzinfo=timezone.utc)
        self.patch(research.desk,"_db",return_value=self.root/"desk.sqlite3")
        self.patch(research.desk,"_now",side_effect=lambda:self.now)
        self.patch(research.research_budget,"task_limit",return_value=3.)
        self.patch(research,"_connections",new={})
        self.patch(research,"_rejected",new=set())
        self.news = [self.event("source-1")]
        self.read = self.patch(macro_news,"evidence",side_effect=lambda *a,**k:self.news)
        self.quote = dict(symbol="TLT",price=100.,previous_close=99.,atr14=2.,currency="USD",
                          change_5d_pct=1.,price_type="regular_minute_close",as_of=self.now.isoformat())
        self.market = self.patch(macro_paper,"reference",return_value=self.quote)
        self.send = self.patch(chat,"_post_json",side_effect=self.reply)
        self.idea = dict(action="investigate",symbol="TLT",thesis="通脹放緩，研究長債。",invalidation="通脹上修。",
                         evidence_ids=["source-1"])
        self.strategy = dict(action="buy",entry_limit=99.,take_profit=108.,rationale="用限價等待回調。",valid_hours=72)
        self.credential = "synthetic-credential-for-tests"
        record = macro_paper.create()
        self.key = record["id"]
        macro_paper.start(self.key,record["revision"],confirmed=True)

    def event(self, identifier):
        return dict(id=identifier,provider="winter",source_id="bls",title="Inflation release",publisher="BLS",
                    published_at=self.now.isoformat(),available_at=self.now.isoformat(),content_scope="excerpt",
                    quote="The index was unchanged.",symbols=[],url="https://example.test/news")

    def patch(self, obj, name, **kwargs):
        p = patch.object(obj,name,**kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def connect(self):
        research.set_connection("session-1","openai","gpt-6.2-sol",self.credential)

    def reply(self, endpoint, payload, headers):
        self.assertEqual(endpoint,"https://api.openai.com/v1/responses")
        self.assertNotIn(self.credential,json.dumps(payload))
        name = payload["tool_choice"]["name"]
        answer = self.idea if name.endswith("research") else self.strategy
        return dict(status="completed",model=payload["model"],usage={"input_tokens":100,"output_tokens":50},
                    output=[dict(type="function_call",name=name,call_id="call_test",arguments=json.dumps(answer))])

    def tick(self):
        return research.tick(self.key,self.root/"news.sqlite3")

    def test_lease_then_cited_bounded_auto_plan_and_no_repeated_charge(self):
        self.assertEqual(self.tick()["state"],"waiting_cloud")
        self.assertFalse(research.status(self.key)["reports"])
        self.news.append(self.event("source-2"))
        self.connect()
        self.assertEqual(self.tick()["state"],"plan_ready")
        account = research.desk.get(self.key)
        plan, = account["macro_plans"]
        self.assertEqual((plan["symbol"],plan["entry_limit"],plan["stop_loss"],plan["take_profit"]),("TLT",99.,95.,108.))
        self.assertEqual(plan["status"],"pending")
        self.assertEqual(self.send.call_count,2)
        report, = research.status(self.key)["reports"]
        self.assertEqual(len(report["receipts"]),2)
        self.assertEqual({s["id"] for s in report["evidence"]},{"source-1","source-2"})
        self.assertNotIn(self.credential,json.dumps(report))
        self.now += timedelta(hours=2)
        self.assertEqual(self.tick()["state"],"waiting_news")
        self.assertEqual(self.send.call_count,2)

    def test_disjoint_session_leases_and_expiry(self):
        self.connect()
        research.set_connection("unrelated","","","")
        self.assertTrue(research._connection())
        research.set_connection("session-1","another","gpt-6.2-sol","")
        self.assertFalse(research._connection())
        self.connect()
        with patch.object(research,"monotonic",return_value=10**12):
            self.assertFalse(research._connection())

    def test_news_credential_cannot_be_sent_as_model_key(self):
        for news_key in ("ift_demo_for_test", "opaque-news-test-token"):
            news_token = news_key if not news_key.startswith("ift_") else ""
            research.set_connection("test-tab", "openai", "gpt-6.2-sol", news_key, investat_token=news_token)
            self.assertIsNone(research._connection())
            self.tick()
            self.send.assert_not_called()

    def test_replacing_rejected_key_resumes_same_research(self):
        self.connect()
        failure = chat.ChatError("authentication failed")
        failure.http_status = 401
        failure.provider_error_code = "invalid_api_key"
        self.send.side_effect = failure
        self.assertEqual(self.tick()["reason"], "provider_http_401")
        failed, = research.status(self.key)["reports"]
        self.assertEqual(failed["authentication_error"], "invalid_api_key")
        self.assertEqual(failed["charged_upper_usd"], 0)
        self.assertEqual(failed["receipts"], [])
        self.now += timedelta(minutes=6)
        self.connect()
        self.tick()
        self.assertEqual(self.send.call_count, 1)
        self.credential = "replacement-synthetic-key"
        self.connect()
        self.send.side_effect = self.reply
        self.assertEqual(self.tick()["state"], "plan_ready")
        finished, = research.status(self.key)["reports"]
        self.assertEqual(failed["id"], finished["id"])
        self.assertNotIn("authentication_error", finished)

    def test_zero_budget_never_sends_and_unsent_correction_is_not_traded(self):
        self.connect()
        with patch.object(research.research_budget,"task_limit",return_value=0):
            self.assertEqual(self.tick()["state"],"waiting_budget")
        self.send.assert_not_called()
        self.news = [self.event("corrected")]
        self.now += timedelta(minutes=6)
        self.assertEqual(self.tick()["reason"],"evidence_updated_or_expired")
        self.send.assert_not_called()

    def test_hold_or_unrecognized_evidence_delivers_no_plan(self):
        self.connect()
        self.idea["evidence_ids"] = ["fabricated"]
        self.assertEqual(self.tick()["reason"],"invalid_research_receipt")
        self.market.assert_not_called()
        self.assertEqual(research.desk.get(self.key)["macro_plans"],[])

    def test_retry_market_without_repeating_cloud_research_and_drop_superseded_source(self):
        self.connect()
        self.market.side_effect = ValueError("missing")
        self.assertEqual(self.tick()["state"],"waiting_market")
        self.assertEqual(self.send.call_count,1)
        self.now += timedelta(minutes=11)
        self.news = [self.event("replacement")]
        self.assertEqual(self.tick()["reason"],"evidence_updated_or_expired")
        self.assertEqual(self.send.call_count,1)
        self.assertEqual(research.desk.get(self.key)["macro_plans"],[])

    def test_provider_rejection_retries_but_ambiguous_timeout_is_not_reissued(self):
        self.connect()
        failure = chat.ChatError("rejected")
        failure.http_status = 429
        self.send.side_effect = failure
        self.assertEqual(self.tick()["reason"],"provider_http_429")
        self.tick()
        self.assertEqual(self.send.call_count,1)
        self.now += timedelta(minutes=6)
        self.send.side_effect = TimeoutError("unknown")
        self.assertEqual(self.tick()["state"],"review_failed")
        self.now += timedelta(hours=2)
        self.assertEqual(self.tick()["state"],"waiting_news")
        self.assertEqual(self.send.call_count,2)

    def test_pause_and_resume_during_cloud_call_rejects_old_result(self):
        self.connect()
        def responses(endpoint,payload,headers):
            result = self.reply(endpoint,payload,headers)
            if payload["tool_choice"]["name"].endswith("strategy"):
                rec = research.desk.get(self.key)
                paused = macro_paper.pause(self.key,rec["revision"])
                self.now += timedelta(seconds=1)
                macro_paper.resume(self.key,paused["revision"],confirmed=True)
            return result
        self.send.side_effect = responses
        self.assertEqual(self.tick()["reason"],"account_or_plan_constraint")
        self.assertEqual(research.desk.get(self.key)["macro_plans"],[])

    def test_correction_arriving_during_strategy_prevents_delivery(self):
        self.connect()
        def responses(endpoint,payload,headers):
            result = self.reply(endpoint,payload,headers)
            if payload["tool_choice"]["name"].endswith("strategy"):
                self.news = [self.event("corrected")]
            return result
        self.send.side_effect = responses
        self.assertEqual(self.tick()["reason"],"evidence_updated_or_expired")
        self.assertEqual(research.desk.get(self.key)["macro_plans"],[])

    def test_treasury_overlap_scales_size_and_honours_stop_risk(self):
        book = research.desk.get(self.key)
        book["account"].update(positions={"IEF":100},marks={"IEF":100},nav=20000)
        result = research._risk(self.strategy,self.quote,book,"TLT")
        self.assertEqual(result["related_exposure_pct"],50.)
        self.assertEqual(result["weight_pct"],26.25)
        self.assertEqual(result["stop_loss"],95.)
