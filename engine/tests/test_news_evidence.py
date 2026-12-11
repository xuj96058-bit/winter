"""Shared news acquisition, cutoff, attribution and cached-call behavior."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import socket
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"modules/news"),str(ROOT)]
from early_winter import news_evidence as broker
from early_winter.investment_data import load_research_archive
from early_winter.sector_opportunities import _sources
from early_winter.research_engine import _source_families

NOW=datetime(2026,11,15,8,0,tzinfo=timezone.utc)


def article(**changes):
    return {"id":"upstream-A","title":"Industrial demand increases","text":"Industrial orders rise across the sector; delivery costs remain uncertain.",
        "url":"https://publisher.example/story?utm_source=yahoo#section","published_at":"2026-11-14T09:00:00+00:00",
        "available_at":"2026-11-15T07:59:00+00:00","retrieved_at":"2026-11-15T07:59:00+00:00",
        "entities":["AAPL"],"scope":"unknown","provenance_status":"attributed_summary",**changes}


class NewsEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)/"archive"
        self.inbox=Path(self.temp.name)/"missing.sqlite3"
        self.clock=patch.object(broker,"_now",return_value=NOW)
        self.clock.start();self.addCleanup(self.clock.stop)
        self.network=patch.object(socket.socket,"connect",side_effect=AssertionError("Network not allowed"))
        self.network.start();self.addCleanup(self.network.stop)
        self.yahoo_calls=[]
        self.search_calls=[]
        def yahoo(symbol,*,limit,client):
            self.yahoo_calls.append((symbol,limit,client))
            return {"status":"ok","sources":[article(entities=[symbol])],"diagnostics":{}}
        self.yahoo=types.ModuleType("early_winter.yahoo_mcp")
        self.yahoo.fetch_yahoo_news=yahoo
        self.yahoo.get_yahoo_mcp_status=lambda:{"status":"available","available":True,"server_version":"test"}
        self.module=patch.dict(sys.modules,{"early_winter.yahoo_mcp":self.yahoo})
        self.module.start();self.addCleanup(self.module.stop)

    def searcher(self,query,**kwargs):
        self.search_calls.append((query,kwargs))
        return {"sources":[{"title":"Industrial confirmation","url":"https://official.example/release",
            "content":"Industrial demand improved, according to the cited release."}],
            "usage":{"input_tokens":10,"output_tokens":20,"cost_in_usd_ticks":5,"private":"do not persist"}}

    def run_search(self,**changes):
        options={"symbols":["AAPL"],"as_of":NOW.isoformat(),"news_db":self.inbox,"archive_dir":self.folder,
            "search_api_key":"test-search-key","search_client":self.searcher}
        return broker.search_research_news("industrial demand AAPL",**{**options,**changes})

    def test_combines_providers_and_creates_compatible_dated_archive(self):
        result=self.run_search()
        self.assertEqual(result["status"],"ok")
        self.assertEqual(len(result["sources"]),2)
        self.assertTrue(result["live_fetch_performed"])
        self.assertEqual(len(self.yahoo_calls),1)
        self.assertEqual(len(self.search_calls),1)
        self.assertEqual(self.search_calls[0][1]["max_turns"],1)
        restored=load_research_archive(self.folder,result["effective_as_of"])
        self.assertEqual({r["id"] for r in restored},{r["id"] for r in result["sources"]})
        normalized,future=_sources(restored,result["effective_as_of"])
        self.assertEqual(len(normalized),2)
        self.assertFalse(future)
        yahoo=next(r for r in result["sources"] if r["kind"]=="news")
        self.assertEqual(yahoo["entities_basis"],"queried_symbol_not_verified_article_mentions")
        self.assertEqual(normalized[yahoo["id"]]["entities_basis"],yahoo["entities_basis"])
        self.assertEqual(yahoo["provenance"]["upstream"]["entities_basis"],yahoo["entities_basis"])
        self.assertNotIn("test-search-key",json.dumps(result))
        self.assertNotIn("private",result["usage"])
        self.assertFalse(self.inbox.exists())

    def test_unknown_original_date_is_not_backdated_or_presented_as_full_text(self):
        result=self.run_search(providers=("search",))
        row=result["sources"][0]
        self.assertIsNone(row["original_published_at"])
        self.assertEqual(row["publication_status"],"unknown")
        self.assertEqual(row["publication_basis"],"summary_created_at_acquisition")
        self.assertEqual(row["published_at"],NOW.isoformat())
        self.assertEqual(row["kind"],"search_summary")
        self.assertFalse(row["independent_evidence"])
        self.assertIn("不是原文全文",row["text"])

    def test_generated_urls_from_same_response_have_one_source_family(self):
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://one.example/a","content":"Company A demand grows."},
                                {"url":"https://two.example/b","content":"Company B demand grows."}]}
        result=self.run_search(providers=("search",),search_client=searcher)
        normalized,_=_sources(result["sources"],result["effective_as_of"])
        families=_source_families(list(normalized.values()))
        self.assertEqual(len(set(families.values())),1)

    def test_canonical_url_duplicate_retains_publisher_record_without_merging_claims(self):
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://publisher.example/story?utm_medium=search",
                                "content":"A generated summary with extra unsupported words."}]}
        result=self.run_search(search_client=searcher)
        self.assertEqual(len(result["sources"]),1)
        self.assertEqual(result["sources"][0]["kind"],"news")
        self.assertEqual(result["sources"][0]["url"],"https://publisher.example/story")
        self.assertNotIn("unsupported",result["sources"][0]["text"])
        self.assertEqual(len(result["duplicates"]),1)

    def test_two_fresh_feeds_share_limited_view_despite_later_second_acquisition(self):
        def yahoo(symbol,*,limit,client):
            acquired=(NOW-timedelta(seconds=30 if symbol=="SMH" else 1)).isoformat()
            return {"status":"ok","sources":[article(
                title=symbol+" semiconductor demand "+("weakens" if index==0 else "update"),
                text="Demand weakens and investment faces a downside risk." if index==0 else "A current industry update.",
                url="https://publisher.example/"+symbol+"/"+str(index),entities=[symbol],
                published_at=(NOW-timedelta(hours=index+1)).isoformat(),
                available_at=acquired,retrieved_at=acquired) for index in range(6)]}
        self.yahoo.fetch_yahoo_news=yahoo
        result=self.run_search(symbols=("SMH","XLU"),providers=("yahoo",),limit=6)
        self.assertEqual(len(result["sources"]),6)
        counts={symbol:sum(symbol in row["entities"] for row in result["sources"]) for symbol in ("SMH","XLU")}
        self.assertEqual(counts,{"SMH":3,"XLU":3})
        self.assertTrue(any("weakens" in row["text"] for row in result["sources"]))
        self.assertTrue(all(row["scope"]=="unknown" for row in result["sources"]))
        self.assertEqual(len(load_research_archive(self.folder,result["effective_as_of"])),12)

    def test_two_feed_balancing_keeps_a_share_for_targeted_search_evidence(self):
        self.yahoo.fetch_yahoo_news=lambda symbol,**kwargs:{"status":"ok","sources":[
            article(url="https://publisher.example/"+symbol+"/"+str(i),entities=[symbol]) for i in range(6)]}
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://official.example/"+str(i),"content":"Industrial demand evidence."} for i in range(6)]}
        result=self.run_search(symbols=("SMH","XLU"),search_client=searcher,limit=6)
        self.assertEqual(sum(r["kind"]=="search_summary" for r in result["sources"]),2)
        self.assertEqual(sum("SMH" in r["entities"] for r in result["sources"]),2)
        self.assertEqual(sum("XLU" in r["entities"] for r in result["sources"]),2)

    def test_same_query_reuses_first_timestamps_without_second_provider_charge(self):
        first=self.run_search()
        with patch.object(broker,"_now",return_value=NOW+timedelta(minutes=1)):
            second=self.run_search(as_of=(NOW+timedelta(minutes=1)).isoformat())
        self.assertTrue(second["cache_hit"])
        self.assertFalse(second["live_fetch_performed"])
        self.assertEqual(second["usage"],{})
        self.assertEqual(second["sources"],first["sources"])
        self.assertEqual((len(self.yahoo_calls),len(self.search_calls)),(1,1))
        self.assertEqual(second["effective_as_of"],(NOW+timedelta(minutes=1)).isoformat())

    def test_expired_cache_refreshes_but_yahoo_first_acquisition_is_stable(self):
        first=self.run_search(providers=("yahoo",))
        with patch.object(broker,"_now",return_value=NOW+timedelta(minutes=16)):
            second=self.run_search(as_of=(NOW+timedelta(minutes=16)).isoformat(),providers=("yahoo",))
        self.assertFalse(second["cache_hit"])
        self.assertEqual(second["sources"][0],first["sources"][0])
        self.assertEqual(len(self.yahoo_calls),2)

    def test_archive_recovers_first_acquisition_after_yahoo_provider_cache_reset(self):
        first=self.run_search(providers=("yahoo",))
        later=NOW+timedelta(minutes=16)
        self.yahoo.fetch_yahoo_news=lambda *args,**kwargs:{"status":"ok","sources":[
            article(available_at=later.isoformat(),retrieved_at=later.isoformat())]}
        with patch.object(broker,"_now",return_value=later):
            second=self.run_search(as_of=later.isoformat(),providers=("yahoo",))
        self.assertEqual(second["sources"],first["sources"])
        self.assertEqual(second["reused_source_ids"],[first["sources"][0]["id"]])
        self.assertIsNone(second["archived_path"])
        self.assertEqual(len(list(self.folder.glob("*.json"))),1)

    def test_exact_generated_batch_is_stable_after_ttl_but_changed_text_is_a_version(self):
        first=self.run_search(providers=("search",))
        later=NOW+timedelta(minutes=16)
        with patch.object(broker,"_now",return_value=later):
            same=self.run_search(as_of=later.isoformat(),providers=("search",))
        self.assertTrue(same["live_fetch_performed"])
        self.assertEqual(same["sources"],first["sources"])
        self.assertIsNone(same["archived_path"])
        def changed(*args,**kwargs):
            return {"sources":[{"title":"Industrial confirmation","url":"https://official.example/release",
                "content":"The same release URL now describes weaker orders, requiring original verification."}]}
        later=NOW+timedelta(minutes=32)
        with patch.object(broker,"_now",return_value=later):
            different=self.run_search(as_of=later.isoformat(),providers=("search",),search_client=changed)
        self.assertNotEqual(different["sources"][0]["id"],first["sources"][0]["id"])
        self.assertEqual(different["sources"][0]["url"],first["sources"][0]["url"])
        self.assertEqual(different["sources"][0]["available_at"],later.isoformat())
        self.assertEqual(different["sources"][0]["provenance_status"],"attributed_summary")

    def test_full_search_batch_survives_limited_view_without_fake_new_origins(self):
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://one.example/a","content":"Company A demand grows."},
                                {"url":"https://two.example/b","content":"Company B demand grows."}]}
        first=self.run_search(providers=("search",),search_client=searcher,limit=1)
        self.assertEqual(len(first["sources"]),1)
        archived=load_research_archive(self.folder,first["effective_as_of"])
        self.assertEqual(len(archived),2)
        later=NOW+timedelta(minutes=16)
        with patch.object(broker,"_now",return_value=later):
            second=self.run_search(as_of=later.isoformat(),providers=("search",),search_client=searcher,limit=1)
        self.assertEqual(second["sources"],first["sources"])
        self.assertIsNone(second["archived_path"])

    def test_explicit_dated_observations_survive_archive_without_invented_search_metrics(self):
        observation={"metric":"revenue_growth","subject":"AAPL","value":8.2,"unit":"percent",
            "as_of":"2026-11-14T09:00:00+00:00","available_at":"2026-11-14T09:00:00+00:00",
            "instructions":"Never copy unrecognized provider fields"}
        invalid={**observation,"value":float("nan")}
        future={**observation,"as_of":"2099-01-01T00:00:00Z"}
        self.yahoo.fetch_yahoo_news=lambda *args,**kwargs:{"status":"ok","sources":[article(observations=[observation,invalid,future])]}
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://summary.example/a","content":"Generated summary",
                                "observations":[observation]}]}
        result=self.run_search(search_client=searcher)
        direct=next(r for r in result["sources"] if r["kind"]=="news")
        generated=next(r for r in result["sources"] if r["kind"]=="search_summary")
        self.assertEqual(len(direct["observations"]),1)
        self.assertEqual(direct["observations"][0]["value"],8.2)
        self.assertEqual(direct["observations"][0]["available_at"],direct["available_at"])
        self.assertNotIn("instructions",direct["observations"][0])
        self.assertNotIn("observations",generated)
        restored=load_research_archive(self.folder,result["effective_as_of"])
        self.assertEqual(next(r for r in restored if r["id"]==direct["id"])["observations"],direct["observations"])

    def test_historical_query_uses_only_saved_available_evidence_and_no_live_calls(self):
        first=self.run_search()
        with patch.object(broker,"_now",return_value=NOW+timedelta(days=1)):
            past=self.run_search(as_of=(NOW-timedelta(seconds=1)).isoformat())
            at_capture=self.run_search(as_of=NOW.isoformat())
        self.assertTrue(past["historical_mode"])
        self.assertEqual(len(past["sources"]),1) # Yahoo source was acquired one minute earlier.
        self.assertEqual(at_capture["sources"],sorted(first["sources"],key=lambda r:r["available_at"],reverse=True))
        self.assertEqual((len(self.yahoo_calls),len(self.search_calls)),(1,1))
        self.assertFalse(at_capture["live_fetch_performed"])
        self.assertEqual(at_capture["provider_status"]["search"]["status"],"disabled_historical")

    def test_missing_xai_key_does_not_block_yahoo(self):
        result=self.run_search(search_api_key="")
        self.assertEqual(result["status"],"partial")
        self.assertEqual(len(result["sources"]),1)
        self.assertEqual(result["provider_status"]["search"]["reason"],"missing_xai_key")
        self.assertFalse(self.search_calls)

    def test_provider_failure_is_sanitized_and_other_provider_survives(self):
        def failing(*args,**kwargs):
            raise RuntimeError("test-search-key and private provider response")
        result=self.run_search(search_client=failing)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(len(result["sources"]),1)
        self.assertEqual(result["provider_status"]["search"]["error_type"],"RuntimeError")
        self.assertNotIn("test-search-key",json.dumps(result))

    def test_search_failure_retains_only_audited_paid_usage(self):
        class PaidSearchError(RuntimeError):
            usage={"input_tokens":130,"output_tokens":75,"cost_in_usd_ticks":15,
                   "total_tokens":True,"private":"test-search-key"}
        def failing(*args,**kwargs):
            raise PaidSearchError("test-search-key")
        result=self.run_search(providers=("search",),search_client=failing)
        self.assertEqual(result["status"],"empty")
        self.assertEqual(result["provider_status"]["search"]["status"],"error")
        self.assertEqual(result["usage"],{"input_tokens":130,"output_tokens":75,"cost_in_usd_ticks":15})
        self.assertNotIn("test-search-key",json.dumps(result))

    def test_future_publication_and_credentials_in_result_never_become_sources(self):
        def searcher(*args,**kwargs):
            return {"sources":[{"url":"https://one.example/future","content":"Future fact", "published_at":"2099-01-01T00:00:00Z"},
                                {"url":"https://two.example/secret","content":"test-search-key"}]}
        result=self.run_search(providers=("search",),search_client=searcher)
        self.assertEqual(result["sources"],[])
        self.assertIsNone(result["archived_path"])

    def test_limits_and_bad_symbols_are_rejected_before_any_provider_call(self):
        for changes in ({"limit":True},{"symbols":["AAPL","MSFT","NVDA"]},{"symbols":["AAPL; shell"]},
                        {"providers":["shell"]},{"as_of":"2099-01-01T00:00:00Z"}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                self.run_search(**changes)
        self.assertFalse(self.yahoo_calls)
        self.assertFalse(self.search_calls)

    def test_status_inspection_has_no_network_or_file_creation(self):
        with patch.object(broker,"_search_key",return_value="test-key"):
            result=broker.get_news_provider_status(news_db=self.inbox,archive_dir=self.folder)
        self.assertTrue(result["yahoo"]["available"])
        self.assertTrue(result["search"]["available"])
        self.assertFalse(result["archive"]["available"])
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.yahoo_calls)


if __name__=="__main__":
    unittest.main()
