import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.journal import Journal
from early_winter_news.news_store import NewsStore
from winter_agents import announcement_comparison as news
from winter_agents import department_queries as dq
from winter_agents.department_sources import WorkbenchSources


class AnnouncementComparisonTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("offline fixture")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline fixture")))
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.close)
        self.cutoff = "2026-10-30T18:00:00Z"
        self.pair = ["NVDA", "AMD"]
        self.question = "比較 NVDA 與 AMD 的最新季度業績公告"

    def publish(self, symbol, **extra):
        host = {"NVDA": "investor.nvidia.com", "AMD": "ir.amd.com"}[symbol]
        article = dict(ticker=symbol, title=f"{symbol} third quarter results", publisher=symbol,
                       summary="Quarterly results", kind="primary", published_at="2026-10-12T08:00:00Z",
                       url=f"https://{host}/2026/q3-results", body=f"{symbol} expects quarterly revenue growth of 14%.")
        article.update(extra)
        self.journal.publish(article)
        return article["url"]

    def compare(self, **kwargs):
        return dq.announcement_comparison(self.journal, self.pair, self.cutoff, question=self.question, **kwargs)

    def test_short_compound_and_negative_intents(self):
        for s in (self.question, "Compare nvda and amd's latest filings.",
                  "比較輝達和超微的公告。若有可測假設，寫成策略草稿。",
                  "比较英伟达与超微的财报，如果有假设就写成策略草稿"):
            self.assertEqual(dq.announcement_draft_intent(s), {"symbols": self.pair, "draft_requested": True}, s)
        for s in ("比較 NVDA 與 AMD 的估值", "查 NVDA 與 AMD 的公告",
                  "比較 NVDA 與 AMD 的公告，然後直接回測", "Compare quarterly and annual announcements for Apple",
                  "比較蘋果及微軟估值，然後列出公告", "比較蘋果的兩季公告"):
            self.assertIsNone(dq.announcement_draft_intent(s), s)
        for s in ("比較兩家公司的公告", "Compare the latest filings from two companies."):
            self.assertEqual(dq.announcement_draft_intent(s)["symbols"], [])
        for s in ("比較輝達和超微公告，不用寫草稿", "Just compare Nvidia and AMD's announcements"):
            self.assertFalse(dq.announcement_draft_intent(s)["draft_requested"])

    def test_two_issuers_substantive_sources_and_cutoff(self):
        nvidia, amd = self.publish("NVDA"), self.publish("AMD")
        self.publish("NVDA", url="https://ir.amd.com/news/mistag", published_at="2026-10-24T00:00:00Z")
        self.publish("AMD", url="https://ir.amd.com/news/proxy", title="Annual meeting of shareholders",
                     published_at="2026-10-26T00:00:00Z")
        self.publish("AMD", url="https://ir.amd.com/news/processor", title="AMD introduces a graphics processor",
                     published_at="2026-10-27T00:00:00Z")
        self.publish("AMD", url="https://community.amd.com/discussions/results", published_at="2026-10-27T00:00:00Z")
        self.publish("AMD", url="https://ir.amd.com/news/future", published_at="2026-10-30T18:00:01Z")
        self.publish("AMD", url="https://ir.amd.com/news/repost", kind="report", published_at="2026-10-28T00:00:00Z")
        result = self.compare(allow_live=False)
        self.assertTrue(result["ready"])
        self.assertEqual([(r["symbol"], r["url"]) for r in result["evidence"]], list(zip(self.pair, [nvidia, amd])))
        self.assertTrue(all("14%" in r["excerpt"] and r["date"] for r in result["evidence"]))
        self.assertEqual(len(set(result["evidence_ids"])), 2)

    def test_missing_company_and_missing_source_clarifications(self):
        for pairs in ([], ["NVDA"], ["NVDA", "AMD", "AAPL"], ["GOOG", "GOOGL"]):
            result = dq.announcement_comparison(self.journal, pairs, self.cutoff, allow_live=False)
            self.assertTrue(result["needs_companies"])
            self.assertFalse(result["ready"])
        self.publish("NVDA")
        self.publish("AMD", body="AMD third quarter results")
        self.publish("AMD", url="https://ir.amd.com.invalid.example/2026/results")
        self.publish("AMD", url="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000111/release.htm")
        result = self.compare(allow_live=False)
        self.assertEqual(result["missing_symbols"], ["AMD"])
        self.assertIn("AMD", result["clarification"])

    def test_strict_date_window_and_fiscal_quarter(self):
        self.publish("NVDA")
        self.publish("AMD")
        for query in ("比較兩家最近 5 天的公告", "比較兩家 2025 Q4 的公告"):
            result = dq.announcement_comparison(self.journal, self.pair, self.cutoff, question=query, allow_live=False)
            self.assertFalse(result["ready"])
            self.assertEqual(result["missing_symbols"], self.pair)

    def test_exact_link_is_used_or_requests_correction(self):
        self.publish("NVDA")
        amd = self.publish("AMD")
        missing_url = amd + "-revision"
        self.assertEqual(dq.announcement_urls(f"改用 {missing_url}。"), [missing_url])
        self.assertEqual(dq.announcement_symbols(missing_url), [])
        with patch.object(news, "_read_link", return_value=None) as fetch, patch.object(news, "_discover", return_value=[]):
            result = self.compare(source_urls=[missing_url], allow_live=True)
            self.assertEqual(result["missing_symbols"], ["AMD"])
            self.assertTrue(any(args[1] == missing_url for args, _ in fetch.call_args_list))
        self.assertTrue(self.compare(source_urls=[amd], allow_live=False)["ready"])
        self.assertFalse(self.compare(source_urls=["https://example.org/article"], allow_live=False)["ready"])
        result = dq.announcement_comparison(self.journal, self.pair, self.cutoff, question=self.question + " https://example.org/old",
                                            source_urls=[amd], allow_live=False)
        self.assertTrue(result["ready"])

    def test_latest_looks_up_both_including_stale_local_and_reports_failed_refresh(self):
        self.publish("NVDA")
        self.publish("AMD")
        fetched = dict(id="new", event_id="new", title="NVIDIA Q3 earnings release", publisher="NVIDIA", symbol="NVDA",
                       date="2026-10-23T18:00:00Z", kind="primary", url="https://investor.nvidia.com/news/q3-revised",
                       excerpt="NVIDIA expects quarterly revenue growth of 19%.")
        with patch.object(news, "_discover", side_effect=[[fetched], []]) as discovery:
            result = self.compare(allow_live=True)
        self.assertEqual([args[0] for args, _ in discovery.call_args_list], self.pair)
        self.assertEqual(result["public_search_matched"], ["NVDA"])
        self.assertIn("AMD 的公開查詢未取得", result["summary"])
        self.assertEqual(result["evidence"][0]["id"], "new")
        with patch.object(news, "_discover", side_effect=AssertionError("archive must stay offline")):
            result = self.compare(historical=True, allow_live=True)
        self.assertFalse(result["ready"])  # these fixtures were added after the October cutoff
        self.assertEqual(result["public_search_attempted"], [])

    def test_direct_user_url_reads_dated_original_via_bounded_reader(self):
        self.publish("NVDA")
        url = "https://ir.amd.com/news/2026/q3-earnings"
        doc = b'''<html><head><title>AMD Q3 financial results</title>
            <meta property="article:published_time" content="2026-10-20T12:00:00Z"></head><body><article>
            <p>AMD expects quarterly revenue of $12 billion and gross margin of 55 percent.</p>
            </article></body></html>'''
        with patch("early_winter.investment_primary_sources._Reader.get", return_value=(doc, "text/html", url)) as io, \
                patch.object(news, "_discover", return_value=[]):
            result = self.compare(source_urls=[url], allow_live=True)
        io.assert_called_once()
        self.assertTrue(result["ready"])
        self.assertEqual(result["evidence"][1]["url"], url)
        self.assertIn("$12 billion", result["evidence"][1]["excerpt"])
        for doc2 in (doc.replace(b"article:published_time", b"unrelated"), doc.replace(b"2026-10-20", b"2029-10-20")):
            with patch("early_winter.investment_primary_sources._Reader.get", return_value=(doc2, "text/html", url)), \
                    patch.object(news, "_discover", return_value=[]):
                result = self.compare(source_urls=[url], allow_live=True)
                self.assertFalse(result["ready"])

    def test_workbench_article_summary_and_metadata_only(self):
        folder = self.enterContext(TemporaryDirectory())
        path = Path(folder) / "public.sqlite3"
        self.publish("NVDA")
        with NewsStore(path) as store:
            for kind, day in (("summary", "12"), ("filing_notice", "13")):
                store.ingest([dict(source_id="amd", source_name="AMD", source_kind="official",
                                   title="AMD third quarter financial results", url="https://ir.amd.com/news/" + kind,
                                   published_at=f"2026-10-{day}T18:00:00Z", content_scope=kind, content="",
                                   summary="AMD expects quarterly revenue to increase by 9 percent.")])
        sources = WorkbenchSources(path, Path(folder) / "absent")
        result = self.compare(workbench_sources=sources, allow_live=False)
        self.assertTrue(result["ready"])
        self.assertTrue(result["evidence"][1]["url"].endswith("/summary"))
        self.assertIn("9 percent", result["evidence"][1]["excerpt"])
        self.assertEqual(result["evidence"][1]["excerpt_kind"], "source_summary")
        self.assertIn("來源摘要", result["markdown"])

    def test_sec_direct_link_binds_ticker_and_specific_filing_acceptance_date(self):
        self.publish("NVDA")
        url = "https://www.sec.gov/Archives/edgar/data/2488/000000248826000045/amd-report.htm"
        index = b'<div class="infoHead">Accepted</div><div class="info">2026-10-22 16:31:00</div>'
        doc = b"<html><head><title>AMD quarterly financial results</title></head><body><article><p>Third quarter revenue increased by 14 percent.</p></article></body></html>"
        self.assertFalse(news._identity(url, "NVDA"))
        with patch("early_winter.investment_primary_sources.sec_user_agent", return_value="fixture"), \
                patch("early_winter.investment_primary_sources._Reader.get",
                      side_effect=[(index, "text/html", "index"), (doc, "text/html", url)]) as reader, \
                patch.object(news, "_discover", return_value=[]):
            result = self.compare(source_urls=[url], allow_live=True)
        self.assertTrue(result["ready"])
        self.assertEqual(result["evidence"][1]["date"], "2026-10-22T16:31:00-04:00")
        self.assertIn("/0000002488-26-000045-index.htm", reader.call_args_list[0].args[0])

    def test_public_adapter_preserves_issuer_and_rejects_wrong_symbol_or_label_only(self):
        nvidia_doc = {"data": {"symbol": "NVDA", "issuer": "NVIDIA", "form": "10-Q",
                              "excerpts": ["NVIDIA expects quarterly revenue of $48 billion."]},
                     "provider": "NVIDIA", "content_scope": "official_document_excerpt",
                     "title": "NVIDIA 10-Q", "available_at": "2026-10-29T16:00:00Z",
                     "url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000099/report.htm"}
        amd_doc = dict(nvidia_doc, data={"symbol": "AMD"}, content_scope="filing_notice")
        with patch("early_winter.investment_primary_sources.fetch_company_disclosures",
                   side_effect=[{"documents": [nvidia_doc]}, {"documents": [nvidia_doc, amd_doc]}]) as fetch:
            result = self.compare(allow_live=True)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], self.pair)
        self.assertEqual(result["missing_symbols"], ["AMD"])
        self.assertEqual(result["evidence"][0]["symbol"], "NVDA")
        self.assertTrue(all(call.kwargs["index_public_pdfs"] is False for call in fetch.call_args_list))

    def test_uploaded_pdf_bytes_remain_outside_comparison_and_public_pdf_bypasses_index(self):
        from datetime import datetime, timezone
        from early_winter import investment_primary_sources as primary
        folder = Path(self.enterContext(TemporaryDirectory()))
        knowledge = folder / "uploads"
        knowledge.touch()
        sources = WorkbenchSources(folder/"no-articles", folder/"no-research", knowledge)
        with patch("early_winter.document_library.search_pages", side_effect=AssertionError("must not read uploads")):
            self.assertEqual(sources.search("NVDA", self.cutoff, include_excerpts=True), [])
        with patch("early_winter.document_library.index_pdf", side_effect=AssertionError("must not use shared index")):
            doc = primary._document(b"%PDF-test", "application/pdf", "https://ir.amd.com/q3.pdf",
                                    "Third quarter results", datetime.now(timezone.utc), "AMD", "AMD", "10-Q",
                                    "quarterly revenue", extracted="Quarterly revenue rose 35 percent to $14 billion.",
                                    index_public_pdfs=False)
        self.assertIn("35 percent", " ".join(doc["data"]["excerpts"]))

    def test_newsroom_dateline_is_the_issuer_date_while_cutoff_is_conservative(self):
        from early_winter import investment_primary_sources as primary
        text = '<div class="article-date"> November 17, 2026 </div>'
        published = primary._issuer_publication({}, text)
        stamp = primary._timestamp(published, day_end=True).isoformat()
        row = news._document_row({"data":{"issuer":"NVIDIA", "symbol":"NVDA", "publisher_publication":published},
                                  "provider":"NVIDIA", "content_scope":"official_document_excerpt", "url":"https://nvidianews.nvidia.com/news/q3",
                                  "title":"NVIDIA third quarter results", "available_at":stamp}, "NVDA")
        self.assertEqual(row["date"], "2026-11-17")
        self.assertTrue(row["available_at"].startswith("2026-11-18"))
