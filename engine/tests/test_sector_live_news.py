"""Live evidence acquisition joins real sector decisions without backdating it."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"tests"),str(ROOT)]
from test_investment_advice import CATALOG, METHODS, candidate, condition, output, prices
from test_sector_opportunities import source
from early_winter.investment_data import instrument_price_context
from early_winter.sector_opportunities import OpportunityStore, _sources
from early_winter.sector_service import LiveNewsEvidenceSearch, dispatch_investment_inbox
from early_winter.sector_advice import run_investment_cycle


class SectorLiveNewsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.store=OpportunityStore(self.folder/"ledger.db")
        self.addCleanup(self.store.close)
        self.now=datetime.now(timezone.utc)
        self.asof=(self.now-timedelta(seconds=5)).isoformat()
        self.date=(self.now-timedelta(days=2)).date().isoformat()
        self.packet=instrument_price_context(prices(94,self.date),self.asof,CATALOG)
        self.calls=[]

    def item(self, **changes):
        c=candidate(review_at=(self.now+timedelta(days=14)).isoformat(),
            pricing={**candidate()["pricing"],"source_ids":[self.packet["XLI"]["id"]]},**changes)
        return c

    def fresh(self, ident="S1"):
        stamp=datetime.now(timezone.utc).isoformat()
        return source(ident,published_at=stamp,available_at=stamp,retrieved_at=stamp,reconstruction=False)

    def test_live_scan_accepts_fresh_news_at_actual_acquisition_time(self):
        fresh=self.fresh()
        def broker(query, **kwargs):
            self.calls.append((query,kwargs))
            return {"status":"ok","sources":[fresh],"provider_status":{"yahoo":{"status":"ok"}},
                "effective_as_of":datetime.now(timezone.utc).isoformat(),"usage":{}}
        def model(**kwargs):
            self.assertIn("S1",{s["id"] for s in kwargs["payload"]["sources"]})
            self.assertGreaterEqual(kwargs["payload"]["as_of"],fresh["available_at"])
            return output(self.item(),monthly=True)
        with patch("early_winter.news_evidence.search_research_news",side_effect=broker), \
             patch("early_winter.sector_knowledge.build_method_context",return_value=METHODS), \
             patch("early_winter.sector_knowledge.validate_method_context",return_value=True):
            result=dispatch_investment_inbox(news_db=self.folder/"missing.db",knowledge_db="fixture.db",store=self.store,
                model=model,as_of=self.asof,pricing=self.packet,instrument_catalog=CATALOG,
                research_archive=self.folder/"archive",live_news=True,news_query="Industrial orders latest evidence",news_symbols=("XLI",))
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual(result["candidates"][0]["action"],"enter_probe")
        self.assertEqual(self.calls[0][1]["providers"],("archive","yahoo","search"))
        self.assertIsNone(self.calls[0][1]["as_of"])
        self.assertEqual(result["news_retrieval"][0]["source_ids"],["S1"])
        self.assertEqual(self.store.cycles()[-1]["news_retrieval"],result["news_retrieval"])

    def test_live_followup_advances_cutoff_and_reassesses_new_source(self):
        base=self.fresh()
        start=datetime.now(timezone.utc).isoformat()
        stages=[]
        def broker(query,**kwargs):
            row=self.fresh("S2")
            self.calls.append(row)
            return {"status":"ok","sources":[row],"provider_status":{"search":{"status":"ok"}},
                "effective_as_of":datetime.now(timezone.utc).isoformat(),"usage":{}}
        news=LiveNewsEvidenceSearch(self.folder/"missing.db",self.folder/"archive",broker=broker)
        def model(**kwargs):
            stages.append(deepcopy(kwargs))
            if kwargs["stage"]=="discover":
                return output(self.item(evidence_questions=[{"question":"Does independent demand evidence confirm orders?","purpose":"breadth"}]))
            return output(self.item(support=[{"claim":"Fresh independent order evidence.","evidence_ids":["S1","S2"]}]))
        result=run_investment_cycle([base],start,model,METHODS,self.store,pricing=self.packet,instrument_catalog=CATALOG,
            observations=[{"metric":"close","subject":"XLI","unit":"USD","value":94,
                "as_of":self.packet["XLI"]["as_of"],"available_at":self.packet["XLI"]["as_of"],"source_id":self.packet["XLI"]["id"]}],
            evidence_search=news,max_followups=1,live_research=True,method_validator=lambda c:c==METHODS)
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual([s["stage"] for s in stages],["discover","reassess"])
        self.assertGreaterEqual(stages[-1]["payload"]["as_of"],self.calls[0]["available_at"])
        self.assertIn("S2",{s["id"] for s in stages[-1]["payload"]["sources"]})
        self.assertEqual(result["candidates"][0]["as_of"],stages[-1]["payload"]["as_of"])
        self.assertNotEqual(result["started_as_of"],result["as_of"])

    def test_session_limits_external_search_to_one_call(self):
        calls=[]
        def broker(query,**kwargs):
            calls.append(kwargs)
            return {"status":"empty","sources":[]}
        session=LiveNewsEvidenceSearch(None,self.folder,broker=broker)
        session.query("Initial public query",allow_search=False)
        session("First gap",self.asof,"industrials")
        session("Second gap",self.asof,"energy")
        self.assertEqual(sum("search" in c["providers"] for c in calls),1)
        self.assertEqual(session("Third gap",self.asof,"industrials")["status"],"limit_reached")
        self.assertEqual(len(calls),3)

    def test_followup_recovers_known_source_hidden_by_model_context_window(self):
        base=self.fresh()
        old=(self.now-timedelta(days=1)).isoformat()
        hidden=source("S2",published_at=old,available_at=old,retrieved_at=old,reconstruction=False)
        filler_time=(self.now-timedelta(minutes=1)).isoformat()
        fillers=[source("FILLER-"+str(i),published_at=filler_time,available_at=filler_time,
            retrieved_at=filler_time,reconstruction=False) for i in range(38)]
        stages=[]
        def model(**kwargs):
            stages.append(deepcopy(kwargs))
            shown={s["id"] for s in kwargs["payload"]["sources"]}
            if kwargs["stage"]=="discover":
                self.assertIn("S1",shown)
                self.assertNotIn("S2",shown)
                return output(self.item(evidence_questions=[{"question":"Recover the earlier independent order report","purpose":"breadth"}]))
            self.assertIn("S1",shown)
            self.assertIn("S2",shown)
            return output(self.item(support=[{"claim":"Two displayed order reports support reassessment.","evidence_ids":["S1","S2"]}]))
        observations=[{"metric":"close","subject":"XLI","unit":"USD","value":94,
            "as_of":self.packet["XLI"]["as_of"],"available_at":self.packet["XLI"]["as_of"],"source_id":self.packet["XLI"]["id"]}]
        result=run_investment_cycle([base,hidden,*fillers],datetime.now(timezone.utc).isoformat(),model,METHODS,self.store,
            pricing=self.packet,instrument_catalog=CATALOG,observations=observations,
            evidence_search=lambda **kwargs:{"status":"ok","sources":[hidden]},max_followups=1,
            live_research=True,method_validator=lambda c:c==METHODS)
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual([s["stage"] for s in stages],["discover","reassess"])
        self.assertEqual(result["followups"][0]["new_source_ids"],[])
        self.assertEqual(result["followups"][0]["new_visible_source_ids"],["S2"])
        self.assertEqual(result["followups"][0]["shown_in_reassessment_source_ids"],["S2"])
        self.assertNotIn("S2",result["initial_model_visible_source_ids"])
        self.assertIn("S2",result["model_visible_source_ids"])
        self.assertTrue(set(result["model_visible_source_ids"])<set(result["processed_source_ids"]))
        self.assertEqual(set(result["processed_source_ids"]),{r["id"] for r in [base,hidden,*fillers]}|{self.packet["XLI"]["id"]})

    def test_live_followup_measurement_reaches_reassessment_and_invalidates_thesis(self):
        base=self.fresh()
        start=datetime.now(timezone.utc).isoformat()
        stages=[]
        trigger=condition(id="margin-break",role="invalidation",metric="margin",subject="XLI",unit="percent",
            comparator="gte",threshold=15.0,expires_at=(self.now+timedelta(days=20)).isoformat(),on_trigger="exit")
        initial={"source_id":"S1","metric":"margin","subject":"XLI","unit":"percent","value":10,
            "as_of":base["available_at"],"available_at":base["available_at"]}
        def search(**kwargs):
            row=self.fresh("S2")
            row["observations"]=[{**initial,"source_id":"UNTRUSTED_OVERRIDE","value":20,
                "as_of":row["available_at"],"available_at":row["available_at"]}]
            self.calls.append(row)
            return {"status":"ok","sources":[row]}
        def model(**kwargs):
            stages.append(deepcopy(kwargs))
            item=self.item(conditions=[trigger])
            if kwargs["stage"]=="discover":
                item["evidence_questions"]=[{"question":"Find the newer margin observation","purpose":"counter"}]
            return output(item)
        result=run_investment_cycle([base],start,model,METHODS,self.store,pricing=self.packet,instrument_catalog=CATALOG,
            observations=[initial],evidence_search=search,max_followups=1,live_research=True,method_validator=lambda c:c==METHODS)
        self.assertEqual(result["status"],"completed",result)
        measured=[o for o in stages[-1]["payload"]["observations"] if o["source_id"]=="S2"]
        self.assertEqual(len(measured),1)
        self.assertEqual(measured[0]["value"],20)
        self.assertEqual(measured[0]["available_at"],self.calls[0]["available_at"])
        self.assertGreaterEqual(stages[-1]["payload"]["as_of"],measured[0]["available_at"])
        case=result["candidates"][0]
        self.assertEqual(case["condition_results"][0]["status"],"met")
        self.assertEqual(case["condition_results"][0]["source_ids"],["S2"])
        self.assertEqual(case["thesis_status"],"broken")
        self.assertIn("invalidation_triggered",case["actionability_reasons"])
        self.assertEqual(case["as_of"],stages[-1]["payload"]["as_of"])
        self.assertEqual(result["followups"][0]["observation_source_ids"],["S2"])

    def test_followup_future_backdated_and_stale_observations_cannot_trigger(self):
        base=self.fresh()
        start=datetime.now(timezone.utc).isoformat()
        stages=[]
        trigger=condition(id="margin-break",role="invalidation",metric="margin",subject="XLI",unit="percent",
            comparator="gte",threshold=15.0,expires_at=(self.now+timedelta(days=20)).isoformat(),max_age_days=7,on_trigger="exit")
        def search(**kwargs):
            row=self.fresh("S2")
            now=datetime.now(timezone.utc)
            measurement={"metric":"margin","subject":"XLI","unit":"percent","value":20,
                "as_of":row["available_at"],"available_at":row["available_at"]}
            row["observations"]=[
                {**measurement,"as_of":(now+timedelta(days=1)).isoformat(),"available_at":(now+timedelta(days=1)).isoformat()},
                {**measurement,"as_of":(now-timedelta(days=1)).isoformat(),"available_at":(now-timedelta(days=1)).isoformat()},
                {**measurement,"as_of":"not-a-date"},
                {**measurement,"as_of":(now-timedelta(days=10)).isoformat()},
            ]
            return {"status":"ok","sources":[row]}
        def model(**kwargs):
            stages.append(deepcopy(kwargs))
            item=self.item(conditions=[trigger])
            if kwargs["stage"]=="discover":
                item["evidence_questions"]=[{"question":"Find the newer margin observation","purpose":"counter"}]
            return output(item)
        result=run_investment_cycle([base],start,model,METHODS,self.store,pricing=self.packet,instrument_catalog=CATALOG,
            observations=[],evidence_search=search,max_followups=1,live_research=True,method_validator=lambda c:c==METHODS)
        self.assertEqual(result["status"],"completed",result)
        measured=stages[-1]["payload"]["observations"]
        self.assertEqual(len(measured),1)  # Legitimate but old measurement remains visibly dated.
        self.assertLess(datetime.fromisoformat(measured[0]["as_of"]),self.now-timedelta(days=7))
        checked=result["candidates"][0]["condition_results"][0]
        self.assertEqual(checked["status"],"unknown")
        self.assertEqual(checked["reason"],"stale_observation")
        self.assertNotIn("invalidation_triggered",result["candidates"][0]["actionability_reasons"])

    def test_unresolved_cycle_stops_before_any_live_acquisition(self):
        with patch.object(self.store,"cycles",return_value=[{"status":"started_unresolved","receipt":{"profile":"investment_v2"}}]), \
             patch("early_winter.sector_service.LiveNewsEvidenceSearch",side_effect=AssertionError("No provider call before prior cycle is resolved")):
            with self.assertRaisesRegex(RuntimeError,"Unresolved investment cycle"):
                dispatch_investment_inbox(news_db=self.folder/"missing.db",knowledge_db="fixture.db",store=self.store,
                    model=lambda **kwargs: self.fail("No model call"),as_of=self.asof,pricing={},
                    research_archive=self.folder/"archive",live_news=True,news_query="Latest earnings")

    def test_unchanged_focus_with_cached_news_does_not_repeat_model(self):
        fresh=self.fresh()
        model_calls=[]
        def broker(query,**kwargs):
            return {"status":"ok","sources":[fresh],"cache_hit":True,"live_fetch_performed":False,
                "effective_as_of":datetime.now(timezone.utc).isoformat(),"usage":{}}
        def model(**kwargs):
            model_calls.append(kwargs)
            return output(self.item(),monthly=True)
        options=dict(news_db=self.folder/"missing.db",knowledge_db="fixture.db",store=self.store,
            model=model,as_of=self.asof,pricing=self.packet,instrument_catalog=CATALOG,
            research_archive=self.folder/"archive",live_news=True,news_query="Industrial orders",news_symbols=("XLI",))
        with patch("early_winter.news_evidence.search_research_news",side_effect=broker), \
             patch("early_winter.sector_knowledge.build_method_context",return_value=METHODS), \
             patch("early_winter.sector_knowledge.validate_method_context",return_value=True):
            first=dispatch_investment_inbox(**options)
            self.assertEqual(first["status"],"completed",first)
            second=dispatch_investment_inbox(**{**options,"as_of":datetime.now(timezone.utc).isoformat()})
            self.assertEqual(second["status"],"no_new_evidence",second)
            self.assertEqual(len(model_calls),1)
            third=dispatch_investment_inbox(**{**options,"as_of":datetime.now(timezone.utc).isoformat(),"news_query":"Industrial margins"})
            self.assertEqual(third["status"],"completed",third)
            self.assertEqual(len(model_calls),2)
        self.assertTrue(second["news_retrieval"][0]["cache_hit"])
        self.assertFalse(second["news_retrieval"][0]["live_fetch_performed"])

    def test_historical_scan_does_not_initialize_live_provider(self):
        with patch("early_winter.sector_service.LiveNewsEvidenceSearch",side_effect=AssertionError("Historical network forbidden")), \
             patch("early_winter.sector_knowledge.build_method_context",return_value=METHODS), \
             patch("early_winter.sector_knowledge.validate_method_context",return_value=True):
            result=dispatch_investment_inbox(news_db=self.folder/"missing.db",knowledge_db="fixture.db",store=self.store,
                model=lambda **kwargs:{"opportunities":[],"summary":"No available historic evidence.","no_opportunity_reason":"No inputs.",
                    "postmortems":[],"sector_reviews":output(monthly=True)["sector_reviews"]},
                as_of="2022-03-01T00:00:00Z",pricing={},research_archive=self.folder/"archive",live_news=True,instrument_catalog=CATALOG)
        self.assertEqual(result["status"],"completed",result)
        self.assertFalse(result["live_research"])

    def test_unknown_original_publication_survives_source_normalisation(self):
        raw=self.fresh()
        raw.update(publication_status="unknown",publication_basis="search_summary_creation",original_published_at=None,
            content_scope="attributed_search_summary",kind="search_summary")
        records,_=_sources([raw],datetime.now(timezone.utc).isoformat())
        self.assertEqual(records["S1"]["publication_status"],"unknown")
        self.assertIsNone(records["S1"]["original_published_at"])
        self.assertEqual(records["S1"]["content_scope"],"attributed_search_summary")


if __name__=="__main__":
    unittest.main()
