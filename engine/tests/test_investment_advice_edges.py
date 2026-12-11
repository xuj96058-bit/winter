"""Adversarial v2 admission/dispatch regressions using the real local ledger."""
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT)]
import test_investment_advice as fixtures
from early_winter.sector_conditions import collect_due_reviews
from early_winter.sector_opportunities import OpportunityStore, run_cycle
from early_winter.sector_pricing import normalise_prices, record_matured_reviews
from early_winter.sector_service import dispatch_investment_inbox


class InvestmentAdviceEdgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name) / "ledger.sqlite3")
        self.addCleanup(self.store.close)
        self.calls = []
        guard = patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited"))
        guard.start()
        self.addCleanup(guard.stop)

    def model(self, result=None):
        def call(**kwargs):
            self.calls.append(deepcopy(kwargs))
            return deepcopy(fixtures.output() if result is None else result)
        return call

    def cycle(self, **changes):
        options = dict(news=[fixtures.source()], as_of=fixtures.ASOF, model=self.model(),
            method_context=fixtures.METHODS, store=self.store, research_profile="investment_v2",
            pricing=fixtures.instrument_price_context(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG),
            instrument_catalog=fixtures.CATALOG,
            observations=fixtures.price_observations(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG),
            method_validator=lambda c: c == fixtures.METHODS)
        return run_cycle(**{**options, **changes})

    def dispatch(self, **changes):
        options = dict(news_db=Path(self.temp.name) / "inbox.sqlite3", knowledge_db="unused-test.db",
            store=self.store, model=self.model(fixtures.output(monthly=True)), as_of=fixtures.ASOF,
            pricing=fixtures.instrument_price_context(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG),
            instrument_catalog=fixtures.CATALOG, research_archive=Path(self.temp.name) / "reports")
        with patch("early_winter.sector_knowledge.build_method_context", return_value=fixtures.METHODS), \
                patch("early_winter.sector_knowledge.validate_method_context", return_value=True):
            return dispatch_investment_inbox(**{**options, **changes})

    def test_narrow_theme_evidence_cannot_authorize_broad_sector_entry(self):
        result = self.cycle(news=[fixtures.source(scope="theme", theme="robotics")])
        self.assertEqual(result["status"], "completed", result)
        recommendation = result["candidates"][0]
        self.assertEqual(recommendation["investment_view"], "bullish")
        self.assertEqual(recommendation["action"], "wait")
        self.assertIn("exposure_evidence_incomplete", recommendation["gate_reasons"])

    def test_two_issuers_in_another_sector_do_not_establish_target_breadth(self):
        rows = [fixtures.source("S1", scope="company", entity="Energy A", sector="energy", url="https://a.example/report"),
                fixtures.source("S2", scope="company", entity="Energy B", sector="energy", url="https://b.example/report")]
        item = fixtures.candidate(breadth={"scope":"multiple_issuers", "evidence_ids":["S1", "S2"],
                                           "explanation":"Two energy issuers cannot establish industrial breadth."})
        result = self.cycle(news=rows, model=self.model(fixtures.output(item)))
        self.assertEqual(result["candidates"][0]["action"], "wait")
        self.assertIn("exposure_evidence_incomplete", result["candidates"][0]["gate_reasons"])

    def test_two_independent_target_sector_issuers_can_establish_breadth(self):
        rows = [fixtures.source("S1", scope="company", entity="Industrial A", url="https://a.example/report"),
                fixtures.source("S2", scope="company", entity="Industrial B", url="https://b.example/report")]
        item = fixtures.candidate(breadth={"scope":"multiple_issuers", "evidence_ids":["S1", "S2"],
                                           "explanation":"Two independently reported industrial issuers."})
        result = self.cycle(news=rows, model=self.model(fixtures.output(item)))
        self.assertEqual(result["candidates"][0]["action"], "enter_probe", result)

    def test_matched_theme_evidence_and_vehicle_can_authorize_entry(self):
        catalog = [{**fixtures.CATALOG[0], "symbol":"TST", "name":"Synthetic theme vehicle",
                    "scope":"theme", "theme":"robotics"}]
        series = {"TST":fixtures.prices()["XLI"]}
        item = fixtures.candidate(scope="theme", theme="robotics", proxy="TST",
            pricing={**fixtures.candidate()["pricing"], "source_ids":["P-TST-2022-02-28"]})
        result = self.cycle(news=[fixtures.source(scope="theme", theme="robotics")], instrument_catalog=catalog,
            pricing=fixtures.instrument_price_context(series, fixtures.ASOF, catalog),
            observations=fixtures.price_observations(series, fixtures.ASOF, catalog), model=self.model(fixtures.output(item)))
        self.assertEqual(result["candidates"][0]["action"], "enter_probe", result)
        self.assertEqual(result["candidates"][0]["gate_reasons"], [])

    def test_invalid_provider_rows_do_not_abort_valid_research_or_emit_nan(self):
        valid = fixtures.price_observations(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG)
        bad = {"source_id":"S1", "metric":"orders", "subject":"industrials", "value":float("nan"),
               "unit":"index", "as_of":"2022-02-22T00:00:00Z", "available_at":"2022-02-22T00:00:00Z"}
        result = self.cycle(observations=[*valid, bad, {**bad, "as_of":"not-a-date"},
                                          {**bad, "source_id":"NONEXISTENT"}, None])
        self.assertEqual(result["status"], "completed", result)
        json.dumps(self.calls[0]["payload"], allow_nan=False)
        observed = self.calls[0]["payload"]["observations"]
        self.assertFalse(any(o["source_id"] == "NONEXISTENT" or o["as_of"] == "not-a-date" for o in observed))

    def test_newest_invalid_close_cannot_fall_back_to_older_good_price(self):
        invalid_source = fixtures.source("BAD-CLOSE", kind="pricing", available_at="2022-02-28T23:30:00Z")
        observations = fixtures.price_observations(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG)
        observations.append({"source_id":"BAD-CLOSE", "metric":"close", "subject":"XLI", "value":None,
            "unit":"USD", "as_of":"2022-02-28T23:30:00Z", "available_at":"2022-02-28T23:30:00Z"})
        item = fixtures.candidate(pricing={**fixtures.candidate()["pricing"],
                                          "source_ids":["P-XLI-2022-02-28", "BAD-CLOSE"]})
        result = self.cycle(news=[fixtures.source(), invalid_source], observations=observations,
                            model=self.model(fixtures.output(item)))
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["candidates"][0]["action"], "wait")
        self.assertIn("current_instrument_price_missing", result["candidates"][0]["gate_reasons"])

    def test_same_timestamp_conflicting_closes_do_not_authorize_entry(self):
        contradictory = fixtures.source("OTHER-CLOSE", kind="pricing", available_at="2022-02-28T23:00:00Z")
        observations = fixtures.price_observations(fixtures.prices(), fixtures.ASOF, fixtures.CATALOG)
        observations.append({**observations[0], "source_id":"OTHER-CLOSE", "value":101})
        result = self.cycle(news=[fixtures.source(), contradictory], observations=observations)
        self.assertEqual(result["candidates"][0]["action"], "wait")

    def test_due_trigger_evidence_survives_source_window_pressure(self):
        entry = fixtures.condition(metric="orders_index", subject="industrial-survey", comparator="gte", threshold=52,
                                   unit="index")
        first = self.cycle(model=self.model(fixtures.output(fixtures.candidate(conditions=[entry]))))
        case = first["candidates"][0]
        later = "2022-03-03T00:00:00Z"
        trigger = fixtures.source("TRIGGER", available_at="2022-03-02T15:00:00Z")
        observation = {"source_id":"TRIGGER", "metric":"orders_index", "subject":"industrial-survey", "value":53,
                       "unit":"index", "as_of":"2022-03-02T12:00:00Z", "available_at":"2022-03-02T15:00:00Z"}
        due = collect_due_reviews(self.store, [observation], later, {"TRIGGER"})
        due[0].update(sector=case["sector"], topic_key=case["topic_key"])
        rows = [fixtures.source(), trigger, *[fixtures.source("FILLER-" + str(i),
                 available_at="2022-03-02T20:00:00Z") for i in range(40)]]
        obs = [observation, *fixtures.price_observations(fixtures.prices(), later, fixtures.CATALOG)]
        result = self.cycle(news=rows, as_of=later, observations=obs, due_reviews=due,
            model=self.model(fixtures.output(fixtures.candidate(conditions=[entry], review_at="2022-03-10T00:00:00Z"))))
        self.assertEqual(result["status"], "completed", result)
        payload = self.calls[-1]["payload"]
        visible = {s["id"] for s in payload["sources"]}
        self.assertIn("TRIGGER", visible)
        self.assertLessEqual(len(visible), 36)
        self.assertTrue(all(o["source_id"] in visible for o in payload["observations"]))
        self.assertEqual(result["candidates"][0]["action"], "enter_probe")

    def test_future_due_receipt_cannot_put_later_evidence_in_model_context(self):
        future = {"case_id":"sector:industrials:orders-cash-conversion", "sector":"industrials",
            "topic_key":"orders-cash-conversion", "as_of":"2022-04-01T00:00:00Z",
            "checked_at":"2022-04-01T00:00:00Z", "source_ids":["FUTURE"],
            "trigger_evidence":[{"source_id":"FUTURE", "metric":"announcement", "subject":"industrial-survey",
                "value":"NEVER_SHOW_FUTURE", "unit":"status", "as_of":"2022-04-01T00:00:00Z",
                "available_at":"2022-04-01T00:00:00Z"}]}
        try:
            self.cycle(due_reviews=[future])
        except ValueError:
            pass  # Rejecting this invalid direct-call input before model submission is valid.
        self.assertNotIn("NEVER_SHOW_FUTURE", json.dumps(self.calls))

    def test_observation_cannot_predate_its_source_availability(self):
        source = fixtures.source("LATE", available_at="2022-02-28T23:30:00Z")
        early = {"source_id":"LATE", "metric":"orders_index", "subject":"industrial-survey", "value":99,
                 "unit":"index", "as_of":"2022-02-22T00:00:00Z", "available_at":"2022-02-22T00:00:00Z"}
        self.cycle(news=[fixtures.source(), source], observations=[early])
        self.assertFalse(any(o["source_id"] == "LATE" for o in self.calls[0]["payload"]["observations"]))

    def test_current_due_receipt_cannot_hide_future_nested_observation(self):
        nested = {"source_id":"FUTURE", "metric":"announcement", "subject":"industrial-survey",
                  "value":"NEVER_SHOW_FUTURE", "unit":"status", "as_of":"2022-04-01T00:00:00Z",
                  "available_at":"2022-04-01T00:00:00Z"}
        due = {"case_id":"sector:industrials:orders-cash-conversion", "sector":"industrials",
               "topic_key":"orders-cash-conversion", "as_of":fixtures.ASOF, "checked_at":fixtures.ASOF,
               "source_ids":["FUTURE"], "condition_results":[{"condition_id":"event", "status":"unknown",
                   "conflicting_observations":[nested]}]}
        with self.assertRaisesRegex(ValueError, "future_due_review_evidence"):
            self.cycle(due_reviews=[due])
        self.assertEqual(self.calls, [])

    def test_close_cannot_be_available_before_its_observation_time(self):
        price_source = fixtures.source("EARLY-CLOSE", kind="pricing", available_at="2022-02-28T23:00:00Z")
        observation = {"source_id":"EARLY-CLOSE", "metric":"close", "subject":"XLI", "value":99,
            "unit":"USD", "as_of":"2022-02-28T23:30:00Z", "available_at":"2022-02-28T23:00:00Z"}
        item = fixtures.candidate(pricing={**fixtures.candidate()["pricing"], "source_ids":["EARLY-CLOSE"]})
        result = self.cycle(news=[fixtures.source(), price_source], observations=[observation],
                            model=self.model(fixtures.output(item)))
        self.assertEqual(result["candidates"][0]["action"], "wait")

    def test_monthly_review_requires_coverage_instead_of_silent_repeat_work(self):
        result = self.cycle(monthly_review=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"], [{"code":"monthly_review_requires_eleven_distinct_sectors"}])
        with self.assertRaisesRegex(RuntimeError, "Unresolved investment cycle"):
            self.dispatch(as_of="2022-03-02T00:00:00Z", pricing={})
        self.assertEqual(len(self.calls), 1)

    def test_eleven_duplicate_sector_reviews_are_not_complete_coverage(self):
        result_output = fixtures.output(monthly=True)
        result_output["sector_reviews"][-1] = deepcopy(result_output["sector_reviews"][0])
        result = self.cycle(monthly_review=True, model=self.model(result_output))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"], [{"code":"monthly_review_requires_eleven_distinct_sectors"}])

    def test_failed_revision_persistence_is_not_recorded_as_completed(self):
        first = self.cycle(as_of="2022-03-03T00:00:00Z")
        case_id = first["candidates"][0]["case_id"]
        failed = self.cycle(as_of=fixtures.ASOF)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["errors"], [{"code":"revision_clock_cannot_move_backwards"}])
        self.assertEqual(len(self.store.history(case_id)), 1)

    def test_conflicting_inbox_ids_are_rejected_before_deduplication(self):
        (Path(self.temp.name) / "inbox.sqlite3").touch()
        with patch("early_winter.sector_service.read_news_inbox", return_value=[fixtures.source(),
                    fixtures.source(text="Different financial facts under the same immutable source ID.")]):
            with self.assertRaisesRegex(ValueError, "conflicting_duplicate_source_id"):
                self.dispatch()
        self.assertEqual(self.calls, [])

    def test_frozen_cited_source_cannot_be_replaced_under_same_id(self):
        self.cycle()
        (Path(self.temp.name) / "inbox.sqlite3").touch()
        changed = fixtures.source(text="Opposite financial facts under the already-frozen source ID.")
        with patch("early_winter.sector_service.read_news_inbox", return_value=[changed]):
            with self.assertRaisesRegex(ValueError, "conflicting.*source"):
                self.dispatch(as_of="2022-03-02T00:00:00Z")
        self.assertEqual(len(self.calls), 1)

    def test_identical_frozen_source_is_safe_to_reuse(self):
        self.cycle(model=self.model(fixtures.output(monthly=True)))
        (Path(self.temp.name) / "inbox.sqlite3").touch()
        with patch("early_winter.sector_service.read_news_inbox", return_value=[fixtures.source()]):
            result = self.dispatch(as_of="2022-03-02T00:00:00Z")
        self.assertEqual(result["status"], "no_new_evidence")
        self.assertEqual(len(self.calls), 1)

    def test_future_postmortem_is_not_visible_in_earlier_research(self):
        first = self.cycle()
        series = normalise_prices({"XLI":[{"date":"2022-03-02", "close":100}, {"date":"2022-06-01", "close":90}],
                                   "SPY":[{"date":"2022-03-02", "close":100}, {"date":"2022-06-01", "close":105}]})
        self.assertEqual(record_matured_reviews(self.store, series, as_of="2022-06-02T00:00:00Z"), 1)
        self.assertEqual(len(self.store.reviews(first["candidates"][0]["case_id"])), 1)
        result = self.cycle(as_of="2022-03-02T00:00:00Z")
        self.assertEqual(result["status"], "completed", result)
        payload = self.calls[-1]["payload"]
        self.assertEqual(payload["recent_outcomes"], [])
        self.assertNotIn("trade-postmortem", {s["id"] for s in payload["skill_instructions"]["skills"]})
        self.assertNotIn("2022-06-02", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
