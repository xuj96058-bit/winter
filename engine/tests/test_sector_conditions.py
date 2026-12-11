"""Behavioral tests for evidence conditions, pending review and observe outcomes."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from early_winter.sector_conditions import (condition_schema, validate_conditions, evaluate_conditions,
    collect_due_reviews, condition_history, evaluate_condition_groups)
from early_winter.sector_opportunities import OpportunityStore
from early_winter.sector_pricing import normalise_prices, evaluate_case, record_matured_reviews


def condition(**changes):
    return {"id": "orders-confirm", "role": "entry", "kind": "threshold",
        "metric": "orders_index", "subject": "industrial-survey", "comparator": "gte",
        "threshold": 52.0, "expected": None, "unit": "index",
        "expires_at": "2022-03-31T00:00:00Z", "max_age_days": 7,
        "description": "Sector orders index is at least 52", "on_trigger": "enter_probe", **changes}


def observation(**changes):
    return {"metric": "orders_index", "subject": "industrial-survey", "value": 53,
        "unit": "index", "as_of": "2022-03-02T12:00:00Z",
        "available_at": "2022-03-03T00:00:00Z", "source_id": "S2", **changes}


def case(**changes):
    return {"case_id": "sector:industrials:orders-test", "version": 1,
        "sector": "industrials", "proxy": "XLI", "topic_key": "orders-test",
        "as_of": "2022-03-01T00:00:00Z", "horizon_days": 30,
        "review_at": "2022-03-07T00:00:00Z", "conditions": [condition()],
        "research_profile": "investment_v2", "investment_view": "bullish",
        "direction": "observe", "action": "wait", **changes}


def freeze(store, row):
    with store.connection:
        store.connection.execute("INSERT INTO sector_revisions VALUES(?,?,?,?)",
            (row["case_id"], row["version"], row["as_of"], json.dumps(row)))


class ConditionEvaluationTests(unittest.TestCase):
    def test_exact_units_source_and_availability_are_required(self):
        row = case()
        self.assertEqual(evaluate_conditions(row, [observation()], "2022-03-03T00:00:00Z", {"S2"})[0]["status"], "met")
        unavailable = evaluate_conditions(row, [observation()], "2022-03-02T23:59:59Z", {"S2"})[0]
        self.assertEqual(unavailable["status"], "unknown")
        self.assertIsNone(unavailable["observation"])
        self.assertEqual(evaluate_conditions(row, [observation()], "2022-03-03T00:00:00Z", {"S1"})[0]["reason"], "untrusted_source")
        self.assertEqual(evaluate_conditions(row, [observation(unit="percent")], "2022-03-03T00:00:00Z")[0]["reason"], "unit_mismatch")

    def test_strings_booleans_and_nonfinite_numbers_never_become_thresholds(self):
        for value in ("53", True, float("nan"), float("inf"), 10 ** 1000, {}, []):
            with self.subTest(value=value):
                result = evaluate_conditions(case(), [observation(value=value)], "2022-03-03T00:00:00Z")[0]
                self.assertEqual(result["status"], "unknown")
                json.dumps(result, allow_nan=False)

    def test_newest_invalid_value_does_not_use_older_good_value(self):
        old = observation(as_of="2022-03-01T12:00:00Z", available_at="2022-03-01T13:00:00Z", source_id="OLD")
        result = evaluate_conditions(case(), [old, observation(value="53")], "2022-03-03T00:00:00Z")[0]
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["source_ids"], ["S2"])

    def test_conflicting_same_timestamp_values_are_not_resolved_by_source_order(self):
        first = observation(value=53, source_id="A")
        second = observation(value=48, source_id="B")
        a = evaluate_conditions(case(), [first, second], "2022-03-03T00:00:00Z")[0]
        b = evaluate_conditions(case(), [second, first], "2022-03-03T00:00:00Z")[0]
        self.assertEqual(a, b)
        self.assertEqual(a["reason"], "conflicting_observations")
        self.assertEqual(a["status"], "unknown")

    def test_duplicate_equal_numeric_observations_are_consistent(self):
        result = evaluate_conditions(case(), [observation(value=53), observation(value=53.0, source_id="S3")],
                                     "2022-03-03T00:00:00Z")[0]
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["source_ids"], ["S2", "S3"])

    def test_conflicting_same_source_rows_have_stable_fingerprint(self):
        first, second = observation(value=53), observation(value=48)
        a = evaluate_conditions(case(), [first, second], "2022-03-03T00:00:00Z")[0]
        b = evaluate_conditions(case(), [second, first], "2022-03-03T00:00:00Z")[0]
        self.assertEqual(a, b)
        self.assertEqual(a["status"], "unknown")

    def test_stale_and_expired_are_distinct_from_unmet(self):
        self.assertEqual(evaluate_conditions(case(), [observation(value=51)], "2022-03-03T00:00:00Z")[0]["status"], "unmet")
        stale = evaluate_conditions(case(), [observation()], "2022-03-12T00:00:00Z")[0]
        self.assertEqual((stale["status"], stale["reason"]), ("unknown", "stale_observation"))
        self.assertEqual(evaluate_conditions(case(), [], "2022-04-01T00:00:00Z")[0]["status"], "expired")
        self.assertEqual(evaluate_conditions(case(), [], "2022-03-31T00:00:00Z")[0]["status"], "expired")

    def test_event_condition_compares_exact_evidence_value(self):
        event = condition(kind="event", metric="regulatory_decision", comparator="eq", threshold=None,
                          expected="approved", unit="status", role="catalyst", on_trigger="reconsider")
        row = observation(metric="regulatory_decision", value="approved", unit="status")
        self.assertEqual(evaluate_conditions(case(conditions=[event]), [row], "2022-03-03T00:00:00Z")[0]["status"], "met")
        self.assertEqual(evaluate_conditions(case(conditions=[event]), [{**row, "value": "pending"}], "2022-03-03T00:00:00Z")[0]["status"], "unmet")

    def test_invalid_definitions_are_rejected_before_persistence(self):
        invalid = [condition(threshold=True), condition(threshold=float("nan")), condition(expected="53"),
                   condition(kind="event", threshold=None, expected="approved", comparator="gte"),
                   condition(expires_at="2022-04-30T00:00:00Z"), condition(max_age_days=True)]
        for item in invalid:
            with self.subTest(condition=item), self.assertRaises(ValueError):
                validate_conditions([item], case()["as_of"], 30)
        with self.assertRaisesRegex(ValueError, "duplicate_condition_id"):
            validate_conditions([condition(), condition()], case()["as_of"], 30)


class DurableConditionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name) / "conditions.db")
        self.addCleanup(self.store.close)
        freeze(self.store, case())

    def test_new_evidence_requests_review_and_remains_pending_after_failed_model(self):
        first = collect_due_reviews(self.store, [observation()], "2022-03-03T00:00:00Z", {"S2"})
        second = collect_due_reviews(self.store, [observation()], "2022-03-04T00:00:00Z", {"S2"})
        self.assertEqual(len(first), 1)
        self.assertIn("entry_condition_met:orders-confirm", first[0]["due_reasons"])
        self.assertEqual(first[0]["check_id"], second[0]["check_id"])
        self.assertEqual(len(condition_history(self.store, case()["case_id"])), 1)
        self.assertFalse(first[0]["executes_trade"])
        self.assertEqual(first[0]["trigger_evidence"][0]["value"], 53)

    def test_existing_evidence_is_not_a_new_trigger(self):
        known = observation(as_of="2022-02-28T12:00:00Z", available_at="2022-02-28T15:00:00Z")
        self.assertEqual(collect_due_reviews(self.store, [known], "2022-03-02T00:00:00Z"), [])

    def test_frozen_unknown_becomes_available_even_when_snapshot_predates_recommendation(self):
        row=case(version=2,as_of="2022-03-02T00:00:00Z")
        row["condition_results"]=evaluate_conditions(row,[],row["as_of"])
        freeze(self.store,row)
        delivered=observation(as_of="2022-03-01T12:00:00Z",available_at="2022-03-01T13:00:00Z",value=49)
        due=collect_due_reviews(self.store,[delivered],"2022-03-03T00:00:00Z")[0]
        self.assertIn("condition_observation_available:orders-confirm",due["due_reasons"])
        self.assertNotIn("entry_condition_met:orders-confirm",due["due_reasons"])
        self.assertEqual(due["condition_results"][0]["status"],"unmet")

    def test_fresh_acquisition_same_fulfilled_condition_does_not_retrigger(self):
        row=case(version=2,as_of="2022-03-03T00:00:00Z")
        row["condition_results"]=evaluate_conditions(row,[observation()],row["as_of"])
        freeze(self.store,row)
        refreshed=observation(as_of="2022-03-04T12:00:00Z",available_at="2022-03-04T13:00:00Z",source_id="S3")
        self.assertEqual(collect_due_reviews(self.store,[refreshed],"2022-03-05T00:00:00Z"),[])
        self.assertEqual(len(condition_history(self.store,row["case_id"])),1)

    def test_all_entry_does_not_treat_first_met_condition_as_group_trigger(self):
        row=case(version=2,as_of="2022-03-02T00:00:00Z",conditions=[condition(),condition(id="profit-confirm",metric="profit")])
        row["condition_results"]=evaluate_conditions(row,[],row["as_of"])
        freeze(self.store,row)
        partial=collect_due_reviews(self.store,[observation()],"2022-03-03T00:00:00Z")[0]
        self.assertEqual(partial["condition_groups"][0]["status"],"unknown")
        self.assertFalse(any(r.startswith("entry_condition_met") for r in partial["due_reasons"]))
        all_met=collect_due_reviews(self.store,[observation(),observation(metric="profit")],"2022-03-04T00:00:00Z")[0]
        self.assertEqual(all_met["condition_groups"][0]["status"],"met")
        self.assertIn("entry_condition_met:profit-confirm",all_met["due_reasons"])

    def test_explicit_any_entry_can_trigger_with_one_confirmed_member(self):
        row=case(conditions=[condition(),condition(id="profit-confirm",metric="profit")],condition_logic={"entry":"any"})
        groups=evaluate_condition_groups(row,evaluate_conditions(row,[observation()],"2022-03-03T00:00:00Z"))
        self.assertEqual((groups[0]["operator"],groups[0]["status"]),("any","met"))

    def test_case_filter_does_not_record_checks_for_other_workflows(self):
        other=case(case_id="chat:second",proxy="NVDA",origin={"kind":"agent_chat"})
        freeze(self.store,other)
        result=collect_due_reviews(self.store,[observation()],"2022-03-03T00:00:00Z",case_ids={other["case_id"]})
        self.assertEqual([r["case_id"] for r in result],[other["case_id"]])
        self.assertEqual(condition_history(self.store,case()["case_id"]),[])

    def test_reversal_keeps_pending_request_but_reports_current_unmet_state(self):
        collect_due_reviews(self.store, [observation()], "2022-03-03T00:00:00Z")
        changed = observation(value=49, as_of="2022-03-04T12:00:00Z",
                              available_at="2022-03-04T13:00:00Z", source_id="S3")
        result = collect_due_reviews(self.store, [changed], "2022-03-05T00:00:00Z")[0]
        self.assertEqual(result["condition_results"][0]["status"], "unmet")
        self.assertIn("condition_state_changed:orders-confirm", result["due_reasons"])
        self.assertIn("entry_condition_met:orders-confirm", result["due_reasons"])
        self.assertEqual(result["source_ids"], ["S2", "S3"])
        self.assertEqual(len(result["pending_check_ids"]), 2)

    def test_review_date_is_due_without_news_and_only_new_revision_resolves_it(self):
        first = collect_due_reviews(self.store, [], "2022-03-07T00:00:00Z")
        repeated = collect_due_reviews(self.store, [], "2022-03-08T00:00:00Z")
        self.assertEqual(first[0]["due_reasons"], ["review_date_due"])
        self.assertEqual(first[0]["check_id"], repeated[0]["check_id"])
        newer = case(version=2, as_of="2022-03-08T12:00:00Z", review_at="2022-03-15T00:00:00Z")
        freeze(self.store, newer)
        self.assertEqual(collect_due_reviews(self.store, [], "2022-03-09T00:00:00Z"), [])
        self.assertEqual(len(condition_history(self.store, case()["case_id"])), 2)

    def test_invalidation_trigger_is_retained_and_does_not_execute_exit(self):
        row = case(version=2, as_of="2022-03-02T00:00:00Z", conditions=[condition(role="invalidation",
                   comparator="lte", threshold=48, on_trigger="exit")])
        freeze(self.store, row)
        result = collect_due_reviews(self.store, [observation(value=46)], "2022-03-03T00:00:00Z")[0]
        self.assertIn("invalidation_condition_met:orders-confirm", result["due_reasons"])
        self.assertEqual(result["action"], "request_research_review")
        self.assertEqual(self.store.get_case(row["case_id"])["action"], "wait")

    def test_append_only_receipts_and_chronological_checks(self):
        collect_due_reviews(self.store, [], "2022-03-03T00:00:00Z")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.connection.execute("DELETE FROM sector_condition_checks")
        with self.assertRaisesRegex(ValueError, "clock_cannot_move_backwards"):
            collect_due_reviews(self.store, [], "2022-03-02T00:00:00Z")


class InvestmentObserveReviewTests(unittest.TestCase):
    def prices(self, target=110):
        return normalise_prices({"XLI": [{"date": "2022-03-02", "close": 100}, {"date": "2022-04-01", "close": target}],
                                 "SPY": [{"date": "2022-03-02", "close": 100}, {"date": "2022-04-01", "close": 102}]})

    def test_observe_thesis_is_scored_but_waiting_is_not_automatically_wrong(self):
        with tempfile.TemporaryDirectory() as folder, OpportunityStore(Path(folder) / "db") as store:
            freeze(store, case())
            collect_due_reviews(store, [observation()], "2022-03-03T00:00:00Z")
            self.assertEqual(record_matured_reviews(store, self.prices(), as_of="2022-04-02T00:00:00Z"), 1)
            self.assertEqual(record_matured_reviews(store, self.prices(), as_of="2022-04-03T00:00:00Z"), 0)
            review = store.reviews(case()["case_id"])[0]
            self.assertTrue(review["outcome"]["relative_success"])
            self.assertTrue(review["outcome"]["entry_trigger_recorded"])
            self.assertTrue(review["outcome"]["waiting_review_required"])
            self.assertFalse(review["requires_failure_review"])
            self.assertEqual(review["cause"], "unknown")
            self.assertEqual(review["outcome"]["allocation_action"], "wait")
            self.assertEqual(review["sources"][0]["available_at"], "2022-04-02T00:00:00+00:00")

    def test_unknown_view_is_not_counted_as_success_or_failure(self):
        result = evaluate_case(case(investment_view="unknown"), self.prices(), as_of="2022-04-02T00:00:00Z")
        self.assertIsNone(result["relative_success"])
        self.assertFalse(result["requires_failure_review"])

    def test_failed_bullish_thesis_is_reviewed_even_when_action_waited(self):
        result = evaluate_case(case(), self.prices(target=95), as_of="2022-04-02T00:00:00Z")
        self.assertTrue(result["requires_failure_review"])
        self.assertFalse(result["relative_success"])
        self.assertEqual(result["allocation_action"], "wait")

    def test_legacy_observe_behavior_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder, OpportunityStore(Path(folder) / "db") as store:
            freeze(store, case(research_profile="skills_v1"))
            self.assertEqual(record_matured_reviews(store, self.prices(), as_of="2022-04-02T00:00:00Z"), 0)


if __name__ == "__main__":
    unittest.main()
