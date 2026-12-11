"""Offline budget/security tests. These never make a real HTTP request."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("research_client", ROOT / "memory_training/research_client.py")
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string", "minLength": 1}},
          "required": ["answer"], "additionalProperties": False}


def response(value=None, **changes):
    result = {"id": "gen-test-123", "choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": json.dumps(value if value is not None else {"answer": "ok"})}}],
        "usage": {"prompt_tokens": 101, "completion_tokens": 5, "total_tokens": 106, "cost": 0.0001}}
    result.update(changes)
    return result


class ResearchClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.path = Path(self.temp.name) / "ledger.sqlite3"
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def transport(self, payload):
        self.calls.append(copy.deepcopy(payload))
        return response()

    def make(self, **kwargs):
        kwargs.setdefault("transport", self.transport)
        return client.ResearchClient(self.path, "test/model", **kwargs)

    def request(self, api, data=None, schema=None):
        return api.request("evaluate", "Return a JSON answer.", data or {"text": "example"}, schema or SCHEMA)

    def test_reserves_committed_budget_before_transport_and_cache_survives_restart(self):
        def inspect(payload):
            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute("SELECT status,reserved_microusd,input_token_ceiling FROM requests").fetchone()
            self.assertEqual(row[0], "pending")
            self.assertEqual(row[2], len(client._dump(payload).encode("utf-8")) + 4096)
            self.assertEqual(row[1], row[2] + 4 * 2048)
            return self.transport(payload)
        api = self.make(transport=inspect)
        first = self.request(api)
        restarted = self.make()
        cached = self.request(restarted)
        self.assertFalse(first["cached"])
        self.assertTrue(cached["cached"])
        self.assertEqual(first["request_id"], cached["request_id"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(restarted.summary()["calls_reserved"], 1)
        self.assertGreater(restarted.summary()["reserved_cost_usd"], restarted.summary()["observed_cost_usd"])

    def test_wire_contract_prices_and_no_credentials_for_mock(self):
        with patch.dict(os.environ, {"EW_API_KEY": "fake-secret-never-use"}):
            self.request(self.make())
        payload = self.calls[0]
        self.assertEqual(payload["provider"], {"require_parameters": True, "allow_fallbacks": False,
                                              "max_price": {"prompt": 1, "completion": 4, "request": 0}})
        self.assertFalse(payload["stream"])
        self.assertFalse(payload["reasoning"]["enabled"])
        self.assertEqual(payload["model"], "test/model")
        self.assertTrue(payload["response_format"]["json_schema"]["strict"])
        self.assertNotIn("fake-secret", client._dump(payload))
        self.assertNotIn(b"fake-secret", self.path.read_bytes())

    def test_canonical_input_order_cache_and_unicode_byte_reservation(self):
        api = self.make()
        first = self.request(api, {"a": "中文", "b": 1})
        second = self.request(api, {"b": 1, "a": "中文"})
        self.assertTrue(second["cached"])
        self.assertEqual(first["request_id"], second["request_id"])
        wire = client._dump(self.calls[0])
        self.assertGreater(first["metadata"]["input_token_ceiling"], len(wire) + 4096)

    def test_failed_and_interrupted_calls_are_never_retried_or_refunded(self):
        for error in (TimeoutError("sensitive-provider-detail"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                path = Path(self.temp.name) / (type(error).__name__ + ".db")
                count = []
                def fail(payload):
                    count.append(1)
                    raise error
                api = client.ResearchClient(path, "test/model", transport=fail)
                expected = KeyboardInterrupt if isinstance(error, KeyboardInterrupt) else client.ResearchClientError
                with self.assertRaises(expected):
                    self.request(api)
                reserved = api.summary()["reserved_cost_usd"]
                with self.assertRaisesRegex(client.UnresolvedRequestError, "Automatic repeat is blocked"):
                    self.request(client.ResearchClient(path, "test/model", transport=fail))
                self.assertEqual(count, [1])
                self.assertEqual(api.summary()["reserved_cost_usd"], reserved)
                self.assertGreater(reserved, 0)
                self.assertEqual(api.summary()["calls_pending"], int(isinstance(error, KeyboardInterrupt)))

    def test_http_and_arbitrary_transport_errors_are_sanitized(self):
        for error in (HTTPError("https://bad/secret", 401, "fake-secret", {"Authorization": "fake-secret"}, None),
                      RuntimeError("fake-secret"), client.ResearchClientError("fake-secret")):
            with self.subTest(error=type(error).__name__):
                path = Path(self.temp.name) / (type(error).__name__ + ".db")
                def fail(payload):
                    raise error
                api = client.ResearchClient(path, "test/model", transport=fail)
                with self.assertRaises(client.ResearchClientError) as caught:
                    self.request(api)
                self.assertNotIn("fake-secret", str(caught.exception))
                self.assertNotIn(b"fake-secret", path.read_bytes())
                if isinstance(error, HTTPError):
                    self.assertIn("401", str(caught.exception))

    def test_call_and_cost_limits_are_checked_before_network(self):
        api = self.make(max_calls=1)
        self.request(api)
        with self.assertRaises(client.BudgetExceeded):
            self.request(api, {"different": True})
        self.assertEqual(len(self.calls), 1)
        path = Path(self.temp.name) / "tiny.db"
        api = client.ResearchClient(path, "test/model", max_cost_usd=0.000001, transport=self.transport)
        with self.assertRaises(client.BudgetExceeded):
            self.request(api)
        self.assertEqual(api.summary()["calls_reserved"], 0)
        self.assertEqual(len(self.calls), 1)

    def test_completed_calls_keep_reservations_even_when_observed_cost_is_zero(self):
        api = self.make(max_calls=10, max_cost_usd=0.02, transport=lambda payload: response(usage={"cost": 0}))
        self.request(api)
        with self.assertRaises(client.BudgetExceeded):
            self.request(api, {"second": True})
        self.assertEqual(api.summary()["observed_cost_usd"], 0)
        self.assertGreater(api.summary()["reserved_cost_usd"], 0.01)

    def test_two_clients_cannot_race_past_one_call_budget(self):
        self.make(max_calls=1)
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        counted = []
        def run(index):
            def transport(payload):
                with lock:
                    counted.append(index)
                return response()
            api = self.make(max_calls=1, transport=transport)
            barrier.wait(timeout=10)
            try:
                self.request(api, {"index": index})
                return "ok"
            except client.BudgetExceeded:
                return "blocked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, (1, 2)))
        self.assertEqual(sorted(results), ["blocked", "ok"])
        self.assertEqual(len(counted), 1)

    def test_resumption_cannot_change_model_limits_or_transport_mode(self):
        self.make()
        cases = [{"max_calls": 13}, {"max_cost_usd": 0.51}, {"max_output_tokens": 2049},
                 {"max_input_chars": 12001}, {"transport": None}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(client.ResearchClientError, "frozen"):
                self.make(**kwargs)
        with self.assertRaisesRegex(client.ResearchClientError, "frozen"):
            client.ResearchClient(self.path, "test/other", transport=self.transport)

    def test_oversized_input_and_unsupported_schema_never_reserve(self):
        api = self.make(max_input_chars=400)
        with self.assertRaisesRegex(client.ResearchClientError, "max_input_chars"):
            self.request(api, {"text": "x" * 401})
        for schema in ({"type": "object", "patternProperties": {}}, {"$ref": "#/$defs/x"}):
            with self.assertRaises(client.SchemaValidationError):
                self.request(api, schema=schema)
        self.assertEqual(api.summary()["calls_reserved"], 0)
        self.assertEqual(self.calls, [])

    def test_invalid_output_schema_or_json_is_not_cached(self):
        contents = ['{"answer": 12}', '{"answer":"ok","extra":1}', '{}',
                    '{"answer":""}', '[]', 'not json', '{"answer":"a","answer":"b"}',
                    '{"answer":NaN}', '{"answer":Infinity}']
        for i, content in enumerate(contents):
            with self.subTest(content=content):
                payload = response()
                payload["choices"][0]["message"]["content"] = content
                api = client.ResearchClient(Path(self.temp.name) / (str(i) + ".db"), "test/model",
                                            transport=lambda request: payload)
                with self.assertRaises(client.ResearchClientError):
                    self.request(api)
                self.assertEqual(api.summary()["calls_failed"], 1)
                with self.assertRaises(client.UnresolvedRequestError):
                    self.request(api)

    def test_nested_schema_and_boolean_integer_distinction(self):
        schema = {"type": "object", "required": ["values", "score"], "additionalProperties": False,
                  "properties": {"values": {"type": "array", "minItems": 1, "maxItems": 2,
                                            "uniqueItems": True, "items": {"enum": [1, 2]}},
                                 "score": {"anyOf": [{"type": "null"}, {"type": "number", "minimum": 0, "maximum": 1}]}}}
        self.assertTrue(client._matches({"values": [1], "score": None}, schema))
        for bad in ({"values": [True], "score": None}, {"values": [1, 1], "score": 0},
                    {"values": [1], "score": 2}, {"values": [], "score": 0}):
            self.assertFalse(client._matches(bad, schema))

    def test_digit_exclusion_pattern_accepts_qualitative_chinese_and_newlines(self):
        schema = {"type": "object", "properties": {"answer": {
            "type": "string", "pattern": "^[^0-9]*$"}},
            "required": ["answer"], "additionalProperties": False}
        value = {"answer": "觀察到回撤\n原因尚未驗證。\n"}
        api = self.make(transport=lambda _: response(value))
        self.assertEqual(self.request(api, schema=schema)["value"], value)
        self.assertTrue(client._matches("", schema["properties"]["answer"]))
        for digit in "0123456789":
            self.assertFalse(client._matches("原因\n" + digit + "\n", schema["properties"]["answer"]))

    def test_digit_exclusion_pattern_rejects_numeric_model_output(self):
        schema = {"type": "object", "properties": {"answer": {
            "type": "string", "pattern": "^[^0-9]*$"}},
            "required": ["answer"], "additionalProperties": False}
        api = self.make(transport=lambda _: response({"answer": "回撤約3.35%"}))
        with self.assertRaises(client.SchemaValidationError):
            self.request(api, schema=schema)
        self.assertEqual(api.summary()["calls_failed"], 1)
        with self.assertRaises(client.UnresolvedRequestError):
            self.request(api, schema=schema)

    def test_unsupported_patterns_are_rejected_before_reservation(self):
        api = self.make()
        for pattern in ("[0-9]+", "(a+)+$", "^[^0-9]*", 5, None):
            schema = {"type": "object", "properties": {"answer": {
                "type": "string", "pattern": pattern}}}
            with self.subTest(pattern=pattern), self.assertRaises(client.SchemaValidationError):
                self.request(api, schema=schema)
        self.assertEqual(api.summary()["calls_reserved"], 0)
        self.assertEqual(self.calls, [])

    def test_truncated_refusal_and_error_responses_are_discarded(self):
        cases = []
        for reason in ("length", "content_filter", "tool_calls", "error", None):
            case = response()
            case["choices"][0]["finish_reason"] = reason
            cases.append(case)
        cases.append(response(error={"message": "secret-text"}))
        case = response()
        case["choices"][0]["message"]["refusal"] = "secret-text"
        cases.append(case)
        for index, case in enumerate(cases):
            with self.subTest(index=index):
                api = client.ResearchClient(Path(self.temp.name) / (str(index) + ".db"), "test/model", transport=lambda _: case)
                with self.assertRaises(client.ResearchClientError) as caught:
                    self.request(api)
                self.assertNotIn("secret-text", str(caught.exception))
                self.assertEqual(api.summary()["calls_failed"], 1)

    def test_usage_allowlist_and_observed_cost_capture(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 7, "total_tokens": 17, "cost": .00005,
                 "is_byok": False, "unknown": "secret-text",
                 "prompt_tokens_details": {"cached_tokens": 2, "unknown": "secret-text"},
                 "completion_tokens_details": {"reasoning_tokens": 1},
                 "cost_details": {"upstream_inference_cost": .00004, "unknown": "secret-text"}}
        api = self.make(transport=lambda _: response(usage=usage))
        result = self.request(api)
        self.assertEqual(result["usage"]["cost"], .00005)
        self.assertEqual(result["usage"]["completion_tokens_details"], {"reasoning_tokens": 1})
        self.assertNotIn("secret-text", client._dump(result))
        self.assertNotIn(b"secret-text", self.path.read_bytes())
        self.assertEqual(api.summary()["observed_cost_usd"], .00005)
        self.assertEqual(api.summary()["completion_tokens"], 7)
        self.assertEqual(client._safe_usage({"cost": "secret", "prompt_tokens": True, "completion_tokens": -1}), {})

    def test_usage_exceeding_reservation_blocks_all_further_requests(self):
        api = self.make(transport=lambda _: response(usage={"cost": 1}))
        with self.assertRaisesRegex(client.ResearchClientError, "exceeded"):
            self.request(api)
        with self.assertRaises(client.BudgetExceeded):
            self.request(api, {"new": True})
        self.assertTrue(api.summary()["blocked_by_provider_usage"])
        self.assertEqual(api.summary()["observed_cost_usd"], 1)

    def test_real_transport_is_fixed_endpoint_no_redirect_and_bounded_timeout(self):
        api = self.make(transport=None)
        fake_response = unittest.mock.MagicMock()
        fake_response.__enter__.return_value.read.return_value = json.dumps(response()).encode()
        fake_opener = unittest.mock.Mock()
        fake_opener.open.return_value = fake_response
        with patch.dict(os.environ, {"EW_API_KEY": "fake-test-secret"}), patch.object(client, "build_opener", return_value=fake_opener) as builder:
            self.request(api)
        req = fake_opener.open.call_args.args[0]
        self.assertEqual(req.full_url, client.ENDPOINT)
        self.assertEqual(req.get_header("Authorization"), "Bea" "rer fake-test-secret")
        self.assertLessEqual(fake_opener.open.call_args.kwargs["timeout"], 60)
        self.assertIsInstance(builder.call_args.args[0], client._NoRedirect)
        self.assertIsNone(client._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil"))
        self.assertNotIn(b"fake-test-secret", self.path.read_bytes())

    def test_credential_echo_is_rejected_before_persistence_even_json_escaped(self):
        key = "fake-test-secret"
        contents = [json.dumps({"answer": key}), '{"answer":"' + ''.join('\\u%04x' % ord(c) for c in key) + '"}']
        for index, content in enumerate(contents):
            path = Path(self.temp.name) / (str(index) + ".db")
            api = client.ResearchClient(path, "test/model")
            result = response()
            result["choices"][0]["message"]["content"] = content
            with patch.dict(os.environ, {"EW_API_KEY": key}), patch.object(api, "_send", return_value=result):
                with self.assertRaisesRegex(client.ResearchClientError, "credential") as caught:
                    self.request(api)
            self.assertNotIn(key, str(caught.exception))
            self.assertNotIn(key.encode(), path.read_bytes())
            self.assertNotIn(content.encode(), path.read_bytes())
            with closing(sqlite3.connect(path)) as db:
                self.assertIsNone(db.execute("SELECT response_json FROM requests").fetchone()[0])

    def test_missing_key_and_credentials_in_input_do_not_call_transport(self):
        api = self.make(transport=None)
        with patch.dict(os.environ, {}, clear=True), patch.object(api, "_send") as send:
            with self.assertRaisesRegex(client.ResearchClientError, "not set"):
                self.request(api)
            send.assert_not_called()
        with patch.dict(os.environ, {"EW_API_KEY": "fake-test-secret"}), patch.object(api, "_send") as send:
            with self.assertRaisesRegex(client.ResearchClientError, "Credential"):
                self.request(api, {"text": "fake-test-secret"})
            send.assert_not_called()
        self.assertNotIn(b"fake-test-secret", self.path.read_bytes())

    def test_native_http_diagnostics_preserve_only_bounded_allowlisted_fields(self):
        body = {"id": "gen-diagnostic-1", "error": {"code": 403,
                "message": "The request is prohibited due to a violation of provider Terms Of Service.",
                "metadata": {"provider_name": "Google AI Studio", "error_type": "permission_denied",
                             "raw": "PRIVATE RAW", "flagged_input": "PRIVATE INPUT", "provider_code": "PRIVATE CODE"}}}
        stream = io.BytesIO(json.dumps(body).encode())
        error = HTTPError(client.ENDPOINT, 403, "PRIVATE REASON", {"Private": "PRIVATE HEADER"}, stream)
        api = self.make(transport=None)
        with patch.dict(os.environ, {"EW_API_KEY": "fake-test-secret"}), patch.object(api, "_send", side_effect=error):
            with self.assertRaisesRegex(client.ResearchClientError, "provider_terms_restriction"):
                self.request(api)
        expected = {"http_status": 403, "api_error_code": 403, "category": "provider_terms_restriction",
                    "response_kind": "json", "error_type": "permission_denied",
                    "provider": "google-ai-studio", "provider_request_id": "gen-diagnostic-1"}
        self.assertEqual(api.diagnostics()[0]["diagnostics"], expected)
        self.assertEqual(api.summary()["failure_categories"], {"provider_terms_restriction": 1})
        self.assertTrue(stream.closed)
        self.assertNotIn(b"PRIVATE", self.path.read_bytes())
        self.assertNotIn(b"Terms Of Service", self.path.read_bytes())
        self.assertNotIn(b"fake-test-secret", self.path.read_bytes())
        with self.assertRaises(client.UnresolvedRequestError):
            self.request(api)

    def test_injected_http_status_and_budget_category_are_retained(self):
        calls = []
        def bridge(payload):
            calls.append(1)
            return {"error": {"http_status": 403, "code": 403,
                    "metadata": {"limit_source": "openrouter_key_limit", "provider_name": "untrusted-user-text",
                                 "remedy_hint": "private instruction"}}}
        api = self.make(transport=bridge)
        with self.assertRaisesRegex(client.ResearchClientError, "budget_exhausted"):
            self.request(api)
        diagnostic = api.diagnostics()[0]["diagnostics"]
        self.assertEqual(diagnostic["http_status"], 403)
        self.assertEqual(diagnostic["api_error_code"], 403)
        self.assertEqual(diagnostic["limit_source"], "openrouter_key_limit")
        self.assertNotIn("provider", diagnostic)
        self.assertNotIn(b"untrusted-user-text", self.path.read_bytes())
        self.assertNotIn(b"private instruction", self.path.read_bytes())
        reserved = api.summary()["reserved_cost_usd"]
        resumed = self.make(transport=bridge)
        with self.assertRaises(client.UnresolvedRequestError):
            self.request(resumed)
        self.assertEqual(calls, [1])
        self.assertEqual(resumed.summary()["reserved_cost_usd"], reserved)
        self.assertEqual(resumed.diagnostics(), api.diagnostics())

    def test_legacy_injected_error_still_preserves_status(self):
        api = self.make(transport=lambda _: {"error": {"type": "HTTPError", "http_status": 403}})
        with self.assertRaises(client.ResearchClientError):
            self.request(api)
        self.assertEqual(api.diagnostics()[0]["diagnostics"], {
            "http_status": 403, "category": "forbidden", "response_kind": "json"})

    def test_injected_error_rejects_openrouter_credential_patterns_without_reading_environment(self):
        dummy_key = "sk-" "or-v1-offline-test-secret-123456789"
        api = self.make(transport=lambda _: {"error": {"http_status": 403,
            "metadata": {"raw": json.dumps({"echo": dummy_key})}}})
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(client.ResearchClientError, "credential"):
            self.request(api)
        self.assertEqual(api.diagnostics()[0]["diagnostics"]["category"], "credential_echo")
        self.assertNotIn(dummy_key.encode(), self.path.read_bytes())

    def test_malformed_non_json_and_oversized_http_bodies_remain_private(self):
        bodies = [(b'<html>PRIVATE access denied</html>', "unreadable_or_non_json"),
                  (b'{"error": PRIVATE}', "unreadable_or_non_json"),
                  (b'["PRIVATE"]', "invalid_json_shape"),
                  (b"PRIVATE" * 3000, "oversized")]
        for index, (body, kind) in enumerate(bodies):
            with self.subTest(kind=kind):
                path = Path(self.temp.name) / (str(index) + ".db")
                api = client.ResearchClient(path, "test/model")
                stream = io.BytesIO(body)
                error = HTTPError(client.ENDPOINT, 403, "PRIVATE", {}, stream)
                with patch.dict(os.environ, {"EW_API_KEY": "fake-test-secret"}), patch.object(api, "_send", side_effect=error):
                    with self.assertRaises(client.ResearchClientError):
                        self.request(api)
                diagnostic = api.diagnostics()[0]["diagnostics"]
                self.assertEqual(diagnostic, {"http_status": 403, "category": "forbidden", "response_kind": kind})
                self.assertTrue(stream.closed)
                self.assertNotIn(b"PRIVATE", path.read_bytes())
                self.assertEqual(api.summary()["calls_failed"], 1)
        tracker = unittest.mock.Mock()
        tracker.code = 403
        tracker.read.return_value = b"x" * (client.MAX_ERROR_BYTES + 1)
        self.assertEqual(client._http_error_diagnostics(tracker, None)["response_kind"], "oversized")
        tracker.read.assert_called_once_with(16 * 1024 + 1)
        tracker.close.assert_called_once_with()

    def test_http_credential_echo_is_rejected_even_nested_or_unicode_escaped(self):
        key = "fake-test-secret"
        encoded = ''.join('\\u%04x' % ord(c) for c in key)
        bodies = [key.encode(), json.dumps({"error": {"code": 403, "message": key}}).encode(),
                  ('{"error":{"code":403,"metadata":{"raw":"' + encoded + '"}}}').encode(),
                  json.dumps({"error": {"code": 403, "metadata": {"raw": '{"echo":"' + encoded + '"}'}}}).encode()]
        for index, body in enumerate(bodies):
            with self.subTest(index=index):
                path = Path(self.temp.name) / (str(index) + ".db")
                api = client.ResearchClient(path, "test/model")
                error = HTTPError(client.ENDPOINT, 403, "ignored", {}, io.BytesIO(body))
                with patch.dict(os.environ, {"EW_API_KEY": key}), patch.object(api, "_send", side_effect=error):
                    with self.assertRaisesRegex(client.ResearchClientError, "credential_echo") as caught:
                        self.request(api)
                self.assertNotIn(key, str(caught.exception))
                self.assertNotIn(key.encode(), path.read_bytes())
                diagnostic = api.diagnostics()[0]
                self.assertEqual(diagnostic["error_code"], "credential_echo")
                self.assertEqual(diagnostic["diagnostics"]["category"], "credential_echo")
                self.assertNotIn("provider", diagnostic["diagnostics"])

    def test_existing_ledger_migrates_without_budget_reset_or_new_call(self):
        api = self.make()
        original = self.request(api)
        reserved = api.summary()["reserved_cost_usd"]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE requests DROP COLUMN diagnostics_json")
        resumed = self.make()
        result = self.request(resumed)
        self.assertTrue(result["cached"])
        self.assertEqual(result["request_id"], original["request_id"])
        self.assertEqual(resumed.summary()["reserved_cost_usd"], reserved)
        self.assertEqual(resumed.summary()["calls_reserved"], 1)
        self.assertEqual(resumed.diagnostics(), [])
        self.assertEqual(len(self.calls), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT diagnostics_json FROM requests").fetchone()[0], "{}")

    def test_migration_preserves_failed_and_pending_attempts_without_reclassification(self):
        for index, interruption in enumerate((TimeoutError(), KeyboardInterrupt())):
            with self.subTest(interruption=type(interruption).__name__):
                path = Path(self.temp.name) / (str(index) + ".db")
                calls = []
                def fail(payload):
                    calls.append(1)
                    raise interruption
                api = client.ResearchClient(path, "test/model", transport=fail)
                expected = KeyboardInterrupt if isinstance(interruption, KeyboardInterrupt) else client.ResearchClientError
                with self.assertRaises(expected):
                    self.request(api)
                reserved = api.summary()["reserved_cost_usd"]
                status = api.diagnostics()[0]["status"]
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("ALTER TABLE requests DROP COLUMN diagnostics_json")
                resumed = client.ResearchClient(path, "test/model", transport=fail)
                with self.assertRaises(client.UnresolvedRequestError):
                    self.request(resumed)
                self.assertEqual(calls, [1])
                self.assertEqual(resumed.summary()["reserved_cost_usd"], reserved)
                self.assertEqual(resumed.diagnostics()[0]["status"], status)
                self.assertEqual(resumed.diagnostics()[0]["diagnostics"], {})
                self.assertEqual(resumed.summary()["failure_categories"],
                                 {"unspecified": 1} if status == "error" else {})


if __name__ == "__main__":
    unittest.main()
