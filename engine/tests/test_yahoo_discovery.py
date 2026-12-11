"""Discovery calls remain typed, bounded, read-only MCP observations."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter import yahoo_mcp as yahoo


class YahooDiscoveryTests(unittest.TestCase):
    def test_discovery_accepts_keys_and_screen_filters_without_a_ticker(self):
        self.assertEqual(yahoo.validate_request("get_market", {}), {"key": "US"})
        self.assertEqual(yahoo.validate_request("get_market", {"key": " europe "}), {"key": "EUROPE"})
        self.assertEqual(yahoo.validate_request("get_sector", {"key": " Technology ", "limit": 4}),
                         {"key": "technology", "limit": 4})
        self.assertEqual(yahoo.validate_request("get_industry", {"key": "Semiconductors"}), {"key": "semiconductors"})
        request = {"filters": [{"field": "region", "op": "eq", "value": "us"},
                               {"field": "market_cap", "op": "gte", "value": 1_000_000_000},
                               {"field": "pe_ratio", "op": "btwn", "value": [0, 25]},
                               {"field": "industry", "op": "is-in", "value": ["semiconductors", "software-infrastructure"]}],
                   "sort_by": "market_cap", "sort_desc": True, "limit": 10, "offset": 10}
        checked = yahoo.validate_request("screen", request)
        self.assertEqual(checked, request)
        checked["filters"][2]["value"].append(100)
        self.assertEqual(request["filters"][2]["value"], [0, 25])

    def test_invalid_discovery_requests_never_launch_the_sidecar(self):
        bad_filter = lambda **kw: {"filters": [{"field": "market_cap", "op": "gte", "value": 100, **kw}]}
        requests = [("get_market", {"key": "not-a-market"}), ("get_market", {"key": None}),
                    ("get_sector", {"key": "AAPL"}), ("get_sector", {"key": "technology", "limit": 51}),
                    ("get_industry", {"key": "../../anything"}), ("get_industry", {}),
                    ("screen", {"filters": []}), ("screen", {"filters": [bad_filter()["filters"][0]] * 11}),
                    ("screen", bad_filter(value=True)), ("screen", bad_filter(value=float("nan"))),
                    ("screen", bad_filter(value=float("inf"))), ("screen", bad_filter(value=10 ** 1000)),
                    ("screen", bad_filter(value={"command": "execute"})),
                    ("screen", bad_filter(op="btwn", value=[20, 10])),
                    ("screen", bad_filter(op="btwn", value=[True, 10])),
                    ("screen", bad_filter(op="is-in", value=list(range(51)))),
                    ("screen", bad_filter(op="eq", value=[1, 2])),
                    ("screen", bad_filter(field="sector", op="gt", value="Technology")),
                    ("screen", bad_filter(value="100")),
                    ("screen", bad_filter(field="a" * 65)),
                    ("screen", {**bad_filter(), "sort_desc": "false"}),
                    ("screen", {**bad_filter(), "sort_by": "industry"}),
                    ("screen", {**bad_filter(), "offset": True}),
                    ("screen", {**bad_filter(), "offset": 9901}),
                    ("screen", {**bad_filter(), "limit": 0}),
                    ("screen", {**bad_filter(), "command": "anything"})]
        for tool, arguments in requests:
            with self.subTest(tool=tool, arguments=arguments), \
                 patch.object(yahoo, "_bounded_process", side_effect=AssertionError("invalid request reached process")):
                result = yahoo.YahooFinanceMCP().call(tool, arguments)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["diagnostics"]["code"], "invalid_request")

    def test_discovery_retains_complete_data_and_acquisition_receipt(self):
        cases = [("get_market", {"key": "US"}, {"key": "US", "indices": [{"symbol": "^GSPC", "regularMarketPrice": 5000}]}),
                 ("get_sector", {"key": "technology", "limit": 4}, {"industries": [{"key": "semiconductors"}]}),
                 ("get_industry", {"key": "semiconductors"}, {"top_companies": [{"symbol": "NVDA"}]}),
                 ("screen", {"filters": [{"field": "region", "op": "eq", "value": "us"}], "limit": 4},
                  {"total": 8000, "count": 1, "offset": 0, "matches": [{"symbol": "AAPL", "price": 100}]})]
        for tool, arguments, data in cases:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                captured = datetime.now(timezone.utc).isoformat()
                response = {"status": "ok", "data": data, "captured_at": captured, "diagnostics": {},
                            "server_version": yahoo.SERVER_VERSION, "mcp_handshake_verified": True, "protocol_version": "test"}
                with patch.object(yahoo, "get_yahoo_mcp_status", return_value={"available": True}), \
                     patch.object(yahoo, "_bounded_process", return_value=json.dumps(response).encode()) as process:
                    result = yahoo.YahooFinanceMCP(folder).call(tool, arguments)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["data"], data)
                self.assertEqual(result["captured_at"], captured)
                self.assertFalse(result["point_in_time_history"])
                self.assertTrue(result["diagnostics"]["mcp_handshake_verified"])
                self.assertEqual(result["transport"], "stdio")
                self.assertEqual(json.loads(process.call_args.args[1])["arguments"], arguments)
                receipts = list((Path(folder) / "receipts").glob("*.json"))
                self.assertEqual(len(receipts), 1)
                self.assertEqual(json.loads(receipts[0].read_text(encoding="utf-8"))["data"], data)


if __name__ == "__main__":
    unittest.main()
