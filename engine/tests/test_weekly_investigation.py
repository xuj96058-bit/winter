import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from early_winter.weekly_archive import load_report, save_report
from early_winter.weekly_investigation import enrich_weekly_report
from early_winter.weekly_commentary import collect_commentary
from test_weekly_research import END, observation, report


def source(day, suffix, **extra):
    return dict(id=suffix, title=suffix, summary="dated observation", published_at=day,
                publisher="FactSet", url="https://example.org/"+suffix, **extra)


class InvestigationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"weekly.sqlite"
        base = report(observation("SPY", 100, 106), observation("XLE", 100, 110), observation("XLK", 100, 95),
                      observation("^GSPC", 100, 103, daily_levels=[
                          {"date":"2025-09-08","value":104}, {"date":"2025-09-10","value":101}]),
                      observation("DGS10", 4.25, 4.30, metric="yield"),
                      observation("DFII10", 1.9, 2.02, metric="yield"))
        self.base = load_report(save_report(base, db_path=self.db), db_path=self.db)

    def test_sources_cutoff_and_derived_claims_are_bound_to_the_vintage(self):
        prev = source("2025-09-05", "old", quarter="Q2", forecast_quarter="Q3",
                      metrics={"forward_pe":19,"blended_earnings_growth_pct":12,"next_quarter_earnings_growth_pct":16})
        now = source(END, "new", quarter="Q3", forecast_quarter="Q4",
                     metrics={"forward_pe":20,"forward_pe_10y_avg":18,"blended_earnings_growth_pct":14,
                              "next_quarter_earnings_growth_pct":15})
        issuer = {**source("2025-08-08","issuer"),"publisher":"Example Energy", "quarter":"Q2", "symbol":"ABC",
                  "sector_symbol":"XLE", "source_type":"company_filing",
                  "metrics":{"free_cash_flow_usd":2.2e9,"shareholder_distributions_usd":1.5e9}}
        def gather(end, *, sector_symbols, allow_network):
            self.assertEqual(sector_symbols, ["XLE"])
            return [prev, now, issuer, source("2025-09-13","future"),
                    source(END,"late",available_at="2025-09-13"), now], ["缺少個別來源"]
        result = enrich_weekly_report(self.base, db_path=self.db, source_loader=gather, focus="XLE")
        inv = result["investigation"]
        self.assertEqual(inv["new_source_ids"], ["old","new","issuer"])
        self.assertTrue(inv["gaps"])
        self.assertEqual(result["investigation_parent_id"],self.base["id"])
        charts={c["id"]:c for c in inv["charts"]}
        self.assertNotIn("blended_earnings_growth_pct",charts)
        self.assertNotIn("next_quarter_earnings_growth_pct",charts)
        self.assertEqual([p["value"] for p in charts["real-rates"]["points"]],[5,12,-7])
        self.assertEqual(charts["index-path"]["points"][-1]["value"],3)
        self.assertEqual(charts["earnings-sensitivity"]["points"][1]["value"],-14.5)
        self.assertEqual(charts["cash-distributions-ABC"]["points"][-1]["value"],7)
        for chart in charts.values():
            receipt = next(r for r in result["evidence"] if r["id"] == chart["evidence_ids"][0])
            self.assertEqual(receipt["evidence_ids"],chart["evidence_ids"][1:])
        self.assertEqual(enrich_weekly_report(result, db_path=self.db, focus="XLE")["id"],result["id"])

    def test_offline_cache_for_commentary_preserves_only_available_sources(self):
        with patch("early_winter.weekly_commentary._fed_speeches",side_effect=AssertionError), \
             patch("early_winter.weekly_commentary._lpl_week",side_effect=AssertionError):
            rows, gaps = collect_commentary(END,cache_dir=self.db.parent,allow_network=False)
        self.assertFalse(rows)
        self.assertEqual(len(gaps),2)

    def test_printed_article_contains_cjk_figures_and_clickable_originals(self):
        from early_winter.weekly_article import publish_edited_article
        from early_winter.workbench.weekly_pdf import weekly_pdf
        from pypdf import PdfReader
        article={"title":"能源研究測試","summary":"週度研究","opportunities":[], "sections":[{
            "heading":"核對能源表現","analysis":"比較回報與披露日期。","evidence_ids":["M-XLE"], "charts":[{
                "title":"本週變動","unit":"百分點","caption":"收市價比較。","evidence_ids":["M-XLE"],
                "points":[{"label":"上升","value":1.23},{"label":"下降","value":-2.34}]}]}]}
        pdf=PdfReader(io.BytesIO(weekly_pdf(publish_edited_article(self.base,article,db_path=self.db))))
        printed=" ".join(p.extract_text() for p in pdf.pages)
        self.assertIn("1.23",printed)
        self.assertIn("-2.34",printed)
        self.assertTrue(any(p.get("/Annots") for p in pdf.pages))
