"""Quoted exposure inference on raw-style, unclassified live news."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from early_winter.research_engine import _source_families
from early_winter.sector_opportunities import _sources
from early_winter.sector_exposure import assess_exposure, exposure_schema


ASOF = "2022-03-01T00:00:00Z"


def raw_news(ident="A", entity="AERO", text=None, **changes):
    return {"id":ident, "title":"Orders update", "text":text or (entity + " reports new orders and capacity investment for industrial automation."),
        "url":"https://" + ident.lower() + ".example/news", "published_at":"2022-02-28T10:00:00Z",
        "available_at":"2022-02-28T12:00:00Z", "captured_at":"2022-02-28T12:00:00Z",
        "sector":"unclassified", "entities":[entity], "scope":"company", "kind":"news",
        "provenance_status":"attributed_summary", "provenance":{"kind":"live_inbox"}, **changes}


def target(ids, coverage=(), **changes):
    return {"sector":"industrials", "scope":"sector", "theme":"industrials",
            "breadth":{"evidence_ids":list(ids), "coverage":list(coverage)}, **changes}


def claim(row, **changes):
    return {"source_id":row["id"], "quote":row["text"], "scope":"company", "sector":"industrials",
            "theme":"", "entity":row["entities"][0] if row["entities"] else "",
            "relationship":"direct", **changes}


def assess(item, rows):
    normalized, _ = _sources(rows, ASOF)
    original = deepcopy(normalized)
    result = assess_exposure(item, normalized, _source_families(list(normalized.values())))
    if normalized != original:
        raise AssertionError("Exposure assessment mutated source snapshots")
    return result


class SectorExposureTests(unittest.TestCase):
    def test_unclassified_live_style_sources_do_not_get_unearned_breadth(self):
        rows = [raw_news(), raw_news("B", "FACTORY")]
        result = assess(target(["A", "B"]), rows)
        self.assertFalse(result["established"])
        self.assertEqual(result["basis"], "insufficient_exposure_evidence")

    def test_quoted_direct_inference_can_classify_unclassified_issuers(self):
        rows = [raw_news(), raw_news("B", "FACTORY")]
        result = assess(target(["A", "B"], [claim(row) for row in rows]), rows)
        self.assertTrue(result["established"])
        self.assertTrue(result["inferred"])
        self.assertEqual(result["basis"], "quoted_independent_issuers")
        self.assertEqual(result["direct_entity_count"], 2)
        self.assertTrue(all(r["quote_verified"] and not r["semantics_verified"] for r in result["receipts"]))

    def test_unknown_scope_broad_quote_can_establish_a_sector_inference(self):
        row = raw_news(entity="", entities=[], scope="unknown",
                       text="The industrial sector survey reports rising new orders across all participating manufacturers.")
        result = assess(target(["A"], [claim(row, scope="sector", entity="")]), [row])
        self.assertTrue(result["established"])
        self.assertEqual(result["basis"], "quoted_direct_coverage")
        self.assertEqual(result["receipts"][0]["source_scope"], "unknown")

    def test_single_issuer_quote_does_not_establish_sector_exposure(self):
        row = raw_news()
        result = assess(target(["A"], [claim(row)]), [row])
        self.assertFalse(result["established"])

    def test_two_articles_from_same_origin_are_not_independent(self):
        rows = [raw_news(origin_id="original-report"), raw_news("B", "FACTORY", origin_id="original-report")]
        result = assess(target(["A", "B"], [claim(row) for row in rows]), rows)
        self.assertFalse(result["established"])

    def test_cross_sector_transmission_requires_two_quoted_entities(self):
        rows = [raw_news(sector="information_technology"), raw_news("B", "FACTORY", sector="consumer_discretionary")]
        coverage = [claim(row, relationship="cross_sector_transmission") for row in rows]
        result = assess(target(["A", "B"], coverage), rows)
        self.assertTrue(result["established"])
        self.assertEqual(result["basis"], "quoted_cross_sector_transmission")
        self.assertTrue(result["inferred"])
        self.assertEqual(result["cross_sector_entity_count"], 2)
        self.assertEqual(result["cross_sector_family_count"], 2)
        self.assertEqual(result["receipts"][0]["source_sectors"], ["information_technology"])

    def test_single_cross_sector_issuer_cannot_establish_transmission(self):
        row = raw_news(sector="information_technology")
        result = assess(target(["A"], [claim(row, relationship="cross_sector_transmission")]), [row])
        self.assertFalse(result["established"])

    def test_two_aliases_of_one_supplied_ticker_are_one_entity(self):
        rows = [raw_news(entity="AAPL", sector="information_technology",
                        text="Apple invests in additional production capacity for automation equipment."),
                raw_news("B", "AAPL", sector="information_technology",
                         text="AAPL confirms an automation investment in its production facilities.")]
        coverage = [claim(rows[0], entity="Apple", relationship="cross_sector_transmission"),
                    claim(rows[1], relationship="cross_sector_transmission")]
        result = assess(target(["A", "B"], coverage), rows)
        self.assertFalse(result["established"])
        self.assertEqual(result["cross_sector_entity_count"], 1)

    def test_fabricated_quote_and_uncited_source_are_rejected(self):
        row = raw_news()
        with self.assertRaisesRegex(ValueError, "exposure_quote_not_in_visible_source"):
            assess(target(["A"], [claim(row, quote="An invented sector-wide earnings acceleration forecast.")]), [row])
        with self.assertRaisesRegex(ValueError, "exposure_source_not_cited"):
            assess(target([], [claim(row)]), [row])
        with self.assertRaisesRegex(ValueError, "exposure_source_unavailable"):
            assess(target(["UNKNOWN"]), [row])

    def test_quote_cannot_override_explicit_company_scope(self):
        row = raw_news()
        with self.assertRaisesRegex(ValueError, "exposure_scope_metadata_conflict"):
            assess(target(["A"], [claim(row, scope="sector", entity="")]), [row])

    def test_direct_quote_cannot_override_explicit_sector(self):
        row = raw_news(sector="energy")
        with self.assertRaisesRegex(ValueError, "exposure_sector_metadata_conflict"):
            assess(target(["A"], [claim(row)]), [row])

    def test_known_theme_cannot_be_relabelled(self):
        row = raw_news(scope="theme", entities=[], sector="industrials", theme="robotics")
        with self.assertRaisesRegex(ValueError, "exposure_theme_metadata_conflict"):
            assess(target(["A"], [claim(row, scope="theme", theme="aviation", entity="")],
                          scope="theme", theme="aviation"), [row])

    def test_correct_source_theme_does_not_support_a_different_target_theme(self):
        row = raw_news(scope="theme", entities=[], sector="industrials", theme="robotics")
        result = assess(target(["A"], [claim(row, scope="theme", theme="robotics", entity="")],
                               scope="theme", theme="aviation"), [row])
        self.assertFalse(result["established"])

    def test_matching_theme_quote_can_establish_exposure(self):
        row = raw_news(scope="unknown", entities=[], text="Robotics equipment producers report an increase in orders for industrial automation.")
        result = assess(target(["A"], [claim(row, scope="theme", theme="robotics", entity="")],
                               scope="theme", theme="robotics"), [row])
        self.assertTrue(result["established"])

    def test_existing_broad_metadata_is_preserved(self):
        row = raw_news(scope="sector", sector="industrials")
        result = assess(target(["A"]), [row])
        self.assertTrue(result["established"])
        self.assertFalse(result["inferred"])
        self.assertEqual(result["basis"], "provided_sector_or_theme_metadata")

    def test_unattributed_or_price_evidence_cannot_become_business_breadth(self):
        for changes in ({"provenance_status":"unknown"}, {"kind":"pricing"}):
            with self.subTest(changes=changes):
                row = raw_news(scope="sector", sector="industrials", **changes)
                self.assertFalse(assess(target(["A"]), [row])["established"])
                with self.assertRaisesRegex(ValueError, "exposure_requires_business_evidence"):
                    assess(target(["A"], [claim(row, scope="sector", entity="")]), [row])

    def test_entity_label_must_come_from_the_visible_evidence(self):
        row = raw_news(scope="unknown", entities=[])
        with self.assertRaisesRegex(ValueError, "exposure_entity_not_in_evidence"):
            assess(target(["A"], [claim(row, entity="INVENTED COMPANY")]), [row])

    def test_requested_yahoo_ticker_is_not_proof_of_article_entity(self):
        row=raw_news(entity="AAPL",scope="unknown",entities_basis="queried_symbol_not_verified_article_mentions",
            text="A manufacturer reports stronger demand for industrial automation equipment.")
        with self.assertRaisesRegex(ValueError,"exposure_entity_not_in_evidence"):
            assess(target(["A"],[claim(row)]),[row])
        row["entities"]=["NEE"]
        row["text"]="Industrial automation needs more manufacturing capacity this year."
        with self.assertRaisesRegex(ValueError,"exposure_entity_not_in_evidence"):
            assess(target(["A"],[claim(row)]),[row])

    def test_actual_quoted_entities_work_despite_unverified_feed_labels(self):
        rows=[raw_news(entity="AAPL",scope="unknown",entities_basis="queried_symbol_only",
            text="Alpha Manufacturing increases automation capacity after stronger orders."),
            raw_news("B","AAPL",scope="unknown",entities_basis="queried_symbol_only",
            text="Beta Robotics reports rising industrial automation demand from its customers.")]
        coverage=[claim(rows[0],entity="Alpha Manufacturing"),claim(rows[1],entity="Beta Robotics")]
        result=assess(target(["A","B"],coverage),rows)
        self.assertTrue(result["established"])
        self.assertEqual(result["direct_entity_count"],2)

    def test_feed_only_labels_cannot_bypass_quotes_through_company_metadata(self):
        rows=[raw_news(sector="industrials",entities_basis="queried_symbol_only"),
              raw_news("B","FACTORY",sector="industrials",entities_basis="queried_symbol_only")]
        self.assertFalse(assess(target(["A","B"]),rows)["established"])

    def test_raw_and_legacy_yahoo_entity_basis_survives_source_normalization(self):
        for provenance in ({"kind":"attributed_summary","entities_basis":"queried_symbol_only"},
            {"kind":"attributed_summary","provider":"yahoo","acquisition":"live_news_broker"},
            {"kind":"attributed_summary","upstream":{"entities_basis":"queried_symbol_only"}}):
            with self.subTest(provenance=provenance):
                row=raw_news(entity="AAPL",scope="unknown",provenance=provenance,
                    text="An unrelated issuer increases automation capacity after stronger orders.")
                normalized,_=_sources([row],ASOF)
                self.assertIn("entities_basis",normalized["A"])
                with self.assertRaisesRegex(ValueError,"exposure_entity_not_in_evidence"):
                    assess(target(["A"],[claim(row)]),[row])

    def test_schema_has_no_free_form_unchecked_fields(self):
        row = raw_news()
        with self.assertRaisesRegex(ValueError, "invalid_exposure_claim"):
            assess(target(["A"], [{**claim(row), "confidence":100}]), [row])
        self.assertFalse(exposure_schema()["additionalProperties"])


if __name__ == "__main__":
    unittest.main()
