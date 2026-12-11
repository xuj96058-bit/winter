import unittest
from datetime import timedelta

from winter_agents import investment_research as analysis
from winter_agents import news_signal_events, vibe_news


def release(symbol="MSFT", title="Microsoft FY2025 Q3 results", excerpt=None, url=None):
    body = excerpt or "Quarterly revenue was $70.1 billion, up 13% year over year. Operating income fell 2%."
    url = url or "https://www.microsoft.com/en-us/investor/earnings/fy-2025-q3/press-release-webcast"
    stamp = "2025-04-30T21:00:00Z"
    return vibe_news._record("public_feed", symbol, title, body, url, "Issuer IR", "2025-04-30",
                             stamp, stamp, stamp, vibe_news._digest(body))


def enriched(row):
    return analysis.enrich_event(news_signal_events._extract(row), row)


class InvestmentDeskResearch(unittest.TestCase):
    def test_original_citation_contrary_metric_and_sector_comparison(self):
        row = release()
        event = enriched(row)
        self.assertEqual((event["symbol"], event["period"], event["observed_pct"], event["direction"]),
                         ("MSFT", "FY2025-Q3", 13, "buy"))
        self.assertTrue(analysis.valid_event(event, row["available_at"]))
        report = analysis.build_report(event, as_of=row["available_at"])
        self.assertEqual((report["actionability"], report["related_etf"]), ("candidate", "XLK"))
        self.assertEqual(report["contrary_evidence"][0]["excerpt"], "Operating income fell 2%.")
        self.assertEqual(report["evidence"][0]["evidence_id"], row["id"])
        self.assertIn("持倉權重須另外核實", report["relationship"])

    def test_primary_filing_identity_period_and_comparable_earnings(self):
        row = release("MU", "Micron second-quarter results",
                      "Quarterly revenue was $8.05 billion, up from $5.82 billion a year earlier "
                      "and down from $8.71 billion in the prior quarter.",
                      "https://investors.micron.com/news/second-quarter-of-fiscal-2025/")
        event = enriched(row)
        self.assertEqual((event["symbol"], event["observed_pct"]), ("MU", 38.3162))
        self.assertEqual(event["reported_metric"]["prior_usd_billion"], 5.82)
        report = analysis.build_report(event)
        self.assertIn("down from $8.71 billion in the prior quarter", report["contrary_evidence"][0]["excerpt"])
        self.assertEqual(report["evidence"][0]["origin"], "public_feed")
        self.assertEqual(report["related_etfs"], ["XLK", "SMH"])
        sec = release("MU", "MU FY2025 Q2 results · SEC 10-Q",
                      "Quarterly revenue was $8.05 billion, up 38.3% year over year.",
                      "https://www.sec.gov/Archives/edgar/data/723125/000072312525000041/mu-20250301.htm")
        self.assertEqual(enriched(sec)["event_id"], event["event_id"])
        self.assertEqual(enriched(dict(sec, url=sec["url"].replace("/723125/", "/789019/")))["direction"], "hold")

    def test_quarter_and_basis_must_be_documented(self):
        row = release()
        for text in ("Cloud revenue grew 13% year over year to $70.1 billion.",
                     "Revenue from consulting grew 13% year over year to $70.1 billion.",
                     "Net revenue was $70.1 billion, up 13% in the previous quarter.",
                     "Revenue grew 13% to $70.1 billion.",
                     "Revenue was $70.1 billion, up 13% year over year in constant currency.",
                     "Revenue was $70.1 billion, up 13% year over year according to the forecast.",
                     "Revenue was $70.1 billion, up 13% year over year, versus $20 billion last year.",
                     "Tesla reported quarterly revenue of $70.1 billion, up 13% year over year.",
                     "Quarterly revenue was $70.1 billion and operating income grew 13% year over year."):
            with self.subTest(text=text):
                self.assertEqual(enriched(dict(row, excerpt=text))["direction"], "hold")
        for bad in (dict(row, title="Microsoft FY2025 Q2 results"),
                    dict(row, title="Micron FY2025 Q3 results"),
                    dict(row, url="https://microsoft.com.example.com/earnings"),
                    dict(row, url="https://example.com@microsoft.com/earnings"),
                    dict(row, title="Microsoft and Adobe FY2025 Q3 results")):
            self.assertEqual(enriched(bad)["direction"], "hold")

    def test_model_abstention_retains_reported_facts_and_future_is_excluded(self):
        row = release()
        event = enriched(row)
        earlier = vibe_news._stamp(row["available_at"]) - timedelta(seconds=1)
        report = analysis.build_report(dict(event, direction="hold", reason="model_requested_observation_or_conflicting_direction"))
        self.assertEqual((report["actionability"], report["metric"]["change_pct"]), ("watch", 13))
        report = analysis.build_report(event, as_of=earlier)
        self.assertEqual((report["actionability"], report["evidence"]), ("watch", []))
        self.assertFalse(analysis.valid_event(event, earlier))
        self.assertFalse(analysis.valid_event(dict(event, observed_pct=44), row["available_at"]))
        self.assertFalse(analysis.valid_event(dict(event, source_sha256="missing"), row["available_at"]))
        self.assertEqual(enriched(dict(row, available_at="2025-05-05T21:00:00Z"))["direction"], "hold")

    def test_directional_sector_citation_requires_sector_specific_link(self):
        row = release()
        self.assertTrue(analysis.direct_sector_link(row, "XLK"))
        self.assertFalse(analysis.direct_sector_link(row, "XLF"))
        government = dict(row, title="Modernizing federal payments", url="https://www.federalreserve.gov/newsevents/",
                          excerpt="The government plans to modernize how federal payments are sent.")
        self.assertFalse(analysis.direct_sector_link(government, "XLF"))
        banks = dict(government, title="Bank earnings", excerpt="US banks reported that net profits grew 14% this year.")
        self.assertTrue(analysis.direct_sector_link(banks, "XLF"))
        second = release("CRM", "Salesforce fiscal first-quarter results", "Revenue rose 8% to $9.8 billion.",
                         "https://investor.salesforce.com/news/quarterly-results/")
        self.assertTrue(analysis.direct_sector_link(second, "XLK"))

    def test_conflicting_filings_abstain_only_when_both_versions_are_known(self):
        first = enriched(release())
        next_row = release(excerpt="Quarterly revenue was $60 billion, up 10% year over year.")
        next_row["available_at"] = "2025-05-01T12:00:00Z"
        later = enriched(next_row)
        analysis.flag_conflicting_disclosures([first], [first, later], as_of=first["available_at"])
        self.assertEqual(first["direction"], "buy")
        analysis.flag_conflicting_disclosures([first, later], [first, later], as_of=later["available_at"])
        self.assertEqual((first["reason"], later["direction"]), ("conflicting_issuer_disclosures", "hold"))
        report = analysis.build_report(first, as_of=later["available_at"])
        self.assertEqual(report["actionability"], "watch")
        self.assertEqual(report["contrary_evidence"][0]["evidence_id"], later["evidence_id"])

    def test_all_managed_etf_links_distinguish_direction_from_relevance(self):
        industries = {"XLB":"Mining companies", "XLC":"Telecom operators", "XLE":"Oil producers",
                      "XLF":"US banks", "XLI":"Industrial manufacturers", "XLK":"Software companies",
                      "XLP":"Grocery chains", "XLRE":"Equity REITs", "XLU":"Electric utilities",
                      "XLV":"Medical device makers", "XLY":"Automakers",
                      "SMH":"Semiconductor manufacturers", "IGV":"Enterprise applications"}
        for ticker, industry in industries.items():
            for direction, expected in (("grew", True), ("fell", False)):
                with self.subTest(ticker=ticker, direction=direction):
                    row = dict(title="Business survey", url="https://issuer.example/research",
                               excerpt=f"{industry} reported that sales {direction} 12% in the quarter.")
                    self.assertEqual(analysis.direct_sector_link(row, ticker), expected)
                    self.assertTrue(analysis.direct_sector_link(row, ticker, supporting=False))


if __name__ == "__main__":
    unittest.main()
