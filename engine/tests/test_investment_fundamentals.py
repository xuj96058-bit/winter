"""Offline adapter tests; fixtures are not live evidence or performance tests."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from early_winter import investment_fundamentals as funds
from early_winter.investment_data import load_research_archive, eligible_instruments
from early_winter.sector_opportunities import _sources

CATALOG=[{"symbol":"SMH","asset_type":"etf","scope":"theme","sector":"information_technology","theme":"semiconductors"},
    {"symbol":"AAA","asset_type":"stock","scope":"company","sector":"information_technology"},
    {"symbol":"^GSPC","asset_type":"index","scope":"index","sector":"multiasset"},
    {"symbol":"CL=F","asset_type":"future","scope":"future","sector":"multiasset"}]


class Provider:
    def __init__(self):
        self.calls=[]
        self.holdings=[{"symbol":"AAA","Name":"A","Holding Percent":.3},{"symbol":"BBB","Name":"B","Holding Percent":.2}]
        self.info={"AAA":{"forwardPE":10,"forwardEps":5,"currency":"USD","regularMarketPrice":50},
            "BBB":{"forwardPE":20,"forwardEps":4,"currency":"USD","regularMarketPrice":80}}
        self.trends={"AAA":{"current":11,"30daysAgo":10},"BBB":{"current":8,"30daysAgo":10}}

    def result(self,data):
        return {"status":"ok","data":deepcopy(data),"captured_at":datetime.now(timezone.utc).isoformat()}

    def call(self,tool,arguments):
        self.calls.append((tool,arguments))
        if tool=="get_fund_data":
            return self.result({"symbol":arguments["symbol"],"top_holdings":self.holdings})
        if tool=="get_estimates":
            self.assert_normalized=arguments["methodology"]=="normalized"
            return self.result({"symbol":arguments["symbol"],"eps_trend":[{"period":"+1y","methodology":"normalized","currency":"USD",**self.trends[arguments["symbol"]]}]})
        raise AssertionError(tool)

    def fields(self,symbol):
        self.calls.append(("fields",symbol))
        return self.result({"symbol":symbol,**self.info.get(symbol,{"regularMarketPrice":6000,"currency":"USD","quoteType":"INDEX"})})


class FundamentalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.provider=Provider()

    def fetch(self,symbols=("SMH",),**kwargs):
        return funds.fetch_fundamental_evidence(symbols,cache_dir=self.folder,client=self.provider,
            field_reader=self.provider.fields,catalog=CATALOG,**kwargs)

    def test_weighted_revision_and_harmonic_pe_are_not_summed_eps(self):
        result=self.fetch()
        values={row["metric"]:row["value"] for row in result["observations"]}
        self.assertAlmostEqual(values["holdings_weight_coverage_pct"],50)
        self.assertAlmostEqual(values["eps_revision_30d_fy1_pct"],-2)
        self.assertAlmostEqual(values["forward_earnings_yield_pct"],8)
        self.assertAlmostEqual(values["forward_pe_covered_holdings"],12.5)
        self.assertEqual(values["fundamental_snapshot_available"],"available")
        self.assertNotIn("forward_eps",values)
        self.assertEqual(len(result["sources"]),1)
        self.assertLessEqual(len(result["sources"][0]["text"]),2400)
        self.assertEqual(result["sources"][0]["valuation_status"],"partial")
        self.assertTrue(self.provider.assert_normalized)

    def test_missing_or_nonpositive_revision_and_pe_are_excluded_from_coverage(self):
        self.provider.trends["BBB"]["30daysAgo"]=0
        self.provider.info["BBB"]["forwardPE"]=-10
        result=self.fetch()
        values={row["metric"]:row["value"] for row in result["observations"]}
        self.assertAlmostEqual(values["eps_revision_coverage_pct"],30)
        self.assertAlmostEqual(values["forward_valuation_coverage_pct"],30)
        self.assertAlmostEqual(values["eps_revision_30d_fy1_pct"],10)
        self.assertAlmostEqual(values["forward_pe_covered_holdings"],10)

    def test_event_requires_holdings_revision_and_valuation_all_present(self):
        self.provider.trends={key:{"current":None,"30daysAgo":None} for key in self.provider.trends}
        result=self.fetch()
        self.assertEqual(result["status"],"partial")
        self.assertNotIn("fundamental_snapshot_available",{row["metric"] for row in result["observations"]})

    def test_cached_poll_stable_real_refresh_recaptures_unchanged_values(self):
        first=self.fetch()
        count=len(self.provider.calls)
        second=self.fetch()
        self.assertEqual(len(self.provider.calls),count)
        self.assertEqual(first["sources"],second["sources"])
        third=self.fetch(refresh=True)
        self.assertNotEqual(first["sources"][0]["id"],third["sources"][0]["id"])
        self.assertEqual(first["sources"][0]["provenance"]["semantic_data_sha256"],third["sources"][0]["provenance"]["semantic_data_sha256"])
        self.assertGreater(third["sources"][0]["available_at"],first["sources"][0]["available_at"])

    def test_current_snapshot_dates_and_archive_integrity(self):
        before=datetime.now(timezone.utc).isoformat()
        result=self.fetch()
        row=result["sources"][0]
        self.assertGreaterEqual(row["available_at"],before)
        self.assertIsNone(row["original_published_at"])
        self.assertIsNone(row["provenance"]["holdings_report_date"])
        self.assertFalse(row["provenance"]["historical_point_in_time"])
        loaded=load_research_archive(Path(result["snapshot_path"]),result["effective_as_of"])
        admitted,excluded=_sources(loaded,result["effective_as_of"])
        self.assertEqual(list(admitted),[row["id"]])
        self.assertEqual(excluded,[])
        self.assertEqual(loaded[0]["observations"],result["observations"])

    def test_standalone_company_has_direct_eps_and_pe(self):
        result=self.fetch(("AAA",))
        values={row["metric"]:row["value"] for row in result["observations"]}
        self.assertEqual(values["forward_eps"],5)
        self.assertEqual(values["forward_pe"],10)
        self.assertEqual(result["sources"][0]["scope"],"company")
        self.assertEqual(result["applicability"]["AAA"]["asset_type"],"stock")

    def test_reporting_currency_is_not_falsely_assigned_to_forward_eps(self):
        self.provider.info["AAA"].update(currency="USD",financialCurrency="JPY")
        source=self.fetch(("AAA",))["sources"][0]
        content=json.loads(source["text"])
        self.assertEqual(content["quote_currency"],"USD")
        self.assertEqual(content["financial_reporting_currency"],"JPY")
        self.assertIsNone(content["forward_eps_currency"])

    def test_index_future_never_get_company_earnings_or_holdings(self):
        result=self.fetch(("^GSPC","CL=F"))
        self.assertEqual(len(result["sources"]),2)
        self.assertEqual({r["metric"] for r in result["observations"]},{"quote_snapshot_available"})
        self.assertTrue(all(row[0]=="fields" for row in self.provider.calls))
        self.assertTrue(all(row["sectors"]==[] for row in result["sources"]))
        self.assertEqual(result["applicability"]["CL=F"]["fundamentals"],"not_applicable")
        catalogue=funds.fundamental_metric_catalog(("^GSPC","CL=F"),catalog=CATALOG)
        self.assertEqual({row["metric"] for row in catalogue},{"quote_snapshot_available"})

    def test_bad_symbols_and_holdings_bounds_fail_before_requests(self):
        for symbols,kwargs in [(("AAPL;cmd",),{}),(("SMH",),{"max_holdings":11})]:
            with self.assertRaises(ValueError):
                self.fetch(symbols,**kwargs)
        self.assertEqual(self.provider.calls,[])

    def test_missing_provider_values_are_not_zero_signals(self):
        self.provider.info["AAA"]={}
        self.provider.trends["AAA"]={"current":None,"30daysAgo":None}
        result=self.fetch(("AAA",))
        self.assertEqual(result["status"],"unavailable")
        self.assertEqual(result["observations"],[])

    def test_resolver_reuses_known_exact_rows_without_provider_call(self):
        known={"symbol":"AAA","name":"Saved instrument","asset_type":"stock"}
        def forbidden(symbol): raise AssertionError("No provider for known selected instrument")
        result=funds.resolve_public_instruments(("AAA",),cache_dir=self.folder,catalog=[known],field_reader=forbidden)
        self.assertEqual(result["instruments"],[known])
        self.assertEqual(result["diagnostics"]["known_reused"],1)

    def test_resolver_verifies_actual_type_not_symbol_or_name_guess(self):
        def reader(symbol):
            return self.provider.result({"symbol":symbol,"quoteType":"ETF" if symbol=="ABCD" else "EQUITY",
                "longName":"Fund sounding name","currency":"USD","sector":"Technology","industry":"Semiconductors"})
        result=funds.resolve_public_instruments(("ABCD","FUND"),cache_dir=self.folder,catalog=[],field_reader=reader)
        rows={row["symbol"]:row for row in result["instruments"]}
        self.assertEqual(rows["ABCD"]["asset_type"],"etf")
        self.assertEqual(rows["FUND"]["asset_type"],"stock")
        self.assertEqual(rows["FUND"]["sector"],"information_technology")
        self.assertEqual(rows["FUND"]["scope"],"company")
        self.assertEqual(len(eligible_instruments(result["effective_as_of"],result["instruments"])),2)

    def test_resolver_index_and_future_are_references_without_invented_contracts(self):
        def reader(symbol):
            return self.provider.result({"symbol":symbol,"quoteType":"INDEX" if symbol.startswith("^") else "FUTURE",
                "shortName":"Actual provider name","currency":"USD","expireDate":1790000000})
        result=funds.resolve_public_instruments(("^RUT","HG=F"),cache_dir=self.folder,catalog=[],field_reader=reader)
        index,future=result["instruments"]
        self.assertEqual(index["quote_unit"],"points")
        self.assertEqual(index["execution_kind"],"directional_reference")
        self.assertEqual(future["quote_unit"],"quote_points")
        self.assertFalse(future["quote_unit_verified"])
        self.assertFalse(future["contract_details_verified"])
        self.assertNotIn("multiplier",future)
        self.assertNotIn("expiry",future)

    def test_resolver_rejects_missing_identity_or_provider_substitution(self):
        fixtures=[({"symbol":"WRONG","quoteType":"EQUITY","longName":"Name","currency":"USD"},"provider_symbol_mismatch"),
            ({"symbol":"ABCD","longName":"Name","currency":"USD"},"unsupported_provider_asset_type"),
            ({"symbol":"ABCD","quoteType":"EQUITY","currency":"USD"},"provider_identity_fields_missing")]
        for data,code in fixtures:
            with self.subTest(code=code):
                result=funds.resolve_public_instruments(("ABCD",),cache_dir=self.folder,catalog=[],refresh=True,
                    field_reader=lambda symbol:self.provider.result(data))
                self.assertEqual(result["instruments"],[])
                self.assertEqual(result["gaps"][0]["code"],code)

    def test_resolver_non_usd_is_gap_not_fake_conversion(self):
        result=funds.resolve_public_instruments(("SAP.DE",),cache_dir=self.folder,catalog=[],
            field_reader=lambda symbol:self.provider.result({"symbol":symbol,"quoteType":"EQUITY","shortName":"SAP","currency":"EUR"}))
        self.assertEqual(result["instruments"],[])
        self.assertEqual(result["gaps"][0]["currency"],"EUR")

    def test_resolver_bounds_before_provider(self):
        for symbols in [("AAPL;whoami",),tuple("T"+str(i) for i in range(13))]:
            with self.assertRaises(ValueError):
                funds.resolve_public_instruments(symbols,cache_dir=self.folder,catalog=[],field_reader=self.provider.fields)
        self.assertEqual(self.provider.calls,[])


if __name__=="__main__":
    unittest.main()
