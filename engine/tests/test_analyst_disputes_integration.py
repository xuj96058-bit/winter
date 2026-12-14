"""Exercise actual A1 tool dispatch, submission checks and public replay, offline."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.investment_agent import load_public_result, run_investment_research
from early_winter.analyst_disputes import TOOL


def _lookup(symbol, as_of, *, metrics, period_end):
    metric, = metrics
    amount = {"operating_income": 10, "operating_cash_flow": -2}[metric]
    data = dict(symbol=symbol, metric=metric, unit="USD", report_end=period_end,
                summary=f"{amount} USD", periods={"quarter": {"value": amount, "end": period_end,
                "basis": "filed", "sources": []}}, yoy={})
    return dict(documents=[dict(data=data, content_scope="official_filing_facts", title=metric,
                url="https://example.org/fixture", available_at="2025-05-08T12:00:00Z",
                provider="Offline test fixture")], diagnostics=[])


class DisputesIntegration(unittest.TestCase):
    def run_case(self, resolve):
        first = "Microsoft 現時的估值是否過高？"
        staged = [
            ("research_filing_financials", dict(symbol="MSFT", metrics=["operating_income"], period_end="2025-03-31")),
            ("consult_analyst", dict(analyst_id="lynch", scope="company", subject="MSFT",
                                     question=first, evidence_ids=["E1"])),
            ("consult_analyst", dict(analyst_id="buffett", scope="company", subject="MSFT",
                                     question="Is MSFT in a valuation bubble?", evidence_ids=["E1"])),
        ]
        ids = ["E1"]
        if resolve:
            ids.append("E2")
            staged += [
                ("research_filing_financials", dict(symbol="MSFT", metrics=["operating_cash_flow"],
                                                    period_end="2025-03-31")),
                ("reassess_analyst", dict(prior_review_id="R1", evidence_ids=["E2"])),
                (TOOL, dict(dispute_id="D1", review_ids=["R1", "R2", "R3"], adopt_review_id="R3",
                            evidence_ids=ids, rationale="現金流為負 [E2]，盈利尚未轉化為現金。",
                            counterargument="營運盈利仍為正值 [E1]。", reconsider_if="若下季營運現金流回升。")),
            ]
        args = dict(summary="One quarter of operating profit.", scope="MSFT filing", horizon="Quarter",
                    evidence_ids=ids, recommendations=[], no_opportunity_reason="Insufficient data.",
                    applied_skills=[], memory_application=dict(memory_ids=[], finding=""))
        staged += [
            ("record_research_turn", dict(disposition="limited", finding="Operating income was positive.",
                 evidence_ids=ids, next_question="", boundary="Quarterly evidence only.", reconsider_if="Cash improves.")),
            ("prepare_conclusion", dict(skill_ids=[], memory_query="income and cash")),
        ]
        if not resolve:
            staged.append(("submit_conclusion", dict(args)))
            args["no_opportunity_reason"] = "D1 未決，僅有盈利資料，欠缺現金流證據。"
        staged.append(("submit_conclusion", args))
        replies = iter([
            dict(signal="bullish", confidence=60, reasoning="Profits positive [E1].", evidence_ids=["E1"]),
            dict(signal="bearish", confidence=55, reasoning="Profit quality unclear [E1].", evidence_ids=["E1"]),
            dict(signal="bearish", confidence=61, reasoning="Profit [E1] did not convert to cash [E2].",
                 evidence_ids=["E1", "E2"]),
        ])

        def model(*, messages, tools, **options):
            if not tools:
                return dict(text=json.dumps(next(replies)))
            name, kwargs = staged.pop(0)
            self.assertIn(name, [tool["name"] for tool in tools])
            self.assertLessEqual(len(tools), 24)
            return dict(calls=[dict(name=name, arguments=kwargs, call_id=f"fixture_{len(staged)}")])

        with tempfile.TemporaryDirectory() as directory, patch(
                "early_winter.investment_agent.fetch_filing_financials", side_effect=_lookup):
            result = run_investment_research(first, model=model, as_of="2025-05-09T12:00:00Z",
                                             records_dir=directory, open_research_required=True)
            path = Path(directory) / "result.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "completed", raw.get("events"))
            self.assertEqual(result, load_public_result(path))
            self.assertFalse(staged)
            return result["disputes"][0], raw

    def test_resolution_is_preserved_in_public_replay(self):
        conflict, raw = self.run_case(True)
        self.assertEqual(conflict["status"], "resolved")
        self.assertEqual(conflict["resolution"]["adopt_review_id"], "R3")
        self.assertEqual(conflict["resolution"], raw["dispute_rulings"][0])

    def test_first_uncaveated_submission_is_rejected_then_limitation_allowed(self):
        conflict, raw = self.run_case(False)
        self.assertEqual(conflict["status"], "open")
        self.assertEqual(raw["events"][-2]["error_code"], "unresolved_material_dispute")
        self.assertIn("D1 未決", raw["answer"]["no_opportunity_reason"])
