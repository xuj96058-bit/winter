"""Evidence gating using shapes from installed Yahoo MCP 0.13.1 source.

Fixtures reproduce yahoo/quotes.py, company.py, analysts.py and funds.py output
structures; values are synthetic and no live provider request is made.
"""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from early_winter.investment_agent_validation import validate_entry
from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
from early_winter.investment_agent import InvestmentResearchTools, run_investment_research
from early_winter.investment_skills import CORE_SKILLS, OPTIONAL_SKILLS
from early_winter.workbench.research_api import Budget


AS_OF = "2026-11-15T12:00:00+00:00"


def source(tool, data, *, symbol="AAPL", arguments=None, captured=AS_OF):
    return {"tool": tool, "arguments": arguments or {"symbol": symbol},
            "data": data, "available_at": captured}


def quote(symbol="AAPL"):
    return source("get_quote", {"symbol": symbol, "currency": "USD", "exchange": "NMS",
                  "quoteType": "EQUITY", "lastPrice": 205.50, "previousClose": 204.3,
                  "open": 204.5, "dayHigh": 206.0, "dayLow": 204.2}, symbol=symbol)


def company(symbol="AAPL"):
    return source("get_company_info", {"symbol": symbol, "shortName": "Example issuer",
                  "quoteType": "EQUITY", "currency": "USD", "forwardPE": 25.4,
                  "longBusinessSummary": "Produces consumer products."}, symbol=symbol)


def recommendation(symbol="AAPL"):
    return {"action": "enter", "instrument": symbol, "key_evidence": ["price", "economics"]}


