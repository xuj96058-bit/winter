"""Offline integration checks for actual profile, temporal and cache behavior."""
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

from early_winter.sector_opportunities import DISCOVERY_SCHEMA, OpportunityStore, run_cycle
from early_winter.sector_service import SectorModel, SYSTEM, digest
from early_winter.sector_skills import build_skill_context, discovery_schema, skill_receipt
from early_winter.workbench.research_api import Budget
from tests.test_sector_opportunities import ASOF, METHODS, candidate, output, pricing, source


def skilled_candidate(**changes):
    item = candidate(
        fundamental_direction="improving",
        main_scenario={"explanation": "Orders support improving demand, conditional on delivery and costs.", "evidence_ids": ["S1"]},
        alternative_scenario={"explanation": "Cost pressure could offset the demand improvement.", "evidence_ids": ["S1"]},
        confidence={"level": "moderate", "reason": "Demand is observed; the earnings conversion remains conditional."},
        action_condition="Use the supplied allocation policy only while breadth and cash conversion remain supported.",
        review_at="2022-03-15T00:00:00Z",
        reasoning_self_check={"reviewer_kind": "same_model_self_check", "verdict": "supported",
            "strongest_objection": "Orders do not establish realized profit growth.",
            "assessment": "Retain the limited demand direction and make the earnings inference conditional.", "evidence_ids": ["S1"]},
        skill_applications=[{"skill_id": "market-news-analyst", "application": "Separates the observed orders change from the inference about profit capture.", "evidence_ids": ["S1"]},
                            {"skill_id": "scenario-analyzer", "application": "Compares demand conversion with the cost-pressure alternative before selecting a conditional direction.", "evidence_ids": ["S1"]}])
    return {**item, **changes}


