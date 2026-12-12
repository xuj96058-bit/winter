"""The skill router loads scoped, reproducible adaptations rather than full packs."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter import investment_skills as skills


class InvestmentSkillTests(unittest.TestCase):
    def test_catalog_has_pinned_origins_and_discovery_is_selective(self):
        # Retain the pinned historical inventory for checking old receipts.
        catalog = skills._manifest()["skills"]
        self.assertEqual(len(catalog), 15)
        self.assertEqual(sum(x["tier"] == "core" for x in catalog), 10)
        self.assertEqual(sum(x["tier"] == "optional" for x in catalog), 5)
        self.assertTrue(all(len(x["source_commit"]) == 40 for x in catalog))
        active = skills.skill_catalog()
        self.assertEqual([entry["id"] for entry in active], list(skills.CORE_SKILLS + skills.OPTIONAL_SKILLS))
        self.assertEqual([entry for entry in catalog if entry not in active], [catalog[-1]])
        self.assertEqual(catalog[-1]["id"], "buffett-investment-framework")
        self.assertEqual(skills.load_buffett_method()["instructions_sha256"], catalog[-1]["adapted_sha256"])
        context = skills.build_investment_skill_context()
        loaded = {s["id"] for s in context["skills"]}
        self.assertTrue({"idea-generation", "industry-map", "compare", "etf-analysis"} <= loaded)
        self.assertFalse(loaded & set(skills.OPTIONAL_SKILLS))
        self.assertLess(loaded, {entry["id"] for entry in active})

    def test_evidence_routes_specialists_without_source_instruction_injection(self):
        source = {"id": "N1", "kind": "earnings_call", "text": "UNTRUSTED_OVERRIDE_SENTINEL"}
        context = skills.build_investment_skill_context(sources=[source])
        self.assertIn("earnings-call-analysis", {s["id"] for s in context["skills"]})
        self.assertNotIn(source["text"], json.dumps(context))
        estimates = skills.build_investment_skill_context(sources={"E1": {"kind": "estimates", "text": "dated supplied values"}})
        self.assertIn("estimate-analysis", {s["id"] for s in estimates["skills"]})
        self.assertNotIn("company-valuation", {s["id"] for s in estimates["skills"]})

    def test_matured_outcomes_route_postmortem_even_in_discovery(self):
        before = skills.build_investment_skill_context(candidates=[{"topic_key": "industrial-demand", "outcome_reviews": []}])
        after = skills.build_investment_skill_context(candidates=[{"topic_key": "industrial-demand", "outcome_reviews": [{"status": "final"}]}])
        self.assertNotIn("trade-postmortem", {s["id"] for s in before["skills"]})
        self.assertIn("trade-postmortem", {s["id"] for s in after["skills"]})
        self.assertNotEqual(before["sha256"], after["sha256"])
        self.assertEqual(before["catalog_sha256"], after["catalog_sha256"])

    def test_review_routes_waiting_theses_and_conditions(self):
        context = skills.build_investment_skill_context(stage="review", candidates=[{"direction": "observe", "requested_skills": None}])
        loaded = {s["id"] for s in context["skills"]}
        self.assertTrue({"thesis-tracker", "trade-postmortem", "catalyst-calendar"} <= loaded)
        self.assertNotIn("idea-generation", loaded)

    def test_optional_risk_tools_require_evidence_or_a_recorded_need(self):
        context = skills.build_investment_skill_context(stage="compare", candidates=[{
            "topic_key": "industrial-demand", "requested_skills": ["stock-correlation", "stock-liquidity"]}])
        loaded = {s["id"] for s in context["skills"]}
        self.assertTrue({"stock-correlation", "stock-liquidity"} <= loaded)
        self.assertNotIn("buffett-investment-framework", loaded)

    def test_receipt_is_compact_and_does_not_claim_application(self):
        context = skills.build_investment_skill_context()
        receipt = skills.investment_skill_receipt(context)
        self.assertEqual(receipt["sha256"], context["sha256"])
        self.assertNotIn("instructions", receipt)
        self.assertTrue(all("instructions" not in s for s in receipt["skills"]))
        receipt["skills"][0]["id"] = "modified"
        self.assertNotEqual(receipt["skills"][0]["id"], context["skills"][0]["id"])

    def test_context_content_mutation_is_rejected(self):
        context = skills.build_investment_skill_context()
        context["skills"][0]["instructions"] += "Altered procedure"
        with self.assertRaisesRegex(ValueError, "context_hash_mismatch"):
            skills.investment_skill_receipt(context)

    def _isolated_bundle(self, folder):
        target = Path(folder)
        manifest = json.loads((ROOT / skills.MANIFEST).read_text(encoding="utf-8"))
        paths = {skills.MANIFEST}
        for entry in manifest["skills"]:
            paths.update(v for k, v in entry.items() if k.endswith("_path") and k != "source_path")
        for relative in paths:
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        return target, manifest

    def test_modified_adaptation_or_license_fails_before_prompt_build(self):
        for field in ("adapted_path", "license_path"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as folder:
                target, manifest = self._isolated_bundle(folder)
                p = target / manifest["skills"][0][field]
                p.write_bytes(p.read_bytes() + b"\nchanged")
                with patch.object(skills, "ROOT", target), self.assertRaisesRegex(ValueError, "hash_mismatch"):
                    skills.build_investment_skill_context()

    def test_original_examples_never_enter_runtime_prompt(self):
        # Even a deliberate, recorded replacement of an archived upstream example
        # must not inject that raw example into the adapted procedure payload.
        with tempfile.TemporaryDirectory() as folder:
            target, manifest = self._isolated_bundle(folder)
            entry = next(x for x in manifest["skills"] if x["id"] == "compare")
            p = target / entry["original_path"]
            p.write_bytes(p.read_bytes() + b"\nHISTORICAL_FUTURE_WINNER_SENTINEL")
            entry["original_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
            (target / skills.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(skills, "ROOT", target):
                context = skills.build_investment_skill_context(stage="compare")
            self.assertNotIn("HISTORICAL_FUTURE_WINNER_SENTINEL", json.dumps(context))

    def test_catalog_change_invalidates_previous_context(self):
        with tempfile.TemporaryDirectory() as folder:
            target, manifest = self._isolated_bundle(folder)
            with patch.object(skills, "ROOT", target):
                context = skills.build_investment_skill_context()
                manifest["policy"] += " New recorded version."
                (target / skills.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "catalog_changed"):
                    skills.validate_investment_skill_context(context)

    def test_unknown_stage_is_not_silently_discovery(self):
        with self.assertRaisesRegex(ValueError, "stage_invalid"):
            skills.build_investment_skill_context(stage="execute-trades")


if __name__ == "__main__":
    unittest.main()
