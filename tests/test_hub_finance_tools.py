"""Offline tests for the research-only Alexandria request allowlist."""

import unittest

from winter_agents.market_hub.finance_tools import TOOLS, UI_FIELDS, make_options, resolve_options


class FinanceToolTests(unittest.TestCase):
    def test_one_fixed_capability_per_form(self):
        self.assertEqual(UI_FIELDS.keys(), TOOLS.keys())
        self.assertEqual(
            {key: (item["provider"], item["capability"], item["cost"]) for key, item in TOOLS.items()},
            {
                "short_interest": ("finra-org", "bond-quotes/short_interest", 5),
                "ats_weekly": ("finra-org", "bond-quotes/ats_weekly_volume", 5),
                "transcript": ("fiscal-ai", "events/transcript", 30),
                "fund_letters": ("fiscal-ai", "fund-letters/company", 15),
                "hk_fulltext": ("hkexnews-hk", "filings/search_fulltext", 5),
                "ratings_consensus": ("benzinga", "calendar/consensus-ratings", 30),
            },
        )
        for key in TOOLS:
            with self.subTest(key=key), self.assertRaises(ValueError):
                make_options(key, "NVDA", {"limit": "100"})
        with self.assertRaises(ValueError):
            make_options("scrape", "NVDA", {})

    def test_fiscal_uses_explicit_exchange_and_period(self):
        fields = {"exchange": " nasdaq ", "quarter": "Q3-2026"}
        transcript = make_options("transcript", "NVDA", fields)
        self.assertEqual(transcript, {"ticker": "NVDA", "exchange": "NASDAQ", "eventKey": "q3-2026"})
        schema = [{"name": k, "type": "string", "required": k == "eventKey"} for k in transcript]
        self.assertEqual(resolve_options("transcript", transcript, schema), transcript)
        self.assertEqual(
            make_options("fund_letters", "BRK.B", {"exchange": "NYSE"}),
            {"ticker": "BRK.B", "exchange": "NYSE"},
        )
        for args in (
            ("transcript", "AAPL", {"exchange": "NASDAQ"}),
            ("transcript", "AAPL", dict(fields, quarter="Q5-2026")),
            ("transcript", "AAPL", dict(fields, quarter="https://example.com/")),
            ("transcript", "AAPL", dict(fields, quarter=None)),
            ("transcript", "AAPL", dict(fields, exchange="US")),
            ("fund_letters", "0700.HK", {"exchange": "NYSE"}),
            ("fund_letters", "AAPL", {"exchange": ""}),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                make_options(*args)

    def test_hk_search_includes_code_and_topic(self):
        for ticker in ("0700.HK", "00700.HK", "09988.HK", "12345.HK"):
            query = make_options("hk_fulltext", ticker, {"keyword": " 回購 "})
            self.assertEqual(query, {"keyword": ticker[:-3].zfill(5) + " 回購"})
        for ticker, topic in (
            ("AAPL", "回購"), ("0000.HK", "回購"), ("0700.HK", " "),
            ("0700.HK", "https://example.com"), ("0700.HK", "回購\n公告"),
            ("0700.HK", "fc-example123"), ("0700.HK", "字" * 49),
        ):
            with self.subTest(ticker=ticker, topic=topic), self.assertRaises(ValueError):
                make_options("hk_fulltext", ticker, {"keyword": topic})

    def test_finra_symbol_only_and_live_contract_required(self):
        for key in ("short_interest", "ats_weekly"):
            for invalid in ("", "*", "0700.HK", "000001.SZ", "USD/JPY", "AAPL NVDA", "SNDK~201605"):
                with self.subTest(key=key, symbol=invalid), self.assertRaises(ValueError):
                    make_options(key, invalid, {})
            options = make_options(key, "NVDA", {})
            for name in ("symbol", "ticker"):
                schema = [{"name": name, "type": "string"}, {"name": "limit", "type": "integer"}]
                self.assertEqual(resolve_options(key, options, schema), {name: "NVDA"})
                self.assertEqual(options, {"symbol": "NVDA"})
            for bad in (
                None, [], [None], [{}], [{"name": "MPID"}], [{"name": "symbol", "type": "integer"}],
                [{"name": "symbol"}, {"name": "symbol"}],
                [{"name": "symbol"}, {"name": "week", "required": True}],
            ):
                with self.subTest(key=key, schema=bad), self.assertRaises(ValueError):
                    resolve_options(key, options, bad)
            with self.assertRaises(ValueError):
                resolve_options(key, {}, [{"name": "symbol"}])