class EntryValidationTests(unittest.TestCase):
    def check(self, evidence, rec=None):
        return validate_entry(rec or recommendation(), evidence, as_of=AS_OF)

    def test_installed_single_quote_and_company_info_shapes(self):
        self.check({"price": quote(), "economics": company()})

    def test_installed_batch_shape_matches_actual_returned_row(self):
        batch = source("get_quotes", {"count": 1, "quotes": [quote()["data"]],
                       "not_found": ["MISSING"], "truncated": False}, arguments={"symbols": ["AAPL", "MISSING"]})
        self.check({"price": batch, "economics": company()})
        batch["data"]["quotes"] = [{"symbol": "OTHER", "lastPrice": 10, "currency": "USD"}]
        with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
            self.check({"price": batch, "economics": company()})

    def test_missing_batch_symbol_does_not_borrow_other_price(self):
        batch = source("get_quotes", {"count": 1, "quotes": [quote("MSFT")["data"]],
                       "not_found": ["AAPL"], "truncated": False}, arguments={"symbols": ["AAPL", "MSFT"]})
        with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
            self.check({"price": batch, "economics": company()})

    def test_instrument_label_and_invalid_numbers_do_not_establish_price(self):
        for value in (None, 0, -1, True, "205.5", float("nan"), float("inf")):
            with self.subTest(value=value):
                price = quote()
                price["data"]["lastPrice"] = value
                with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
                    self.check({"price": price, "economics": company()})

    def test_currency_missing_is_not_a_complete_price(self):
        price = quote()
        price["data"]["currency"] = None
        with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
            self.check({"price": price, "economics": company()})

    def test_historical_close_downloaded_today_is_not_current_quote(self):
        history = source("get_history", {"symbol": "AAPL", "interval": "1d", "period": None,
            "start": "2020-01-01", "end": "2020-01-03", "count": 1, "truncated": False,
            "rows": [{"date": "2020-01-02T00:00:00-05:00", "Close": 75.08, "Volume": 100000}]})
        with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
            self.check({"price": history, "economics": company()})

    def test_old_and_future_acquisitions_are_rejected(self):
        for stamp in ("2026-11-01T00:00:00Z", "2026-11-16T00:00:00Z", "bad-time"):
            price = quote()
            price["available_at"] = stamp
            with self.assertRaisesRegex(ValueError, "numeric_instrument_quote"):
                self.check({"price": price, "economics": company()})

    def test_news_alone_and_unrelated_economics_do_not_support_entry(self):
        news = source("get_news", {"symbol": "AAPL", "articles": [{"title": "Markets rose"}]})
        for basis in (news, company("MSFT"), source("get_company_info", {"symbol": "AAPL", "shortName": "Only a name"})):
            with self.assertRaisesRegex(ValueError, "matching_economic_evidence"):
                self.check({"price": quote(), "economics": basis})

    def test_requested_symbol_must_match_returned_economics(self):
        mismatched = company()
        mismatched["data"]["symbol"] = "MSFT"
        with self.assertRaisesRegex(ValueError, "matching_economic_evidence"):
            self.check({"price": quote(), "economics": mismatched})

    def test_installed_financial_and_estimate_shapes(self):
        financials = source("get_financials", {"symbol": "AAPL", "statement": "income", "freq": "annual",
            "rows": [{"item": "Total Revenue", "2026-09-30T00:00:00": 400000000}]})
        estimates = source("get_estimates", {"symbol": "AAPL", "earnings_estimate": [
            {"period": "+1y", "avg": 8.5, "low": 7.2, "high": 9.4, "numberOfAnalysts": 20}],
            "revenue_estimate": [], "eps_trend": [], "eps_revisions": [], "growth_estimates": []})
        for basis in (financials, estimates):
            self.check({"price": quote(), "economics": basis})
        financials["data"]["rows"][0]["2026-09-30T00:00:00"] = None
        with self.assertRaisesRegex(ValueError, "matching_economic_evidence"):
            self.check({"price": quote(), "economics": financials})

    def test_fund_holdings_support_etf_without_fabricated_company_eps(self):
        fund = source("get_fund_data", {"symbol": "SMH", "description": "Semiconductor companies.",
            "fund_overview": {"categoryName": "Technology"}, "key_figures": {"expense_ratio": .0035},
            "asset_classes": {"stockPosition": .99}, "sector_weightings": {"technology": .99},
            "top_holdings": [{"symbol": "NVDA", "Name": "Example", "Holding Percent": .15}]}, symbol="SMH")
        self.check({"price": quote("SMH"), "economics": fund}, recommendation("SMH"))

    def test_index_and_continuous_futures_are_not_executable_entries(self):
        for symbol in ("^GSPC", "GC=F"):
            with self.assertRaisesRegex(ValueError, "executable_instrument"):
                self.check({"price": quote(symbol), "economics": company(symbol)}, recommendation(symbol))
            rec = recommendation(symbol)
            rec["action"] = "wait"
            self.check({}, rec)

    def test_heavy_final_state_fits_transport_without_duplicated_round_bodies(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime = InvestmentResearchTools(yahoo=object(), knowledge_db=None, records_dir=folder)
            runtime.load_skills(list(CORE_SKILLS) + list(OPTIONAL_SKILLS[:2]), "compare")
            runtime.conclusion_ready = True
            runtime.memory = {"status": "ok", "memories": [
                {"id": "K" + str(i), "text": "供需與盈利之間必須核對傳導及反證。" * 80,
                 "title": "方法", "revision": 1} for i in range(8)], "receipts": []}
            runtime.candidates = [{"direction": "產業方向", "instrument": str(i),
                "thesis": "需求改善仍須核對盈利及估值。" * 40,
                "counterargument": "價格已反映改善，需評估下行。" * 40,
                "missing": ["尚缺季度資料"] * 4, "evidence_ids": ["E1"]} for i in range(5)]
            runtime.evidence = {"E1": {"id": "E1", **quote()}}
            model = ResponsesInvestmentAgentModel("fake-key-for-offline-tests", object(), Path(folder) / "receipts")
            prepared = model.prepare_request(messages=runtime.messages("最近有甚麼好的投資方向？", [], steps_left=2, tools_left=2), tools=runtime.definitions())
            self.assertTrue(any(t["name"] == "submit_conclusion" for t in prepared["tools"]))

    def test_full_runner_can_enter_with_real_shapes_and_applied_skills_memory(self):
        now = datetime.now(timezone.utc)
        calls, memory_queries = [], []
        conclusion = {"summary": "本輪首選 AAPL，現價具備開始參與的依據。", "scope": "僅研究 AAPL。",
            "horizon": "1–6 個月", "recommendations": [{"rank": 1, "direction": "消費科技",
                "instrument": "AAPL", "action": "enter", "reason": "有可核對報價、業務及估值證據。",
                "comparison": "在本輪有限研究範圍內較現金有吸引力。", "key_evidence": ["E1", "E2"],
                "counterargument": "消費需求可能放緩。", "invalidation": "下一季收入轉為下降。",
                "entry_condition": "目前證據支持參與。", "review_at": (now + timedelta(days=30)).isoformat()}],
            "no_opportunity_reason": "", "evidence_ids": ["E1", "E2"],
            "applied_skills": [{"skill_id": name, "finding": "按此方法核對目前估值與需求下行風險。",
                                "evidence_ids": ["E2"]} for name in ("compare", "scenario-analyzer", "company-valuation")],
            "memory_application": {"memory_ids": ["K575"], "finding": "核對預期差並保留需求放緩反證。"}}
        steps = [
            ("query_yahoo", {"tool": "get_quote", "arguments_json": '{"symbol":"AAPL"}'}),
            ("query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"AAPL"}'}),
            ("update_candidates", {"candidates": [{"direction": "消費科技", "instrument": "AAPL",
                "thesis": "估值可接受", "counterargument": "需求放緩", "missing": [], "evidence_ids": ["E1", "E2"]}]}),
            ("prepare_conclusion", {"memory_query": "估值、需求及預期差", "skill_ids": ["company-valuation"]}),
            ("submit_conclusion", conclusion),
        ]
        owner = self
        class FixtureYahoo:
            def call(self, name, args):
                row = quote() if name == "get_quote" else company()
                return {"status": "ok", "data": row["data"], "captured_at": now.isoformat(),
                        "source_url": "https://finance.yahoo.com/quote/AAPL/"}
        def memory(query, **kwargs):
            memory_queries.append(query)
            return {"status": "ok", "memories": [{"id": "K575", "role": "methods", "title": "Expectations",
                "text": "PRIVATE_MEMORY_EXCERPT_EXPECTATIONS"}], "receipts": []}
        def transport(url, payload, headers):
            index = len(calls)
            calls.append(payload)
            if index >= 2:
                owner.assertIn("company-valuation", payload["input"][0]["content"])
            if index == 4:
                owner.assertIn("scenario-analyzer", payload["input"][0]["content"])
                owner.assertIn("PRIVATE_MEMORY_EXCERPT_EXPECTATIONS", payload["input"][1]["content"])
            name, arguments = steps[index]
            return {"id": "resp_" + str(index), "status": "completed", "output": [
                {"type": "function_call", "id": "fc_" + str(index), "call_id": "call_" + str(index),
                 "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}],
                "usage": {"input_tokens": 100, "output_tokens": 50}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            budget = Budget(root / "budget.json", max_usd=5)
            model = ResponsesInvestmentAgentModel("fake-key-entry-integration", budget, root / "receipts", transport=transport)
            result = run_investment_research("研究 AAPL 是否值得參與", model=model, yahoo=FixtureYahoo(),
                records_dir=root / "research", memory_search=memory, max_steps=8)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["answer"]["recommendations"][0]["action"], "enter")
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(memory_queries), 2)
            self.assertEqual(budget.summary()["unknown_requests"], 0)
            persisted = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.json"))
            self.assertNotIn("PRIVATE_MEMORY_EXCERPT_EXPECTATIONS", persisted)
            self.assertNotIn("applied_skills", result["answer"])


if __name__ == "__main__":
    unittest.main()
