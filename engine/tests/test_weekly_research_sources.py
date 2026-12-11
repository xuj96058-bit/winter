"""Point-in-time archive discovery, issuer periods, and independent source failures."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter import weekly_research_sources as src


def fixture():
    head = """EARNINGS INSIGHT July 2, 2026 Key Metrics
    Earnings Scorecard: For Q1 2026 (with 95% of S&P 500 companies reporting actual results),
    71% of S&P 500 companies have reported a positive EPS surprise.
    Earnings Growth: For Q1 2026, the blended (year-over-year) earnings growth rate for the S&P 500 is 3.2%.
    Valuation: The forward 12-month P/E ratio for the S&P 500 is 18.7. This P/E ratio is above the
    5-year average (17.5) and below the 10-year average (19.3)."""
    body = """In aggregate, companies are reporting earnings that are 1.2% below estimates.
    For Q2 2026, analysts are projecting earnings growth of 8.2% and revenue growth of 4.5%.
    For Q3 2026, analysts are projecting earnings growth of 12.9%.
    At the sector level, the Energy (14.2) sector has the lowest forward 12-month P/E ratios.
    At the sector level, the Financials (+25.0%) sector has the highest expected price change.
    The blended earnings growth rate for the Financials sector has increased to 12.3%.
    On July 1, the forward 12-month P/E ratio for the S&P 500 was 18.7. This forward 12-month
    P/E ratio was based on a closing price of 6,545 and a forward 12-month EPS estimate of $350.00."""
    return [head,body]


class WeeklyResearchSourcesTest(unittest.TestCase):
    def test_measures_are_independent_and_dates_from_source(self):
        day = date(2026,7,2)
        row = src._parse_report(fixture(),day,src.FACTSET_ARCHIVE+"070226.pdf")
        observed = row["metrics"]
        self.assertEqual(row["quarter"],"Q1 2026")
        self.assertEqual((row["forecast_quarter"],observed["next_quarter_earnings_growth_pct"]),("Q2 2026",8.2))
        self.assertEqual((observed["positive_eps_surprise_pct"],observed["aggregate_eps_surprise_pct"]),(71,-1.2))
        self.assertEqual((row["report_date"],row["price_date"]),("2026-07-02","2026-07-01"))
        self.assertEqual((observed["index_close"],observed["forward_eps_usd"]),(6545,350))
        self.assertEqual(observed["forward_pe_10y_avg"],19.3)
        self.assertEqual(row["sector_metrics"],{"XLE":{"forward_pe":14.2},"XLF":{"blended_earnings_growth_pct":12.3}})
        with self.assertRaises(ValueError):
            src._parse_report(fixture(),date(2026,7,3),row["url"])

    def test_never_assumes_report_date_or_imputes_missing_eps(self):
        pages=fixture()
        pages[1]=pages[1].split("On July 1,")[0] + "The bottom-up target price for the S&P 500 is 7,500, which is 15% above the closing price of 6,522."
        row=src._parse_report(pages,date(2026,7,2),"url")
        self.assertEqual(row["price_date"],"")
        self.assertEqual(row["metrics"]["index_close"],6522)
        self.assertNotIn("forward_eps_usd",row["metrics"])

    def test_featured_essay_does_not_supply_standard_current_quarter_scorecard(self):
        head, overview = fixture()
        essay = "Prior period. In aggregate, companies are reporting earnings that are 99% above estimates."
        row = src._parse_report([head, "Table of Contents Overview 4", essay, "Overview " + overview],
                                date(2026,7,2),"url")
        self.assertEqual(row["metrics"]["aggregate_eps_surprise_pct"],-1.2)

    def test_holiday_edition_and_previous_actual_edition(self):
        # The previous actual edition occurs two weeks earlier, and not on a Friday.
        available={date(2026,7,2):"A", date(2026,6,18):""}
        def report(day,url,end):
            if day in available and url.endswith(day.strftime("%m%d%y")+available[day]+".pdf"):
                return {"report_date":str(day), "url":url}
            raise HTTPError(url,404,"missing",{},None)
        with patch.object(src,"_get",return_value=b"<h6>July 3, 2026</h6><h6>July 2, 2026</h6>"), patch.object(src,"_report_pdf",side_effect=report):
            rows,gaps=src._factset_reports(date(2026,7,3))
        self.assertEqual([r["report_date"] for r in rows],["2026-07-02","2026-06-18"])
        self.assertFalse(gaps)

    def test_independent_fallback_cache_and_strict_cutoff(self):
        end=date(2026,7,3)
        url=src.FACTSET_ARCHIVE+"070226.pdf"
        row=src._parse_report(fixture(),date(2026,7,2),url)
        with TemporaryDirectory() as tmp, patch.object(src,"_factset_reports",return_value=([row],[])), \
             patch.object(src,"_issuer_reports",side_effect=TimeoutError), patch.dict("os.environ",{"SEC_USER_AGENT":""}):
            rows,gaps=src.collect_research_sources(str(end),sector_symbols=["XLE"],cache_dir=tmp)
            self.assertEqual(rows,[row])
            self.assertTrue(any("XOM" in gap for gap in gaps))
            with patch.object(src,"_get",side_effect=AssertionError("offline replay performed network I/O")):
                offline,_=src.collect_research_sources(str(end),sector_symbols=["XLE"],allow_network=False,cache_dir=tmp)
                self.assertEqual(offline,rows)
                path=Path(tmp)/str(end)/"FactSet.json"
                saved=json.loads(path.read_text(encoding="utf-8"))
                saved["records"][0]["available_at"]="2026-07-06"
                path.write_text(json.dumps(saved),encoding="utf-8")
                self.assertEqual(src.collect_research_sources(str(end),allow_network=False,cache_dir=tmp)[0],[])

    def test_issuer_case_uses_quarter_and_issuer_dated_receipt(self):
        html="""Released July 30, 2026. ExxonMobil Corporation today announced second-quarter 2026 earnings of
        $2.0 billion, or $0.50 per share. Adjusted earnings were $2.2 billion, or $0.55 per share.
        Cash flow from operating activities was $3.8 billion and free cash flow was $3.3 billion. Shareholder
        distributions totaled $2.9 billion, including $2.3 billion of dividends and $0.6 billion of share repurchases."""
        row=src._xom_release(html,date(2026,7,30),"https://investor.exxonmobil.com/report")
        self.assertEqual((row["quarter"],row["metrics"]["diluted_eps_usd"]),("Q2 2026",0.5))
        self.assertAlmostEqual(row["metrics"]["free_cash_flow_usd"],3.3e9)
        self.assertAlmostEqual(row["metrics"]["shareholder_distributions_usd"],2.9e9)
        with self.assertRaises(ValueError):
            src._xom_release(html,date(2026,8,1),row["url"])

    def test_latest_eligible_filing_excludes_amendments_later_values_and_ytd(self):
        accn="0000000001-26-000002"
        data={"name":"Synthetic issuer","filings":{"recent":{"form":["10-Q","10-Q","10-Q"],
            "filingDate":["2026-05-02","2026-04-30","2026-04-28"],"reportDate":["2026-03-31"]*3,
            "acceptanceDateTime":["2026-05-02T00:30:00Z","2026-05-02T00:05:00Z","2026-04-28T17:00:00Z"],
            "accessionNumber":["","","0000000001-26-000002"],"primaryDocument":["","","results.htm"]}}}
        def fact(start,amount,number=accn):
            return {"start": start,"end":"2026-03-31","val":amount,"accn":number,"filed":"2026-04-28","form":"10-Q"}
        def get(url,**kwargs):
            if "submissions" in url:
                return json.dumps(data).encode()
            unit="USD/shares" if "PerShare" in url else "USD"
            entries=[fact("2026-01-01",2),fact("2025-10-01",90),fact("2026-01-01",999,"later-accession")]
            return json.dumps({"units":{unit:entries}}).encode()
        with patch.dict("os.environ",{"SEC_USER_AGENT":"Test contact qa@winter.invalid"}), patch.object(src,"_get",side_effect=get):
            rows,_=src._sec_report("XLF",date(2026,5,1))
        self.assertEqual(rows[0]["metrics"],{"net_income_usd":2,"diluted_eps_usd":2})
        self.assertEqual(rows[0]["accession"],accn)
        self.assertEqual(rows[0]["period_start"],"2026-01-01")

    def test_healthcare_release_only_uses_current_reported_column(self):
        day=date(2026,7,15)
        page="""<meta property="article:published_time" content="2026-07-15T08:00">
        <meta property="article:modified_time" content="2026-07-16T10:00">
        <h1>Johnson &amp; Johnson reports Q2 2026 results</h1>
        Overall financial results Q2 ($ in Millions, except EPS) 2026 2025 % Change
        Reported Sales $23,000 $20,000 15% Net Earnings $(340) $9,000 EPS (diluted) $(0.10) $5.90
        Adjusted EPS (diluted) $3.50 $3.10"""
        with self.assertRaises(ValueError):
            src._jnj_release(page,day,"https://www.jnj.com/report",day)
        row=src._jnj_release(page,day,"https://www.jnj.com/report",date(2026,7,17))
        self.assertEqual(row["metrics"],{"revenue_usd":23e9,"net_income_usd":-340e6,"diluted_eps_usd":-.1})
        self.assertEqual(row["available_at"],"2026-07-16")


if __name__ == "__main__":
    unittest.main()