class ScriptedModel:
    def __init__(self, result, profile="baseline", receipt=None):
        self.research_profile = profile
        self.result, self.calls = result, []
        if receipt is not None:
            self.configuration_receipt = receipt

    def __call__(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return deepcopy(self.result)


class SectorSkillsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name) / "opportunities.db")
        self.addCleanup(self.store.close)
        guard = patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited"))
        guard.start()
        self.addCleanup(guard.stop)

    def run_cycle(self, model, **changes):
        options = dict(news=[source()], as_of=ASOF, model=model, method_context=METHODS,
                       store=self.store, pricing=pricing(), method_validator=lambda c: c == METHODS)
        return run_cycle(**{**options, **changes})

    def test_real_model_profiles_have_separate_request_cache_and_original_baseline_prompt(self):
        calls = []
        def transport(url, request, headers):
            calls.append(deepcopy(request))
            return {"status": "completed", "usage": {"input_tokens": 200, "output_tokens": 10},
                    "output": [{"type": "function_call", "name": "submit_sector_research", "arguments": '{"ok":true}'}]}
        budget = Budget(Path(self.temp.name) / "budget.json", max_usd=1)
        records = Path(self.temp.name) / "requests"
        base = SectorModel("fake-test-credential", budget, records, transport=transport)
        upgraded = SectorModel("fake-test-credential", budget, records, transport=transport, profile="skills_v1")
        args = dict(stage="discover", payload={"news": []}, schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False})
        for model in (base, upgraded, base, upgraded):
            self.assertEqual(model(**args), {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["input"][0]["content"], SYSTEM)
        self.assertEqual(calls[0]["input"][1], calls[1]["input"][1])
        self.assertEqual(calls[0]["tools"], calls[1]["tools"])
        self.assertIn("same_model_self_check", calls[1]["input"][0]["content"])
        self.assertNotIn("18-month", calls[1]["input"][0]["content"])
        self.assertEqual(budget.summary()["requests"], 2)
        receipts = [json.loads(path.read_text()) for path in records.glob("*.json")]
        self.assertEqual({r["research_configuration"]["profile"] for r in receipts}, {"baseline", "skills_v1"})
        self.assertEqual(discovery_schema(DISCOVERY_SCHEMA, "baseline"), DISCOVERY_SCHEMA)

    def test_skill_fields_and_cited_evidence_survive_trade_gate_and_persistence(self):
        item = skilled_candidate(breadth={"scope": "single_issuer", "evidence_ids": ["S1"], "explanation": "Only one issuer is available."})
        item["alternative_scenario"]["evidence_ids"] = ["S2"]
        model = ScriptedModel(output(item), "skills_v1")
        result = self.run_cycle(model, news=[source(scope="company", entity="Issuer A"), source("S2", scope="company", entity="Issuer A")])
        self.assertEqual(result["status"], "completed", result)
        case = result["candidates"][0]
        self.assertEqual(case["direction"], "observe")
        self.assertEqual(case["intended_direction"], "overweight")
        self.assertEqual(case["fundamental_direction"], "improving")
        self.assertIn("S2", case["source_snapshots"])
        self.assertEqual(case["reasoning_self_check"]["reviewer_kind"], "same_model_self_check")
        self.assertEqual(case["review_at"], "2022-03-15T00:00:00Z")
        self.assertEqual(case["research_profile"], "skills_v1")
        self.assertEqual(self.store.get_case(case["case_id"])["skill_receipt"], result["skill_receipt"])
        self.assertEqual(len(result["skill_receipt"]["skills"]), 2)
        self.assertIn("skill_instructions", model.calls[0]["payload"])
        following = ScriptedModel(output(skilled_candidate()), "skills_v1")
        self.run_cycle(following, as_of="2022-03-02T00:00:00Z")
        previous = following.calls[0]["payload"]["previous_hypotheses"][0]
        self.assertEqual(previous["fundamental_direction"], "improving")
        self.assertEqual(previous["main_scenario"], item["main_scenario"])

    def test_same_sources_do_not_reuse_another_profile_cycle(self):
        base, upgraded = ScriptedModel(output()), ScriptedModel(output(skilled_candidate()), "skills_v1")
        first = self.run_cycle(base)
        second = self.run_cycle(upgraded)
        self.assertEqual(first["status"], second["status"])
        self.assertNotEqual(first["cycle_id"], second["cycle_id"])
        self.assertEqual(len(upgraded.calls), 1)
        self.assertTrue(self.run_cycle(upgraded)["reused"])
        self.assertEqual(len(upgraded.calls), 1)

    def test_changed_model_configuration_has_distinct_cycle(self):
        context = build_skill_context("baseline")
        def receipt(model_name):
            value = {"profile": "baseline", "skills_sha256": context["sha256"],
                     "model": model_name, "skill_receipt": skill_receipt(context)}
            return {**value, "sha256": digest(value)}
        first = self.run_cycle(ScriptedModel(output(), receipt=receipt("baseline-a")))
        second_model = ScriptedModel(output(), receipt=receipt("baseline-b"))
        second = self.run_cycle(second_model)
        self.assertNotEqual(first["cycle_id"], second["cycle_id"])
        self.assertEqual(len(second_model.calls), 1)

    def test_candidate_cannot_cite_future_or_method_material_as_news(self):
        for index, bad_id in enumerate(("FUTURE", "market-news-analyst", "K1")):
            with self.subTest(bad_id=bad_id):
                item = skilled_candidate()
                item["main_scenario"]["evidence_ids"] = [bad_id]
                model = ScriptedModel(output(item), "skills_v1")
                result = self.run_cycle(model, as_of=f"2022-03-0{index + 1}T00:00:00Z",
                    news=[source(), source("FUTURE", available_at="2022-04-01T00:00:00Z")])
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["errors"][0]["code"], "skill_cites_unavailable_or_duplicate_evidence")
                self.assertFalse(result["candidates"])
                self.assertNotIn("FUTURE", {r["id"] for r in model.calls[0]["payload"]["sources"]})

    def test_review_time_must_be_after_decision_and_within_horizon_with_timezone(self):
        dates = ("2022-03-01T00:00:00Z", "2022-02-28T00:00:00Z", "2022-12-31T00:00:00Z", "2022-03-15", "invalid")
        for index, review_at in enumerate(dates):
            with self.subTest(review_at=review_at):
                model = ScriptedModel(output(skilled_candidate(review_at=review_at)), "skills_v1")
                result = self.run_cycle(model, as_of=f"2022-03-0{index + 1}T00:00:00Z")
                self.assertEqual(result["status"], "failed")
                self.assertFalse(result["candidates"])

    def test_candidate_requires_extended_schema_and_nonempty_skill_application(self):
        baseline_answer = self.run_cycle(ScriptedModel(output(), "skills_v1"))
        self.assertEqual(baseline_answer["status"], "failed")
        missing_application = self.run_cycle(ScriptedModel(output(skilled_candidate(skill_applications=[])), "skills_v1"),
                                            as_of="2022-03-02T00:00:00Z")
        self.assertEqual(missing_application["errors"][0]["code"], "invalid_model_array")

    def test_profile_mismatch_and_changed_source_are_rejected_before_model(self):
        model = ScriptedModel(output())
        with self.assertRaisesRegex(ValueError, "profile_mismatch"):
            self.run_cycle(model, research_profile="skills_v1")
        self.assertFalse(model.calls)
        with patch.object(Path, "read_bytes", return_value=b"changed source"):
            with self.assertRaisesRegex(ValueError, "source_changed"):
                build_skill_context("skills_v1")

    def test_portfolio_snapshot_is_bounded_hashed_and_same_for_both_profiles(self):
        portfolio = {"as_of": ASOF, "cash": 100000, "nav": 100000, "holdings": {},
                     "execution_policy": {"fill": "next_open", "long_only": True, "target_weight": 0.2, "observe": "hold"}}
        baseline = ScriptedModel(output())
        upgraded = ScriptedModel(output(skilled_candidate()), "skills_v1")
        first = self.run_cycle(baseline, portfolio_context=portfolio)
        second = self.run_cycle(upgraded, portfolio_context=portfolio)
        self.assertEqual(first["portfolio_context_sha256"], second["portfolio_context_sha256"])
        for key in ("portfolio_context", "portfolio_instructions"):
            self.assertEqual(baseline.calls[0]["payload"][key], upgraded.calls[0]["payload"][key])
        changed = self.run_cycle(baseline, portfolio_context={**portfolio, "cash": 80000})
        self.assertNotEqual(first["cycle_id"], changed["cycle_id"])
        self.assertEqual(portfolio["cash"], 100000)
        with self.assertRaisesRegex(ValueError, "future_portfolio"):
            self.run_cycle(baseline, portfolio_context={**portfolio, "as_of": "2023-01-01T00:00:00Z"})
        with self.assertRaisesRegex(ValueError, "invalid_portfolio"):
            self.run_cycle(baseline, portfolio_context={**portfolio, "cash": float("nan")})


if __name__ == "__main__":
    unittest.main()
