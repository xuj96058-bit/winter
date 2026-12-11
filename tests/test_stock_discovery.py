import unittest
from unittest.mock import patch

from early_winter.stock_discovery import is_stock_discovery
from winter_agents import a1, assistant_research, department_queries, stock_watchlist


def release(symbol, date, change, *, available=None, period=None, source=None):
    return dict(symbol=symbol, published_at=date, available_at=available or date,
                event_type="quarterly_revenue_yoy", observed_pct=change, period=period or date[:7],
                evidence_id=source or symbol + date, publisher=symbol, title=symbol + " earnings",
                sector_etf="XLK", url=f"https://issuer.example/{symbol}/{source or date[:10]}")


class StockDiscoveryTests(unittest.TestCase):
    def test_open_equity_queries_share_one_intent_across_languages(self):
        for text in ("最近有什麽推薦的股票？", "最近有什麽推薦的股票或者投資方向？",
                     "推薦個股與ETF", "金融股有甚麼推介？", "US equities to buy", "Which stocks should I research?"):
            with self.subTest(text=text):
                self.assertTrue(is_stock_discovery(text))
        for text in ("目前港股市場有什麼投資方向", "推薦股票型ETF", "What stock market sectors should I watch?",
                     "Recommend stock ETFs", "只推薦基金，不要股票", "Which stocks? ETFs only"):
            with self.subTest(text=text):
                self.assertFalse(is_stock_discovery(text))

    def test_actual_archive_route_uses_issuer_facts_at_the_cutoff(self):
        now = "2026-12-07T09:00:00+08:00"
        rows = [release("AAA", "2026-12-01T09:00:00Z", 11), release("AAA", "2026-11-01T09:00:00Z", 9),
                release("HIDDEN", "2026-12-01T09:00:00Z", 80, available="2026-12-07T02:00:00Z"),
                release("WEAK", "2026-12-01T09:00:00Z", -4),
                release("CONFLICT", "2026-12-01T09:00:00Z", 12, source="release"),
                release("CONFLICT", "2026-12-01T09:00:00Z", 18, source="amendment")]
        q = "最近有什麽推薦的美國股票？"
        with patch.object(stock_watchlist.news_signal_events, "collect_events", return_value=rows) as collect, \
             patch.object(stock_watchlist, "cached_fundamentals", return_value=None):
            report = a1.run_report(dict(question=q, as_of=now, options={"research_mode": "archive"}), lambda _: None)
            packet = department_queries.research_news(None, q, {"research_mode": "archive"}, now, None)
        self.assertEqual(report["source_mode"], "stock_discovery")
        self.assertEqual({r["symbol"] for r in report["evidence"]}, {"AAA"})
        self.assertIn("11%", report["markdown"])
        self.assertIn("9%", report["markdown"])
        self.assertEqual(packet["queries"], ["AAA"])
        self.assertEqual(packet["evidence_ids"], [report["evidence"][0]["id"]])
        self.assertFalse(collect.call_args.kwargs["use_model"])

    def test_geographic_coverage_has_no_us_substitution(self):
        with patch.object(stock_watchlist, "_us_candidates", side_effect=AssertionError):
            result = stock_watchlist.local_stock_report("有什麼日本股票值得關注？", "2026-12-07", "zh-Hant")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["evidence_ids"], [])

    def test_unmatched_library_text_is_context_and_attached_source_can_be_read(self):
        for dept in ("research", "news"):
            rows = [dict(id="old", origin="knowledge", title="Candlesticks", excerpt="Unrelated text"),
                    dict(id="direct", origin="article_store", title="Earnings", url="https://issuer.example/report"),
                    dict(id="upload", origin="task_document", title="Chosen document", excerpt="Selected page")]
            a = dict(evidence=[dict(id="primary", url=rows[1]["url"])], evidence_ids=["primary"])
            other, direct, selected = assistant_research.evidence_notes(rows, dept, a)
            self.assertEqual(other["usage"], "context")
            self.assertNotIn("purpose", other)
            self.assertEqual(direct["usage"], "cited")
            self.assertEqual(selected["purpose"], "local_source_excerpt")
