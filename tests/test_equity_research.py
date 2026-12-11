from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from winter_agents import a1, equity


class EquityResearchTests(unittest.TestCase):
    def setUp(self):
        # Synthetic filings and prices are isolated from every installation's market data.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        config = root / "config"
        config.mkdir()
        def document(identifier, at):
            return {"id": identifier, "title": "Fixture " + identifier,
                    "url": "https://example.org/" + identifier, "available_at": at}
        def earnings(profit, earlier_id):
            return {"periods": ["Q1", "Q2", "Q3", "Q4"], "profit_attributable_usd_million": [profit] * 4,
                    "weighted_basic_shares_million": [100] * 4,
                    "earlier_filing": document(earlier_id, "2026-01-01T12:00:00+08:00")}
        prior = dict(document("prior-fixture", "2026-08-12T17:40:00+08:00"),
                     gross_margin_pct=[25, 28], margin_quote="Margin from 25% to 28%.")
        filing = dict(document("quarter-fixture", "2026-11-12T17:40:00+08:00"), period="test quarter",
                      currency="USD", revenue_million=100, prior_quarter_revenue_million=90,
                      gross_margin_pct=31, prior_quarter_margin_pct=28, gross_profit_million=31,
                      next_quarter_margin_pct=[23, 25], next_quarter_revenue_growth_pct=[0, 10],
                      margin_quote="Gross margin was 31%.", previous_guidance=prior,
                      trailing_earnings=earnings(25, "earlier-quarter"))
        price = dict(document("current-price", "2026-11-18T20:00:04+08:00"), close=156, currency="HKD", symbol="0981.HK")
        old = dict(earnings(20, "earlier-prior"), symbol="0981.HK", later_filing_id="prior-fixture",
                   price=dict(document("prior-price", "2026-11-11T20:00:04+08:00"), close=156, currency="HKD"))
        company = {"name":"中芯國際", "aliases":["中芯國際","SMIC"], "listings":["0981.HK","688981.SH"],
                   "disclosures":[filing], "valuations":[price], "prior_multiple_observations":[old]}
        secondary = {"name":"騰訊", "aliases":["騰訊"], "listings":["0700.HK"]}
        (config / "equity_evidence.json").write_text(json.dumps({"issuers":[company, secondary]}), encoding="utf-8")
        self.enterContext(patch.object(equity, "ROOT", root))
        self.enterContext(patch.object(equity, "PRIVATE", root))
        self.enterContext(patch.object(equity, "_quote", side_effect=lambda symbol, cutoff, archived: archived))
        self.enterContext(patch("winter_agents.equity_fundamentals.cached_fundamentals", return_value=None))
        equity._catalogue.cache_clear()
        self.addCleanup(equity._catalogue.cache_clear)

    def research(self, question, when="2026-11-19", **context):
        return a1.run_report({"question": question, "as_of": when, **context}, lambda _: None)

    def test_news_leads_add_matching_dated_content_to_existing_company_evidence(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(equity, "PRIVATE", Path(temp)):
            with closing(sqlite3.connect(Path(temp) / "research.sqlite3")) as db:
                db.execute("CREATE TABLE research_sources (body_json, available_at, published_at)")
                for name, day in (("newest", 5), ("next", 4), ("lead", 3), ("later", 6), ("other", 2)):
                    stamp = f"2026-01-{day:02}T11:00:00Z"
                    record = {"id": name, "url": "https://example.org/" + name, "title": name, "text": "Filed results",
                              "entities": ["AMD" if name == "other" else "COST"], "published_at": stamp, "captured_at": stamp}
                    db.execute("INSERT INTO research_sources VALUES(?,?,?)", (json.dumps(record), stamp, stamp))
                db.commit()
            urls = {"https://example.org/" + name for name in ("lead", "later", "other")}
            rows = equity._research_sources("COST", equity._cutoff("2026-01-06T10:59:59Z"), urls)
            self.assertEqual([row["id"] for row in rows], ["newest", "next", "lead"])

    def test_named_stock_uses_dated_issuer_results_and_market_specific_quote(self):
        result = self.research("中芯國際,值得買入嗎")
        self.assertEqual((result["source_mode"], result["symbol"]), ("company_research", "0981.HK"))
        self.assertNotIn("source_report_id", result)
        self.assertIsNone(result["hypothesis"])
        self.assertIn("HKD 156.00", result["markdown"])
        self.assertIn("19.9–20.1", result["markdown"])
        self.assertIn("prior-fixture", result["evidence_ids"])
        self.assertIn("prior-price", result["evidence_ids"])
        self.assertEqual(len(result["evidence_ids"]), len(set(result["evidence_ids"])))
        self.assertIn("3.0 個百分點", result["markdown"])
        self.assertIn("23.0–27.5", result["markdown"])
        self.assertIn("29.5%", result["markdown"])
        self.assertIn("25.0 倍變成 20.0 倍", result["markdown"])
        self.assertIn("15 倍", result["markdown"])
        self.assertIn("壓力測試的假設", result["markdown"])
        self.assertEqual(a1._digest({k: v for k, v in result.items() if k not in {"id", "revision_id"}}),
                         result["revision_id"])

    def test_valuation_stress_uses_the_supplied_price_and_earnings(self):
        earnings = {"periods": ["Q1", "Q2", "Q3", "Q4"], "profit_attributable_usd_million": [25] * 4,
                    "weighted_basic_shares_million": [100] * 4, "earlier_filing": {"id": "prior"}}
        # At 7.80 HKD/USD, 156 HKD / 1 USD equals 20x. If this falls to 15x,
        # break-even EPS rises by one third; flat EPS entails a 25% price loss.
        notes = equity._valuation_bridge(earnings, {"date": "2026-01-30", "close": 156}, None, [])
        self.assertIn("33.3%", notes[-1])
        self.assertIn("25.0%", notes[-1])
        self.assertNotIn("同一股份的前後對照", " ".join(notes))
        earnings["profit_attributable_usd_million"] = [-5] * 4
        self.assertEqual(equity._valuation_bridge(earnings, {"date": "2026-01-30", "close": 156}, None, []), [])

    def test_company_name_does_not_override_explicit_listing(self):
        self.assertEqual(equity.equity_subject("中芯國際 688981.SH"), "688981.SH")
        self.assertEqual(equity.equity_subject("SMIC 688981.sh"), "688981.SH")
        self.assertEqual(equity.equity_subject("中芯國際A股"), "688981.SH")
        self.assertEqual(equity.equity_subject("港股 0981.hk"), "0981.HK")
        mainland = self.research("688981.SH", when="2026-11-18")
        self.assertIn("31.0%", mainland["markdown"])
        self.assertNotIn("HKD 156.00", mainland["markdown"])
        self.assertNotIn("prior-price", mainland["evidence_ids"])

    def test_historical_cutoff_excludes_unpublished_prices_and_filings(self):
        before = self.research("SMIC", when="2026-11-12T17:39:00+08:00")
        self.assertFalse(before["evidence"])
        after = self.research("SMIC", when="2026-11-18T19:59:00+08:00")
        self.assertIn("quarter-fixture", after["evidence_ids"])
        self.assertNotIn("current-price", after["evidence_ids"])
        self.assertNotIn("19.9–20.1", after["markdown"])

    def test_company_matching_and_existing_research_are_not_specific_to_smic(self):
        saved = {"id": "company-fixture", "title": "Example filing", "date": "2026-11-12",
                 "url": "https://example.org/filing", "text": "Example source content"}
        with patch.object(equity, "_research_sources", return_value=[saved]):
            research = self.research("Is NVIDIA worth buying?")
        self.assertEqual(research["symbol"], "NVDA")
        self.assertTrue(research["evidence"])
        self.assertNotIn("中芯國際", research["markdown"])
        self.assertNotIn("HKEX-00981-2026-11-18", research["evidence_ids"])
        followup = self.research("值得買嗎", prior_research_question="中芯國際")
        self.assertEqual(followup["symbol"], "0981.HK")

    def test_unknown_or_multiple_names_prompt_for_the_company(self):
        for ask in ("騰訊和中芯國際", "示例虛構公司"):
            with self.subTest(ask=ask):
                result = self.research(ask, invited_role="a1")
                self.assertIsNone(result["symbol"])
                self.assertEqual(result["status"], "insufficient_evidence")
                self.assertFalse(result["evidence"])
                self.assertNotIn("source_report_id", result)
