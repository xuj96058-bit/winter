"""Offline tests for isolation, bounded IPC and honest acquisition timestamps."""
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


class FakeClient:
    def __init__(self, tmp_path=None, *, captured="2026-11-15T08:00:00+00:00", articles=None, status="ok"):
        self.cache_dir = tmp_path
        self.captured = captured
        self.articles = articles if articles is not None else [{
            "title": "A reported event", "summary": "Publisher's short summary.",
            "publisher": "Example News", "published": "2026-11-14T10:00:00Z",
            "url": "https://example.com/news/article#tracking",
        }]
        self.status = status

    def call(self, tool, arguments):
        assert tool == "get_news"
        yahoo.validate_request(tool, arguments)
        return {"status": self.status, "captured_at": self.captured, "data": {"source": "ticker", "articles": self.articles},
                "diagnostics": {"code": "provider_failure"} if self.status != "ok" else {}}


class YahooMCPTests(unittest.TestCase):
    def test_environment_excludes_all_non_allowlisted_credentials(self):
        result = yahoo.safe_child_environment({"PATH": "safe", "SystemRoot": "os", "OPENAI_API_KEY": "secret",
            "DEEPSEEK_API_KEY": "secret", "TAVILY_API_KEY": "secret", "AWS_SECRET_ACCESS_KEY": "secret",
            "HTTP_PROXY": "https://user:password@proxy", "PYTHONPATH": "untrusted", "YF_MCP_TOKEN": "secret"})
        self.assertEqual(result["PATH"], "safe")
        self.assertEqual(result["SystemRoot"], "os")
        self.assertNotIn("secret", result.values())
        self.assertFalse(any(key in result for key in ("HTTP_PROXY", "PYTHONPATH", "YF_MCP_TOKEN")))
        self.assertEqual(result["YF_MCP_CACHE"], "0")

    def test_disallowed_requests_never_start_a_process(self):
        cases = [("trade", {"symbol": "AAPL"}), ("get_news", {"symbol": "AAPL; echo secret"}),
            ("get_quote", {"symbol": "AAPL", "command": "anything"}), ("get_news", {"symbol": "AAPL", "limit": True}),
            ("get_news", {"symbol": "AAPL", "limit": 1000}), ("get_estimates", {"symbol": "NVDA", "methodology": "fabricate"}),
            ("get_quotes", {"symbols": ["AAPL"] * 13}), ("get_history", {"symbol": "AAPL", "end": "2026-10-01"})]
        for tool, arguments in cases:
            with self.subTest(tool=tool, arguments=arguments), patch.object(yahoo, "_bounded_process", side_effect=AssertionError("must not start")):
                result = yahoo.YahooFinanceMCP().call(tool, arguments)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["diagnostics"]["code"], "invalid_request")

    def test_uninstalled_status_is_nonnetwork_and_nonwriting(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(yahoo, "ENVIRONMENT", Path(folder) / "absent"):
            self.assertFalse(yahoo.get_yahoo_mcp_status()["available"])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_missing_packaged_public_ca_bundle_stops_before_market_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder)
            python = env / "python"
            python.touch()
            (env / "earlywinter_mcp_install.json").write_text(json.dumps(
                {"server_version": yahoo.SERVER_VERSION, "audited_source_commit": yahoo.AUDITED_COMMIT}))
            with patch.multiple(yahoo, ENVIRONMENT=env, SIDECAR_PYTHON=python), patch.object(
                    yahoo, "_bounded_process", side_effect=AssertionError("must not start")):
                status = yahoo.get_yahoo_mcp_status()
                self.assertFalse(status["available"])
                self.assertEqual(status["reason"], "missing_yahoo_tls_ca_bundle")
                quote = yahoo.YahooFinanceMCP().call("get_quote", {"symbol": "SPY"})
                self.assertEqual(quote["diagnostics"]["code"], status["reason"])

    def test_current_snapshot_does_not_claim_historical_availability(self):
        row = yahoo.fetch_yahoo_news("AAPL", client=FakeClient())["sources"][0]
        self.assertEqual(row["published_at"], "2026-11-14T10:00:00+00:00")
        for key in ("available_at", "captured_at", "retrieved_at"):
            self.assertEqual(row[key], "2026-11-15T08:00:00+00:00")
        self.assertFalse(row["provenance"]["full_text_retrieved"])
        self.assertEqual(row["provenance_status"], "attributed_summary")
        self.assertEqual(row["scope"], "unknown")
        self.assertEqual(row["entities"], ["AAPL"])
        self.assertEqual(row["url"], "https://example.com/news/article")

    def test_unknown_publication_explicitly_remains_unknown(self):
        client = FakeClient()
        client.articles[0]["published"] = None
        row = yahoo.fetch_yahoo_news("AAPL", client=client)["sources"][0]
        self.assertEqual(row["publication_status"], "unknown")
        self.assertIsNone(row["original_published_at"])
        self.assertEqual(row["kind"], "news_summary")
        self.assertEqual(row["published_at"], row["captured_at"])

    def test_future_publication_and_unsafe_urls_are_excluded(self):
        client = FakeClient()
        base = client.articles[0]
        client.articles = [{**base, "published": "2027-01-01T00:00:00Z"},
                           {**base, "url": "javascript:alert(1)"},
                           {**base, "url": "https://user:password@example.com/"}]
        result = yahoo.fetch_yahoo_news("AAPL", client=client)
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["diagnostics"]["excluded"], 3)

    def test_unchanged_news_preserves_first_acquisition_but_changed_content_is_new(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FakeClient(Path(folder))
            first = yahoo.fetch_yahoo_news("AAPL", client=client)["sources"][0]
            client.captured = "2026-11-15T09:00:00+00:00"
            second = yahoo.fetch_yahoo_news("AAPL", client=client)["sources"][0]
            self.assertEqual(first, second)
            client.articles[0]["summary"] = "A materially updated summary."
            third = yahoo.fetch_yahoo_news("AAPL", client=client)["sources"][0]
            self.assertNotEqual(third["id"], first["id"])
            self.assertEqual(third["captured_at"], client.captured)

    def test_provider_failure_stays_missing_instead_of_becoming_market_evidence(self):
        result = yahoo.fetch_yahoo_news("AAPL", client=FakeClient(status="error"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["diagnostics"]["code"], "provider_failure")

    def test_wrapper_preserves_verified_mcp_result_and_request_receipt(self):
        captured = datetime.now(timezone.utc).isoformat()
        payload = {"status": "ok", "server_version": yahoo.SERVER_VERSION, "captured_at": captured,
                   "data": {"symbol": "NVDA", "earnings_estimate": []}, "diagnostics": {},
                   "mcp_handshake_verified": True, "protocol_version": "test"}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(yahoo, "get_yahoo_mcp_status", return_value={"available": True}), \
             patch.object(yahoo, "_bounded_process", return_value=json.dumps(payload).encode()) as process:
            result = yahoo.YahooFinanceMCP(folder).call("get_estimates", {"symbol": "nvda"})
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["arguments"]["symbol"], "NVDA")
            self.assertEqual(result["captured_at"], captured)
            self.assertTrue(result["diagnostics"]["mcp_handshake_verified"])
            self.assertEqual(len(list((Path(folder) / "receipts").glob("*.json"))), 1)
        command, request = process.call_args.args
        self.assertEqual(command, [str(yahoo.SIDECAR_PYTHON), "-I", str(yahoo.BRIDGE)])
        self.assertEqual(json.loads(request)["tool"], "get_estimates")

    def test_unverified_success_is_rejected(self):
        payload = {"status": "ok", "server_version": yahoo.SERVER_VERSION, "captured_at": yahoo._now(), "data": {}}
        with patch.object(yahoo, "get_yahoo_mcp_status", return_value={"available": True}), \
             patch.object(yahoo, "_bounded_process", return_value=json.dumps(payload).encode()):
            result = yahoo.YahooFinanceMCP().call("get_news", {"symbol": "AAPL"})
        self.assertEqual(result["diagnostics"]["code"], "mcp_handshake_unverified")

    def test_actual_pipe_output_limit(self):
        with self.assertRaisesRegex(yahoo._ProcessFailure, "output_limit_exceeded"):
            yahoo._bounded_process([sys.executable, "-I", "-c", "import sys; sys.stdout.write('x'*40000)"], b"",
                                   timeout_seconds=5, max_output_bytes=1024)

    def test_actual_process_timeout(self):
        with self.assertRaisesRegex(yahoo._ProcessFailure, "timeout"):
            yahoo._bounded_process([sys.executable, "-I", "-c", "import time; time.sleep(10)"], b"", timeout_seconds=0.1)


if __name__ == "__main__":
    unittest.main()
