import unittest
from unittest.mock import patch

from early_winter.investment_primary_sources import _issuer_publication, fetch_company_disclosures


class IssuerReportNavigationTests(unittest.TestCase):
    def setUp(self):
        self.root = "https://corporate.issuer.example"
        self.html = {
            "/": """<html><a href="/index">Quarterly Earnings</a><a href="/news">Press Releases</a>
                    <a href="/report">Issuer Reports Third Quarter 2024 Sales and Earnings Results</a></html>""",
            "/report": """<html><head><meta property="og:title" content="Issuer Reports Third Quarter 2024 Sales and Earnings Results">
                       <meta name="site_publishdate_company" content="2024-11-14T14:00:00Z"></head><body>
                       <div class="field_publish_date"><time datetime="2024-11-14T13:00:00Z">Nov 14 2024</time></div>
                       <p>Reported operating income increased to $3 million during the fiscal quarter.</p>
                       <p>Net sales increased to $10 million in the third quarter of the fiscal year.</p></body></html>""",
            "/index": """<html><meta property="og:title" content="Quarterly Earnings"><meta name="site_publishdate_company" content="2024-01-01T00:00:00Z">
                        <p>Historical revenue was $99 million before the current results.</p>
                        <a href="/archive.pdf">Press Release</a></html>""",
            "/news": "<html><body></body></html>",
        }
        self.calls = []
    def fetch(self, url):
        self.calls.append(url)
        page = self.html.get(url.removeprefix(self.root))
        if page is None:
            raise ValueError("http_404")
        return page.encode(), "text/html"

    def run_question(self, cutoff):
        with patch("early_winter.investment_primary_sources.sec_user_agent", side_effect=ValueError):
            return fetch_company_disclosures("ZZZ", "revenue earnings", cutoff, limit=1,
                                             issuer_website=self.root, fetch=self.fetch)

    def test_concrete_quarterly_report_precedes_earnings_archive(self):
        result = self.run_question("2024-11-14T14:00:01Z")
        self.assertEqual(self.calls, [self.root + "/", self.root + "/report"])
        self.assertEqual(result["documents"][0]["url"], self.root + "/report")
        self.assertEqual(result["documents"][0]["available_at"], "2024-11-14T14:00:00+00:00")

    def test_early_cutoff_excludes_the_release_and_the_index(self):
        result = self.run_question("2024-11-14T13:30:00Z")
        self.assertEqual(result["documents"], [])

    def test_only_publication_context_allows_a_time_element(self):
        markup = '<div class="field_publish_date"><time datetime="2024-12-01">Dec 1</time></div>'
        self.assertEqual(_issuer_publication({}, markup), "2024-12-01")
        self.assertIsNone(_issuer_publication({}, markup.replace("field_publish_date", "event_date")))

    def test_two_reports_can_be_reached_via_financial_release_index(self):
        self.html["/"] = self.html["/"].replace("</html>", '<a href="/archive">Financial Press Releases</a></html>')
        self.html["/archive"] = '<html><a href="/previous">Issuer Reports Second Quarter 2024 Results</a></html>'
        self.html["/previous"] = self.html["/report"].replace("Third Quarter", "Second Quarter").replace("11-14", "08-15")
        with patch("early_winter.investment_primary_sources.sec_user_agent", side_effect=ValueError):
            result = fetch_company_disclosures("ZZZ", "revenue", "2024-11-15T12:00:00Z", limit=2,
                                               issuer_website=self.root, fetch=self.fetch)
        self.assertEqual([row["url"] for row in result["documents"]],
                         [self.root + "/report", self.root + "/previous"])
        self.assertNotIn(self.root + "/index", self.calls)
