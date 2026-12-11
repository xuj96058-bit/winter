import json
import tempfile
import unittest
from pathlib import Path

from early_winter.investment_agent import run_investment_research
from early_winter.investment_agent_validation import covers_stock_request
from test_investment_agent import STAMP, conclusion, memories


def source(tool, symbol, **data):
    return {"tool": tool, "arguments": {"symbol": symbol}, "data": {"symbol": symbol, **data}}


class StockRecommendationScopeTests(unittest.TestCase):
    def test_missing_issuer_data_is_reported_without_an_invented_pick(self):
        class Unavailable:
            def call(self, tool, args):
                return {"status": "unavailable", "diagnostics": {"reason": "issuer data unavailable"}}

        def model(**kwargs):
            state = json.loads(kwargs["messages"][1]["content"])
            if not state["action_history"]:
                name, args = "query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"JRCO"}'}
            else:
                name, args = "finish_incomplete", {"reason": "Company records for JRCO were unavailable."}
            return {"calls": [{"name": name, "arguments": args, "call_id": name}]}

        with tempfile.TemporaryDirectory() as tmp:
            report = run_investment_research("Any stock recommendations recently?", model=model,
                yahoo=Unavailable(), records_dir=Path(tmp), memory_search=memories, output_language="en")
            self.assertEqual(report["status"], "incomplete")
            self.assertIn("JRCO", report["reason"])
            self.assertIsNone(report["answer"])

    def test_symbol_identity_and_economic_evidence_must_match(self):
        quote = source("get_quote", "XYZ", quoteType="EQUITY")
        financials = source("get_financials", "XYZ", rows=[{"revenue": 123}])
        fund = source("get_company_info", "FND", quoteType="ETF", forwardPE=20)
        evidence = {"E1": quote, "E2": financials, "E3": fund}
        args = conclusion()
        rec = args["recommendations"][0]
        rec["instrument"] = "XYZ"
        self.assertTrue(covers_stock_request(args, evidence))
        rec["instrument"] = "MADEUP"
        self.assertFalse(covers_stock_request(args, evidence))
        rec.update(instrument="XYZ", key_evidence=["E1"])
        self.assertFalse(covers_stock_request(args, evidence))
        rec["key_evidence"] = ["E1", "E2"]
        financials["data"]["symbol"] = "OTHER"
        self.assertFalse(covers_stock_request(args, evidence))
        financials["data"]["symbol"] = "XYZ"
        args["evidence_ids"].append("E3")
        args["recommendations"] = [dict(rec, instrument="FND", key_evidence=["E3"])]
        self.assertFalse(covers_stock_request(args, evidence))
        args["no_opportunity_reason"] = "The latest cash flow does not support XYZ."
        self.assertTrue(covers_stock_request(args, evidence))
        args["recommendations"] = []
        self.assertTrue(covers_stock_request(args, evidence))
        args["no_opportunity_reason"] = "Insufficient evidence on XYZ.A."
        self.assertFalse(covers_stock_request(args, evidence))

    def test_mixed_stock_question_recovers_from_etf_only_submission(self):
        class Provider:
            def call(self, tool, args):
                symbol = args["symbol"]
                data = {"symbol": symbol, "quoteType": "EQUITY" if symbol == "JRCO" else "ETF",
                        "forwardPE": 17, "currency": "USD"}
                return {"status": "ok", "data": data, "captured_at": STAMP}

        inputs = []
        def model(**kwargs):
            state = json.loads(kwargs["messages"][1]["content"])
            inputs.append(state)
            step = len(inputs)
            if step in (1, 4):
                if step == 1:
                    self.assertIn("get_company_info", kwargs["messages"][0]["content"])
                    self.assertIn("本題要求個股候選", kwargs["messages"][0]["content"])
                else:
                    self.assertEqual(state["submission_feedback"]["code"], "stock_request_requires_researched_company")
                name = "query_yahoo"
                args = {"tool": "get_company_info", "arguments_json": json.dumps({"symbol": "JRCO" if step == 4 else "FND"})}
            elif step in (2, 5):
                name, args = "prepare_conclusion", {"memory_query": "issuer valuation", "skill_ids": []}
            else:
                name, args = "submit_conclusion", conclusion()
                eid, ticker = ("E2", "JRCO") if step == 6 else ("E1", "FND")
                args["evidence_ids"] = [eid]
                args["recommendations"][0].update(instrument=ticker, key_evidence=[eid])
                args["applied_skills"] = []
            return {"calls": [{"name": name, "arguments": args, "call_id": str(step)}]}

        with tempfile.TemporaryDirectory() as tmp:
            result = run_investment_research("最近有什麽推薦的股票或者投資方向？",
                model=model, yahoo=Provider(), records_dir=Path(tmp), memory_search=memories)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["answer"]["recommendations"][0]["instrument"], "JRCO")
            self.assertEqual([s["arguments"]["symbol"] for s in result["sources"]], ["JRCO"])
