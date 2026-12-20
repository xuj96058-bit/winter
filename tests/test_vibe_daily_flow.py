from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from winter_agents import a1, model_tools, news_model_context, vibe_daily as daily, vibe_daily_store as store, vibe_news_market as market
from winter_agents.coordinator import Coordinator


class DailyFlow(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(a1,"PRIVATE",self.root))
        self.now=datetime(2026,12,2,14,tzinfo=timezone.utc)
        self.clock=self.enterContext(patch.object(daily,"_now",side_effect=lambda:self.now))
        self.rows=[dict(id=f"N-{i}",title=f"public item {i}",publisher="one source",excerpt="public text") for i in range(12)]
        def archive(as_of,days,limit,mode):
            return dict(evidence=self.rows,candidates=[dict(symbol="AAPL",sector_etf="XLK",
                    evidence_ids=[r["id"] for r in self.rows])],coverage={},upstream={})
        self.scan=self.enterContext(patch("winter_agents.vibe_news.scan",side_effect=archive))
        self.label=self.enterContext(patch.object(model_tools, "annotate", wraps=model_tools.annotate))

    def test_daily_classification_never_inherits_paid_research_or_requires_gpu(self):
        paid = Mock()
        paid.complete_fields.side_effect = AssertionError("Zero-budget brief used a paid model")
        self.rows[0]["title"] = "企業公布年度業績"
        self.rows[1]["title"] = "Fed rate cut"
        with news_model_context.using(paid), patch.dict("sys.modules", {"torch":None, "transformers":None}):
            brief = daily.run_now(use_model=True)
            self.assertIs(news_model_context.provider(), paid)
        self.assertEqual([item["topic"] for item in brief["model"]["labels"][:2]], ["earnings", "policy"])
        self.assertEqual(brief["model"]["cloud_usd"], 0)
        self.assertEqual(brief["cloud"]["spent_usd"], 0)
        paid.complete_fields.assert_not_called()

    def test_current_snapshot_precedes_no_inputs_and_links_without_causality(self):
        self.rows[0]["title"] = "Apple launches a new device"
        r=daily.run_now(use_model=True)
        self.assertEqual(r["model"]["classified_count"],12)
        self.assertEqual(self.label.call_count,2)
        self.assertEqual(r["cloud"]["tasks"][0]["state"],"needs_second_source")
        self.assertEqual(r["cloud"]["spent_usd"],0)
        self.assertEqual(r["strategy"][0]["sector_etf"],"XLK")
        with patch("winter_agents.vibe_reports.load",return_value=dict(id="VF-test",factor_id="academic_high52w")):
            daily.bind_comparison(dict(brief_id=r["id"],sector_etf="XLK",factor_id="academic_high52w"),dict(id="VF-test"))
            self.assertEqual(daily.linked(r["id"])[0]["factor_report"],"VF-test")
            with self.assertRaises(ValueError):
                daily.bind_comparison(dict(brief_id=r["id"],sector_etf="XLE",factor_id="academic_high52w"),dict(id="VF-test"))
        self.assertEqual(daily.run_now(use_model=True)["id"],r["id"])
        self.assertEqual(len(daily.history()),1)
        daily.review_topic(r["id"],"N-0","industry")
        self.assertEqual(daily.reviewed(r["id"])["N-0"],"industry")
        self.assertEqual(daily.load(r["id"])["model"]["labels"][0]["topic"],"company")
        with self.assertRaises(ValueError):
            daily.review_topic(r["id"],"N-missing","industry")
        daily.review_topic(r["id"],"N-0",None)
        self.assertIsNone(daily.reviewed(r["id"])["N-0"])
        with store.db(write=True) as c:
            c.execute("UPDATE briefs SET evidence='{}'")
        with self.assertRaises(ValueError):
            daily.load(r["id"])

    def test_disabled_scheduling_bounded_catchup_and_no_duplicate(self):
        self.assertEqual(daily.tick(),[])
        with patch.object(daily,"refresh_feeds",return_value=dict(added=2,sources=[])) as feed:
            daily.set_settings(True,feed_enabled=True)
            first=daily.tick()
            self.assertEqual(len(first),1)
            self.assertEqual(daily.load(first[0])["cutoff_kind"],"daily_0800")
            self.assertEqual(daily.tick(),[])
            self.assertEqual(feed.call_count,1)
            self.now+=timedelta(days=12)
            self.assertEqual(len(daily.tick()),7)
            self.assertEqual(daily.settings()["skipped_days"],5)
            self.assertEqual(feed.call_count,2)
            self.assertEqual(self.label.call_count,0)
            daily.set_settings(False)
            self.now+=timedelta(days=1)
            self.assertEqual(daily.tick(),[])

    def test_future_and_concurrent_lease_block(self):
        with self.assertRaises(ValueError):
            daily.run("2026-12-03")
        self.assertEqual(daily._last_due(datetime(2026,12,2,23,59,tzinfo=daily.HK)).isoformat(),"2026-12-02")
        self.assertEqual(daily._last_due(datetime(2026,12,2,7,59,tzinfo=daily.HK)).isoformat(),"2026-12-01")
        daily.set_settings(True)
        with store.db(write=True) as c:
            store.set_keys(c, lease_until=self.now.timestamp()+180)
        self.assertEqual(daily.tick(),[])
        self.scan.assert_not_called()

    def test_partial_model_failure_keeps_evidence_and_does_not_guess(self):
        calls=[dict(status="completed",model="x",labels=[dict(evidence_id=r["id"],topic="other") for r in self.rows[:8]]),
               dict(status="failed",model="x",labels=[],reason="busy")]
        self.label.side_effect=calls
        r=daily.run_now(use_model=True)
        self.assertEqual((r["model"]["status"],r["model"]["classified_count"],len(r["evidence"])),("failed",8,12))
        self.assertEqual(r["cloud"]["spent_usd"],0)

    def test_assistant_explicit_date_and_read_without_worker_or_cloud(self):
        fault=Mock(side_effect=AssertionError("Unexpected model dispatch or trade"))
        co=Coordinator(self.root,a1_runner=fault,a3_runner=fault,intent_classifier=fault,start_worker=False)
        self.addCleanup(co.close)
        cid=co.create_conversation()["id"]
        job=co.submit(cid,"產生新聞簡報",as_of="2026-11-10",options={"allow_paid":False})
        self.assertTrue(co.run_once())
        brief=co.get_job(job["id"])["result"]["chat"]
        self.assertEqual(daily.load(brief["brief_id"])["day"],"2026-11-10")
        self.label.reset_mock()
        j2=co.submit(cid,"查看最新新聞簡報",options={"allow_paid":False})
        co.run_once()
        self.assertEqual(co.get_job(j2["id"])["result"]["chat"]["brief_id"],brief["brief_id"])
        self.label.assert_not_called()
        fault.assert_not_called()

    def test_stale_archive_and_future_capture(self):
        days=[(self.now.date()-timedelta(days=30-i)).isoformat() for i in range(23)]
        sample={d:dict(close=20+i,volume=100+i) for i,d in enumerate(days)}
        src=dict(captured_at=self.now.isoformat(),url="https://example.org/XLK",sha256="demo")
        with patch("winter_agents.a3._history",return_value=(sample,src)):
            obs=market.snapshot("XLK",self.now)
            self.assertEqual(obs["status"],"stale")
            self.assertAlmostEqual(obs["change_5_sessions_pct"],100*(42/37-1))
            self.assertEqual(market.snapshot("XLK",self.now-timedelta(days=1))["status"],"unavailable")
