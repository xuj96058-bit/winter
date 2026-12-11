"""Offline sector discovery: injected models, real immutable store, no API."""
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from early_winter.sector_opportunities import OpportunityStore, SECTORS, run_cycle

ASOF = "2022-03-01T00:00:00Z"
METHODS = {"methods": [{"id": "K1", "title": "Economic transmission", "text": "Identify demand, capacity and cash conversion; test alternatives.",
    "source_id": "method-book", "revision": 1, "content_sha256": "fixture"}],
    "temporal_basis": "current_methods", "receipt": {"test_only": True}, "not_market_evidence": True}


def source(ident="S1", *, scope="sector", entity="Industry survey", sector="industrials", **changes):
    return {"id": ident, "title": "Demand and cost survey " + ident, "text": "Orders improved across the sector, while input costs and delivery uncertainty remained elevated. " + ident,
            "url": "https://example.com/" + ident, "published_at": "2022-02-20T12:00:00Z",
            "available_at": "2022-02-21T00:00:00Z", "retrieved_at": "2026-11-13T00:00:00Z", "reconstruction": True,
            "sector": sector, "scope": scope, "entities": [entity], "provenance": "Official release reconstruction",
            "provenance_status": "official_excerpt", **changes}


def pricing():
    return {"industrials": {"id": "P1", "as_of": "2022-02-28T21:00:00Z", "proxy": "XLI",
        "price_context": {"prior_return_pct": -2, "close": 100}, "price_status": "known", "valuation_status": "unknown",
        "provenance": "Observed historical price context", "url": "https://example.com/xli"}}


def candidate(**changes):
    return {"sector": "industrials", "topic_key": "orders-capacity-transmission", "title": "Orders versus delivery capacity",
        "hypothesis": "Improved sector demand may support earnings if capacity and costs permit conversion.",
        "mechanism": "Higher orders need delivery capacity before becoming revenue and cash.", "direction": "overweight", "horizon_days": 90, "proxy": "XLI",
        "support": [{"claim": "Orders improved.", "evidence_ids": ["S1"]}],
        "counterarguments": [{"claim": "Input costs and delivery constraints may offset demand.", "evidence_ids": ["S1"], "kind": "observed"}],
        "pricing": {"assessment": "Recent price weakness does not prove cheapness; valuation remains unknown.", "source_ids": ["P1"], "valuation_status": "unknown"},
        "breadth": {"scope": "sector_data", "evidence_ids": ["S1"], "explanation": "The cited survey explicitly covers the sector, beyond a single issuer."},
        "method_applications": [{"method_id": "K1", "application": "The method changes the demand headline into a test of capacity and cash conversion using the cited orders and cost evidence.", "evidence_ids": ["S1"]}],
        "invalidation": "Reverse the thesis if subsequent orders contract or delivery/cost evidence prevents conversion.",
        "evidence_questions": [], **changes}


def output(item=None, monthly=False):
    return {"opportunities": [candidate() if item is None else item], "summary": "One conditional sector lead with explicit gaps.",
            "sector_reviews": [{"sector": s, "assessment": "needs_research", "reason": "No additional verified sector opportunity in the supplied sources.", "source_ids": []} for s in SECTORS] if monthly else []}


class SectorOpportunityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name) / "opportunities.db")
        self.addCleanup(self.store.close)
        patcher = patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []

    def model(self, result=None):
        def call(**kwargs):
            self.calls.append(deepcopy(kwargs))
            return deepcopy(result or output())
        return call

    def run_cycle(self, **changes):
        options = dict(news=[source()], as_of=ASOF, model=self.model(), method_context=METHODS,
                       store=self.store, pricing=pricing(), method_validator=lambda c: c == METHODS)
        return run_cycle(**{**options, **changes})

    def test_real_methods_before_discovery_and_sector_data_direction_without_dcf(self):
        result = self.run_cycle()
        self.assertEqual(result["status"], "completed", result)
        case = result["candidates"][0]
        self.assertEqual(case["direction"], "overweight")
        self.assertEqual(case["gate_reasons"], [])
        self.assertEqual(self.calls[0]["payload"]["methods"][0]["id"], "K1")
        self.assertTrue(self.calls[0]["payload"]["methods_are_not_event_evidence"])
        self.assertNotIn(METHODS["methods"][0]["text"], json.dumps(self.store.cycles()))
        self.assertIn("S1", case["source_hashes"])

    def test_single_issuer_kept_as_lead_and_duplicate_release_not_breadth(self):
        one = source(scope="company", entity="Company A")
        item = candidate(breadth={"scope": "multiple_issuers", "evidence_ids": ["S1"], "explanation": "Only one known issuer; broader transmission remains unverified."})
        result = self.run_cycle(news=[one], model=self.model(output(item)))
        case = result["candidates"][0]
        self.assertEqual((case["direction"], case["intended_direction"]), ("observe", "overweight"))
        duplicate = {**one, "id": "S2", "entities": ["Company B"]}
        item["breadth"]["evidence_ids"] = ["S1", "S2"]
        result = self.run_cycle(news=[one, duplicate], model=self.model(output(item)))
        self.assertIn("sector_breadth_not_established", result["candidates"][0]["gate_reasons"])

    def test_followup_sources_reach_actual_reassessment_same_cycle(self):
        first = candidate(breadth={"scope": "single_issuer", "evidence_ids": ["S1"], "explanation": "Need another issuer."},
                          evidence_questions=[{"question": "Does an independent issuer corroborate demand and capacity?", "purpose": "breadth"}])
        final = candidate(breadth={"scope": "multiple_issuers", "evidence_ids": ["S1", "S2"], "explanation": "Independent issuers corroborate the demand mechanism; costs remain a counterargument."})
        def model(**kwargs):
            self.calls.append(deepcopy(kwargs))
            return output(first if kwargs["stage"] == "discover" else final)
        def search(**kwargs):
            self.assertEqual(kwargs["sector"], "industrials")
            return [source("S2", scope="company", entity="Company B"), source("FUTURE", available_at="2022-04-01T00:00:00Z")]
        result = self.run_cycle(news=[source(scope="company", entity="Company A")], model=model, evidence_search=search)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual([c["stage"] for c in self.calls], ["discover", "reassess"])
        self.assertEqual(result["reassessment"]["added_source_ids"], ["S2"])
        actual_ids = {s["id"] for s in self.calls[-1]["payload"]["sources"]}
        self.assertIn("S2", actual_ids)
        self.assertNotIn("FUTURE", actual_ids)
        self.assertEqual(result["candidates"][0]["direction"], "overweight")

    def test_future_news_unknown_provenance_and_method_fact_citation(self):
        result = self.run_cycle(news=[source(), source("FUTURE", available_at="2022-04-01T00:00:00Z")])
        self.assertNotIn("FUTURE", json.dumps(self.calls[0]["payload"]))
        result = self.run_cycle(news=[source(provenance_status="unknown")])
        self.assertIn("support_provenance_unverified", result["candidates"][0]["gate_reasons"])
        item = candidate(support=[{"claim": "Method mistaken for event fact", "evidence_ids": ["K1"]}])
        result = self.run_cycle(as_of="2022-03-02T00:00:00Z", model=self.model(output(item)))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["code"], "unavailable_or_method_cited_as_event_fact")

    def test_replay_dedupe_unknown_failure_and_immutable_versions(self):
        first = self.run_cycle()
        self.assertTrue(self.run_cycle()["reused"])
        self.assertEqual(len(self.calls), 1)
        item = candidate(direction="underweight")
        second = self.run_cycle(as_of="2022-03-10T00:00:00Z", model=self.model(output(item)))
        case = second["candidates"][0]
        self.assertEqual((case["version"], case["previous_direction"], case["direction"]), (2, "overweight", "underweight"))
        self.assertEqual(self.store.get_case(case["case_id"], 1)["direction"], "overweight")
        with self.assertRaises(Exception):
            self.store.connection.execute("UPDATE sector_revisions SET version=99")
        earlier = self.run_cycle(as_of="2022-03-05T00:00:00Z")
        self.assertEqual(earlier["status"], "failed")
        def broken(**kwargs):
            raise RuntimeError("provider failure")
        failed = self.run_cycle(as_of="2022-04-01T00:00:00Z", model=broken)
        self.assertTrue(failed["uncertain_request"])
        self.assertTrue(self.run_cycle(as_of="2022-04-01T00:00:00Z", model=broken)["reused"])

    def test_all_sector_monthly_no_action_reviews_are_explicit(self):
        monthly = {"opportunities": [], "summary": "Monthly review with explicit missing evidence.", "sector_reviews": output(monthly=True)["sector_reviews"]}
        result = self.run_cycle(model=self.model(monthly), monthly_review=True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(self.store.monthly_report("2022-03")["complete"])
        self.assertFalse(self.store.monthly_report("2022-04")["complete"])
        failed = self.run_cycle(as_of="2022-04-01T00:00:00Z", model=self.model(output()), monthly_review=True)
        self.assertEqual(failed["errors"][0]["code"], "monthly_review_requires_all_11_sectors")

    def test_cross_sector_inference_is_allowed_but_not_source_reclassification(self):
        first = source(scope="company", entity="Customer A", sector="information_technology")
        second = source("S2", scope="company", entity="Supplier B", sector="utilities")
        item = candidate(breadth={"scope": "multiple_issuers", "evidence_ids": ["S1", "S2"], "explanation": "Independent customer demand and supplier capacity facts may transmit into industrial equipment orders; this cross-sector mechanism is inferred."})
        result = self.run_cycle(news=[first, second], model=self.model(output(item)))
        case = result["candidates"][0]
        self.assertEqual(case["direction"], "overweight")
        self.assertTrue(case["breadth_receipt"]["cross_sector_exposure_model_inferred"])
        self.assertEqual(case["source_snapshots"]["S1"]["sectors"], ["information_technology"])

    def test_reviews_require_actual_maturity_and_preserve_original_direction(self):
        case = self.run_cycle()["candidates"][0]
        review = {"status": "final", "observed_at": "2022-03-20T00:00:00Z", "matured_at": "2022-03-20T00:00:00Z",
                  "lesson": "Too early for a final outcome", "sources": [source()]}
        with self.assertRaises(ValueError):
            self.store.record_review(case["case_id"], 1, review)
        review.update(observed_at="2022-07-01T00:00:00Z", matured_at="2022-06-10T00:00:00Z", lesson="The price result did not support the original direction; cause remains unverified.")
        saved = self.store.record_review(case["case_id"], 1, review)
        self.assertEqual(saved["original_direction"], "overweight")
        self.assertEqual(self.store.record_review(case["case_id"], 1, review)["review_id"], saved["review_id"])
        self.assertEqual(len(self.store.reviews(case["case_id"])), 1)

    def test_visible_sources_are_bounded_and_excerpt_truncation_explicit(self):
        rows = [source("S" + str(i), text=("Evidence " + str(i) + " ") * 1000) for i in range(1, 41)]
        empty = {"opportunities": [], "sector_reviews": [], "summary": "Insufficient complete text; follow-up required."}
        result = self.run_cycle(news=rows, model=self.model(empty))
        self.assertEqual(result["status"], "completed")
        visible = self.calls[0]["payload"]["sources"]
        self.assertLessEqual(sum(s["kind"] != "pricing" for s in visible), 16)
        self.assertLessEqual(len(visible), 27)
        self.assertTrue(any(s["source_excerpt"] for s in visible))
        self.assertTrue(all(len(s["text"]) <= 2000 for s in visible))

    def test_missing_reconstruction_flag_and_invalid_method_receipt_stop_before_model(self):
        with self.assertRaises(ValueError):
            self.run_cycle(news=[source(reconstruction=False)])
        with self.assertRaises(ValueError):
            self.run_cycle(method_validator=lambda c: False)
        self.assertEqual(self.calls, [])

    def test_unseen_archive_source_cannot_be_cited_as_retrieved(self):
        rows = [source("S" + str(i)) for i in range(1, 40)]
        def model(**kwargs):
            shown = {r["id"] for r in kwargs["payload"]["sources"]}
            hidden = next(r["id"] for r in rows if r["id"] not in shown)
            return output(candidate(support=[{"claim": "Not actually supplied to model", "evidence_ids": [hidden]}]))
        result = self.run_cycle(news=rows, model=model)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["code"], "unavailable_or_method_cited_as_event_fact")

    def test_failed_followup_is_not_retried_and_initial_final_receipts_retained(self):
        count = []
        item = candidate(evidence_questions=[{"question": "Find independent counterevidence", "purpose": "counter"}])
        def search(**kwargs):
            count.append(kwargs)
            raise RuntimeError("unknown transport outcome")
        result = self.run_cycle(model=self.model(output(item)), evidence_search=search)
        self.assertEqual(len(count), 1)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["followups"][0]["status"], "failed")
        self.assertIn("initial_discovery", result)
        self.assertIn("final_discovery", result)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(result["reassessment"]["performed"])
        self.assertEqual(result["reassessment"]["reason"], "no_visible_source_evidence_change")

    def test_followup_reads_relevant_deeper_original_slice_not_always_first_page(self):
        long_source = source(text="Orders improved but costs rose. " + "Opening description. " * 300 +
                                  " Equipment bottleneck capacity constraints require a revised delivery schedule. " + "Ending notes. " * 100)
        item = candidate(evidence_questions=[{"question": "Find equipment bottleneck capacity constraints", "purpose": "mechanism"}])
        result = self.run_cycle(news=[long_source], model=self.model(output(item)), evidence_search=lambda **kwargs: [long_source])
        self.assertEqual(result["status"], "completed", result)
        initial = next(s for s in self.calls[0]["payload"]["sources"] if s["id"] == "S1")
        later = next(s for s in self.calls[1]["payload"]["sources"] if s["id"] == "S1")
        self.assertNotIn("bottleneck", initial["text"])
        self.assertIn("bottleneck", later["text"])
        self.assertGreater(later["excerpt_offset"], 0)
        self.assertTrue(result["reassessment"]["performed"])
        self.assertEqual(result["reassessment"]["changed_source_ids"], ["S1"])
        offset = later["excerpt_offset"]
        self.assertEqual(later["text"], long_source["text"][offset:offset + len(later["text"])])

    def test_all_eleven_price_packets_and_older_explicit_trigger_survive_news_limit(self):
        rows = [source("S" + str(i), scope="company", entity="Company " + str(i)) for i in range(1, 30)]
        rows.append(source("TRIGGER", available_at="2022-02-20T15:00:00Z", is_trigger=True))
        packets = {sector: {**pricing()["industrials"], "id": "P_" + proxy, "proxy": proxy} for sector, proxy in SECTORS.items()}
        empty = {"opportunities": [], "sector_reviews": [], "summary": "Screening receipts only."}
        result = self.run_cycle(news=rows, pricing=packets, model=self.model(empty))
        self.assertEqual(result["status"], "completed", result)
        shown = self.calls[0]["payload"]["sources"]
        self.assertEqual(sum(r["kind"] == "pricing" for r in shown), 11)
        self.assertIn("TRIGGER", {r["id"] for r in shown})

    def test_same_view_followup_skips_model_but_reapplies_admission(self):
        item = candidate(counterarguments=[{"claim": "Input costs might offset demand; no additional contrary evidence was located.", "evidence_ids": [], "kind": "hypothesis"}],
            evidence_questions=[{"question": "Find contradictory cost evidence", "purpose": "counter"}])
        result = self.run_cycle(model=self.model(output(item)), evidence_search=lambda **kwargs: [source()])
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["model_calls"], 1)
        self.assertEqual(result["followups"][0]["status"], "completed")
        self.assertEqual(result["initial_source_views"], result["final_source_views"])
        self.assertEqual(result["reassessment"], {"performed": False, "reason": "no_visible_source_evidence_change", "added_source_ids": [], "changed_source_ids": []})
        self.assertEqual(result["candidates"][0]["direction"], "overweight")
        self.assertNotIn("counterevidence_not_examined", result["candidates"][0]["gate_reasons"])

    def test_model_source_compaction_retains_full_evidence_and_known_proof(self):
        full = source(title="Long title " * 40, provenance={"kind": "official_excerpt", "capture_notes": "Complete capture audit " * 500})
        result = self.run_cycle(news=[full])
        view = next(row for row in self.calls[0]["payload"]["sources"] if row["id"] == "S1")
        self.assertEqual(view["title"], full["title"][:200])
        self.assertNotIn("provenance", view)
        self.assertNotIn("body_sha256", view)
        self.assertNotIn("excerpt_notice", view)
        self.assertEqual(view["provenance_status"], "official_excerpt")
        self.assertEqual(view["text"], full["text"])
        self.assertEqual(view["retrieved_at"], full["retrieved_at"])
        self.assertTrue(view["reconstruction"])
        saved = result["candidates"][0]["source_snapshots"]["S1"]
        self.assertEqual(saved["provenance"], full["provenance"])
        self.assertEqual(saved["title"], full["title"])
        self.assertIn("body_sha256", saved)
        self.assertEqual(result["candidates"][0]["direction"], "overweight")
        self.assertLess(len(json.dumps(view)), len(json.dumps(saved)) / 2)

    def test_prior_context_is_six_compact_cases_and_100_grouped_topics(self):
        cases = [{"case_id": "sector:" + sector + ":topic-" + str(i), "sector": sector, "topic_key": "topic-" + str(i),
                  "hypothesis": "Demand evidence. " * 100, "mechanism": "Orders convert to revenue. " * 100,
                  "invalidation": "Observe costs and cancellations. " * 100, "direction": "observe", "as_of": "2022-02-01T00:00:00Z"}
                 for i in range(101) for sector in [list(SECTORS)[i % 11]]]
        methods = deepcopy(METHODS)
        methods["methods"] = [{**METHODS["methods"][0], "id": "K" + str(i)} for i in range(1, 12)]
        empty = {"opportunities": [], "sector_reviews": [], "summary": "Context audit only."}
        with patch.object(self.store, "latest", return_value=cases):
            result = self.run_cycle(model=self.model(empty), method_context=methods, method_validator=lambda context: context == methods)
        self.assertEqual(result["status"], "completed", result)
        payload = self.calls[0]["payload"]
        self.assertEqual(len(payload["previous_hypotheses"]), 6)
        self.assertTrue(all(len(case[key]) <= 240 for case in payload["previous_hypotheses"] for key in ("hypothesis", "mechanism", "invalidation")))
        self.assertEqual(sum(len(keys) for keys in payload["topic_index"].values()), 100)
        self.assertTrue(payload["topic_index_coverage"]["truncated"])
        self.assertNotIn("case_id", json.dumps(payload["topic_index"]))
        self.assertEqual(len(payload["methods"]), 11)
        self.assertTrue(all(card["text"] == METHODS["methods"][0]["text"] for card in payload["methods"]))
        self.assertEqual(self.calls[0]["schema"]["properties"]["opportunities"]["maxItems"], 2)

    def test_three_candidates_are_rejected_by_cost_revision_schema(self):
        result = self.run_cycle(model=self.model({"opportunities": [candidate(topic_key="topic-" + str(i)) for i in range(3)], "sector_reviews": [], "summary": "Too many proposals."}))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["code"], "invalid_model_array")


if __name__ == "__main__":
    unittest.main(verbosity=2)
