"""Offline data-adapter tests: cutoffs, provenance, real PDF text and no network."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from early_winter import investment_data as data
from early_winter.sector_opportunities import _sources

ASOF = "2026-11-15T07:00:00+00:00"
PAST = "2025-01-01T00:00:00+00:00"
CATALOG = [{"symbol": "SMH", "name": "Semiconductor ETF fixture",
    "sector": "information_technology", "scope": "theme", "theme": "semiconductors",
    "source_url": "https://example.com/issuer", "verified_at": PAST, "available_at": PAST,
    "exposure_description": "Explicit offline test catalogue; semiconductor theme", "currency": "USD"}]
SERIES = {"SMH": [
    {"date": "2026-09-14", "close": 100, "adjclose": 98},
    {"date": "2026-11-13", "close": 110, "adjclose": 108},
    {"date": "2026-11-16", "close": 500, "adjclose": 490}]}


def snapshot():
    result = {"status": "available", "symbol": "SMH", "provider": "fixture",
        "as_of": ASOF, "available_at": ASOF, "captured_at": ASOF,
        "tables": {"eps_trend": {"0q": {"current": 3, "30daysAgo": 2}}},
        "historical_snapshot": False,
        "notice": "Current snapshot, not archived point-in-time consensus."}
    result["snapshot_sha256"] = data._hash(result)
    return result


class InvestmentDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited"))
        network.start()
        self.addCleanup(network.stop)

    def test_bundled_catalogue_is_dated_and_themes_are_not_broad_sectors(self):
        self.assertEqual(data.eligible_instruments("2022-01-01T00:00:00Z"), [])
        rows = data.eligible_instruments(ASOF)
        self.assertEqual(len(rows), 15)
        themes = {r["symbol"]: r for r in rows if r["scope"] == "theme"}
        self.assertEqual(set(themes), {"SMH", "SOXX", "BOTZ", "ROBO"})
        self.assertTrue(themes["BOTZ"]["cross_sector"])
        self.assertIn("Multi-sector", themes["ROBO"]["exposure_description"])
        self.assertEqual(themes["SMH"]["theme"], "semiconductors")

    def test_catalogue_cutoff_is_inclusive_and_never_backdates_verification(self):
        self.assertEqual(len(data.eligible_instruments(PAST, CATALOG)), 1)
        self.assertEqual(data.eligible_instruments("2024-12-31T23:59:59Z", CATALOG), [])
        invalid = deepcopy(CATALOG)
        invalid[0]["available_at"] = "2024-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "predate_verification"):
            data.eligible_instruments(ASOF, invalid)
        with self.assertRaisesRegex(ValueError, "duplicate_instrument"):
            data.eligible_instruments(ASOF, CATALOG + CATALOG)

    def test_eligible_catalogue_can_be_reused_without_changing_provenance_hash(self):
        filtered = data.eligible_instruments(ASOF, CATALOG)
        self.assertEqual(filtered, data.eligible_instruments(ASOF, filtered))

    def test_price_packet_preserves_theme_and_split_adjusted_close(self):
        packet = data.instrument_price_context(SERIES, ASOF, CATALOG)["SMH"]
        self.assertEqual(packet["scope"], "theme")
        self.assertEqual(packet["proxy"], "SMH")
        self.assertEqual(packet["price_context"]["close"], 110)
        self.assertEqual(packet["price_context"]["prior_calendar_day_price_returns_pct"]["30"], 10)
        self.assertEqual(packet["valuation_status"], "unknown")
        self.assertIn("split-adjusted", packet["price_context"]["basis"])
        self.assertEqual(packet["source_ids"], ["P-SMH-2026-11-13"])

    def test_future_prices_do_not_change_packet_or_hash(self):
        visible = {"SMH": SERIES["SMH"][:2]}
        self.assertEqual(data.instrument_price_context(visible, ASOF, CATALOG),
                         data.instrument_price_context(SERIES, ASOF, CATALOG))
        self.assertEqual(data.instrument_price_context(SERIES, "2026-11-13T20:59:59Z", CATALOG)["SMH"]["price_context"]["close"], 100)

    def test_price_rows_are_valid_research_sources_and_condition_observations(self):
        packets = data.instrument_price_context(SERIES, ASOF, CATALOG)
        source_rows = data.pricing_source_rows(packets, ASOF)
        normalized, excluded = _sources(source_rows, ASOF)
        self.assertFalse(excluded)
        self.assertEqual(normalized["P-SMH-2026-11-13"]["entities"], ["SMH"])
        observations = data.price_observations(SERIES, ASOF, CATALOG)
        self.assertEqual(observations, [{"metric": "close", "subject": "SMH", "value": 110,
            "unit": "USD", "as_of": "2026-11-13T21:00:00+00:00", "available_at": "2026-11-13T21:00:00+00:00",
            "source_id": "P-SMH-2026-11-13"}])
        packets["SMH"]["proxy"] = "XLK"
        with self.assertRaisesRegex(ValueError, "proxy_mismatch"):
            data.pricing_source_rows(packets, ASOF)

    def test_price_capture_provenance_is_visible_as_reconstruction(self):
        series = {"SMH": [{**SERIES["SMH"][1], "provider": "Yahoo Finance",
            "captured_at": "2026-11-15T08:00:00Z", "source_url": "https://query1.finance.yahoo.com/v8/finance/chart/SMH"}]}
        packets = data.instrument_price_context(series, ASOF, CATALOG)
        sources, excluded = _sources(data.pricing_source_rows(packets, ASOF), ASOF)
        row = sources["P-SMH-2026-11-13"]
        self.assertTrue(row["reconstruction"])
        self.assertEqual(row["retrieved_at"], "2026-11-15T08:00:00Z")
        self.assertEqual(row["provenance"]["provider"], "Yahoo Finance")

    def test_missing_estimate_dependency_is_explicit_without_network(self):
        with patch.object(data.importlib.util, "find_spec", return_value=None):
            status = data.fetch_estimate_snapshot("SMH")
        self.assertEqual(status["status"], "provider_unavailable")
        self.assertIsNone(data.estimate_snapshot_source(status, ASOF))

    def test_current_estimates_never_become_historical_consensus(self):
        current = snapshot()
        self.assertIsNone(data.estimate_snapshot_source(current, "2026-11-14T23:59:59Z"))
        row = data.estimate_snapshot_source(current, ASOF, sector="information_technology")
        self.assertEqual(row["available_at"], ASOF)
        self.assertIn("not archived", row["text"])
        altered = deepcopy(current)
        del altered["snapshot_sha256"]
        altered["available_at"] = "2026-11-14T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "backdated"):
            data.estimate_snapshot_source(altered, ASOF)
        altered = deepcopy(current)
        altered["tables"]["eps_trend"]["0q"]["current"] = 999
        with self.assertRaisesRegex(ValueError, "tampered"):
            data.estimate_snapshot_source(altered, ASOF)

    def test_cached_estimate_snapshot_is_read_through_archive(self):
        cache = self.base / "estimates.json"
        cache.write_text(json.dumps(snapshot()), encoding="utf-8")
        self.assertEqual(data.load_research_archive(cache, "2026-11-14T23:59:59Z"), [])
        rows = data.load_research_archive(cache, ASOF)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "estimates")
        normalized, excluded = _sources(rows, ASOF)
        self.assertEqual(len(normalized), 1)
        self.assertFalse(excluded)

    def test_report_quotes_exact_text_and_cannot_backdate_acquisition(self):
        report = self.base / "report.md"
        text = "# Broker original excerpt\n  Demand is conditional.\n" + "A" * 12000
        report.write_bytes(text.encode("utf-8"))
        with patch.object(data, "_now", return_value=datetime.fromisoformat(ASOF)):
            receipt = data.import_research_report(report, self.base / "archive", published_at=PAST,
                source_url="https://example.com/report", sectors=["information_technology"], entities=["SMH"])
        self.assertEqual("".join(r["text"] for r in receipt["sources"]), text)
        self.assertEqual(receipt["sources"][1]["provenance"]["character_offset"], 12000)
        self.assertEqual(receipt["sources"][0]["available_at"], ASOF)
        self.assertFalse(receipt["sources"][0]["provenance"]["financial_claims_verified"])
        self.assertEqual(data.load_research_archive(receipt["archive_path"], "2026-11-14T23:59:59Z"), [])
        self.assertEqual(len(data.load_research_archive(receipt["archive_path"], ASOF)), 2)

    def test_report_reimports_are_versioned_and_same_origin(self):
        report = self.base / "report.txt"
        report.write_text("Original quoted evidence.", encoding="utf-8")
        receipts = []
        for instant in (ASOF, "2026-11-15T07:00:01+00:00"):
            with patch.object(data, "_now", return_value=datetime.fromisoformat(instant)):
                receipts.append(data.import_research_report(report, self.base / "archive", published_at=PAST))
        self.assertNotEqual(receipts[0]["sources"][0]["id"], receipts[1]["sources"][0]["id"])
        self.assertEqual(receipts[0]["sources"][0]["origin_id"], receipts[1]["sources"][0]["origin_id"])
        self.assertEqual(len(data.load_research_archive(self.base / "archive", "2026-11-15T08:00:00Z")), 2)

    def test_report_integrity_rejects_changed_quote(self):
        report = self.base / "report.txt"
        report.write_text("Actual original.", encoding="utf-8")
        with patch.object(data, "_now", return_value=datetime.fromisoformat(ASOF)):
            receipt = data.import_research_report(report, self.base / "archive", published_at=PAST)
        archive = Path(receipt["archive_path"])
        altered = json.loads(archive.read_text(encoding="utf-8"))
        altered["sources"][0]["text"] = "Manufactured better evidence."
        archive.write_text(json.dumps(altered), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tampered"):
            data.load_research_archive(archive, ASOF)

    def test_pdf_extraction_records_real_page_locators_and_empty_pages(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        writer = PdfWriter()
        page = writer.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):
            DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 72 720 Td (Original report page one.) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.add_blank_page(width=600, height=800)
        report = self.base / "report.pdf"
        with report.open("wb") as output:
            writer.write(output)
        with patch.object(data, "_now", return_value=datetime.fromisoformat(ASOF)):
            receipt = data.import_research_report(report, self.base / "archive", published_at=PAST)
        self.assertEqual(receipt["pages"], 2)
        self.assertEqual(receipt["empty_pages"], [2])
        self.assertIn("Original report page one.", receipt["sources"][0]["text"])
        self.assertEqual(receipt["sources"][0]["provenance"]["page"], 1)
        self.assertEqual(receipt["sources"][0]["provenance"]["extraction"], "pypdf_text_no_ocr")
        self.assertIn("OCR", receipt["notice"])

    def test_import_rejects_future_publication_and_executable_files(self):
        report = self.base / "report.txt"
        report.write_text("Not yet published.", encoding="utf-8")
        with patch.object(data, "_now", return_value=datetime.fromisoformat(ASOF)):
            with self.assertRaisesRegex(ValueError, "invalid_report_dates"):
                data.import_research_report(report, self.base / "archive", published_at="2027-01-01T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "unsupported_report_format"):
            data.import_research_report(self.base / "malicious.py", self.base / "archive", published_at=PAST)


if __name__ == "__main__":
    unittest.main()
