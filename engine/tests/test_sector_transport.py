import io
import json
from http.client import IncompleteRead
import socket
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter import sector_transport as transport
from early_winter.workbench.chat import _usage


def event(kind, response=None, **extra):
    value = {"type": kind, **extra}
    if response is not None:
        value["response"] = response
    return ("event: " + kind + "\r\ndata: " + json.dumps(value, ensure_ascii=False) + "\r\n\r\n").encode("utf-8")


class FakeResponse:
    def __init__(self, chunks, *, status=200, after_read=None):
        self.chunks = list(chunks)
        self.status = status
        self.closed = False
        self.timeouts = []
        self.after_read = after_read
        self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=SimpleNamespace(settimeout=self.timeouts.append)))

    def getcode(self):
        return self.status

    def read1(self, size):
        chunk = self.chunks.pop(0) if self.chunks else b""
        if isinstance(chunk, Exception):
            raise chunk
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
            chunk = chunk[:size]
        if self.after_read:
            self.after_read()
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SectorTransportTests(unittest.TestCase):
    def setUp(self):
        # Every test must remain offline, including accidental default paths.
        self.network_guard = patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden in transport tests"))
        self.network_guard.start()
        self.addCleanup(self.network_guard.stop)

    def call(self, response, **kwargs):
        self.opener = FakeOpener(response)
        return transport.post_responses_stream(transport.RESPONSES_URL, {"model": "offline", "max_output_tokens": 100}, {"Authorization": "Bearer sk-test-sensitive-token"}, opener=self.opener, **kwargs)

    def completed(self, status="completed"):
        return {"id": "resp_test", "status": status, "output": [{"type": "function_call", "name": "submit_sector_research", "arguments": '{"說明":"已完成"}'}], "usage": {"input_tokens": 25, "output_tokens": 8, "total_tokens": 33}}

    def test_full_response_and_usage_survive_fragmented_utf8_stream(self):
        expected = self.completed()
        raw = b": heartbeat\r\n\r\n" + event("response.created", {"id": "resp_test", "status": "in_progress"}) + event("response.function_call_arguments.delta", delta="partial ignored") + event("response.completed", expected)
        response = FakeResponse([raw[n:n + 7] for n in range(0, len(raw), 7)])
        result = self.call(response)
        self.assertEqual(result, expected)
        self.assertEqual(_usage(result), expected["usage"])
        self.assertTrue(response.closed)
        request, timeout = self.opener.calls[0]
        self.assertTrue(json.loads(request.data)["stream"])
        self.assertEqual(request.full_url, transport.RESPONSES_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(timeout, 180)
        self.assertEqual(len(self.opener.calls), 1)

    def test_incomplete_and_failed_return_usage_without_retry(self):
        for status in ("incomplete", "failed"):
            with self.subTest(status=status):
                expected = self.completed(status)
                expected["error"] = {"code": "server_error", "message": "model failed"}
                result = self.call(FakeResponse([event("response." + status, expected)]))
                self.assertEqual(result, expected)
                self.assertEqual(_usage(result)["input_tokens"], 25)
                self.assertEqual(len(self.opener.calls), 1)

    def test_eof_preserves_response_id_but_not_partial_output(self):
        response = FakeResponse([event("response.created", {"id": "resp_test"}), event("response.output_text.delta", delta="private partial output")])
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response)
        self.assertEqual(raised.exception.diagnostic["kind"], "unexpected_eof")
        self.assertEqual(raised.exception.diagnostic["response_id"], "resp_test")
        self.assertNotIn("private", str(raised.exception.diagnostic))
        self.assertEqual(len(self.opener.calls), 1)

    def test_timeout_preserves_id_and_never_infers_usage(self):
        response = FakeResponse([event("response.created", {"id": "resp_test"}), socket.timeout("sk-test-sensitive-token")])
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response)
        self.assertEqual(raised.exception.diagnostic["kind"], "socket_timeout")
        self.assertEqual(raised.exception.diagnostic["response_id"], "resp_test")
        self.assertNotIn("usage", raised.exception.diagnostic)
        self.assertNotIn("sensitive", str(raised.exception.diagnostic))
        self.assertTrue(response.closed)

    def test_overall_deadline_reduces_next_socket_timeout(self):
        now = [0.0]
        response = FakeResponse([event("response.created", {"id": "resp_test"}), b": another heartbeat\n\n"], after_read=lambda: now.__setitem__(0, now[0] + 6))
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response, clock=lambda: now[0], overall_timeout=10)
        self.assertEqual(raised.exception.diagnostic["kind"], "overall_timeout")
        self.assertEqual(response.timeouts, [10, 4])

    def test_http_error_has_redacted_allowed_fields_only(self):
        secret = "sk-test-sensitive-token"
        raw = json.dumps({"error": {"code": "invalid_api_key", "param": "model", "message": "Bad " + secret + " and sk-other-secret and Bearer opaque-secret", "hidden": secret}, "headers": {"Authorization": secret}}).encode()
        error = HTTPError(transport.RESPONSES_URL, 401, secret, {"x-secret": secret}, io.BytesIO(raw))
        with self.assertRaises(transport.TransportError) as raised:
            self.call(error)
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic["http_status"], 401)
        self.assertEqual(diagnostic["error_code"], "invalid_api_key")
        self.assertEqual(diagnostic["param"], "model")
        self.assertIn("[REDACTED]", diagnostic["message"])
        self.assertEqual(set(diagnostic), {"kind", "http_status", "error_code", "param", "message", "response_id", "bytes_received"})
        for value in (secret, "sk-other-secret", "opaque-secret", "x-secret"):
            self.assertNotIn(value, str(diagnostic))
            self.assertNotIn(value, str(raised.exception))

    def test_error_event_preserves_code_and_known_id_safely(self):
        response = FakeResponse([event("response.created", {"id": "resp_test"}), event("error", code="rate_limit_exceeded", param=None, message="Bearer confidential")])
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response)
        self.assertEqual(raised.exception.diagnostic["response_id"], "resp_test")
        self.assertEqual(raised.exception.diagnostic["error_code"], "rate_limit_exceeded")
        self.assertNotIn("confidential", str(raised.exception.diagnostic))

    def test_size_limit_counts_comments_and_stops_before_next_read(self):
        response = FakeResponse([b":" + b"x" * 80, event("response.completed", self.completed())])
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response, max_bytes=64)
        self.assertEqual(raised.exception.diagnostic["kind"], "response_too_large")
        self.assertEqual(raised.exception.diagnostic["bytes_received"], 64)
        self.assertTrue(response.closed)

    def test_malformed_events_and_done_are_not_success(self):
        for raw, kind in ((b"data: {broken\n\n", "invalid_event_json"), (b"data: [DONE]\n\n", "missing_terminal_response"), (b"data: []\n\n", "invalid_event_shape"), (b"data: \xff\n\n", "invalid_event_encoding"), (event("response.completed", {"id": "resp_test", "status": "incomplete"}), "invalid_terminal_response")):
            with self.subTest(kind=kind), self.assertRaises(transport.TransportError) as raised:
                self.call(FakeResponse([raw]))
            self.assertEqual(raised.exception.diagnostic["kind"], kind)

    def test_multiline_data_and_final_event_without_blank_line(self):
        raw = b'event: response.completed\ndata: {"type":"response.completed",\ndata: "response":{"id":"resp_test","status":"completed","usage":{"input_tokens":1}}}'
        self.assertEqual(self.call(FakeResponse([raw]))["usage"], {"input_tokens": 1})

    def test_response_identity_cannot_change(self):
        raw = event("response.created", {"id": "resp_other"}) + event("response.completed", self.completed())
        with self.assertRaises(transport.TransportError) as raised:
            self.call(FakeResponse([raw]))
        self.assertEqual(raised.exception.diagnostic["kind"], "response_id_changed")

    def test_fixed_endpoint_and_limits_reject_before_open(self):
        opener = FakeOpener(FakeResponse([]))
        with self.assertRaises(ValueError):
            transport.post_responses_stream("https://other.example/v1/responses", {}, {}, opener=opener)
        for limits in ({"max_bytes": transport.MAX_BYTES + 1}, {"socket_timeout": 181}, {"overall_timeout": 361}, {"overall_timeout": float("nan")}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                transport.post_responses_stream(transport.RESPONSES_URL, {}, {}, opener=opener, **limits)
        self.assertEqual(opener.calls, [])

    def test_default_opener_has_redirect_blocker(self):
        opener = FakeOpener(FakeResponse([event("response.completed", self.completed())]))
        with patch.object(transport, "build_opener", return_value=opener) as builder:
            transport.post_responses_stream(transport.RESPONSES_URL, {"model": "offline", "max_output_tokens": 100}, {})
        handler = builder.call_args.args[0]
        self.assertIsInstance(handler, transport._NoRedirect)
        self.assertIsNone(handler.redirect_request(None, None, 302, "redirect", {}, "https://other.example"))

    def test_connection_error_is_safe_and_single_attempt(self):
        with self.assertRaises(transport.TransportError) as raised:
            self.call(URLError("Bearer secret-value sk-secret"))
        self.assertEqual(raised.exception.diagnostic["kind"], "connection_error")
        self.assertNotIn("secret", str(raised.exception.diagnostic))
        self.assertEqual(len(self.opener.calls), 1)

    def test_interrupted_chunked_http_retains_response_id(self):
        response = FakeResponse([event("response.created", {"id": "resp_test"}), IncompleteRead(b"private model output", 30)])
        with self.assertRaises(transport.TransportError) as raised:
            self.call(response)
        self.assertEqual(raised.exception.diagnostic["kind"], "interrupted_http_stream")
        self.assertEqual(raised.exception.diagnostic["response_id"], "resp_test")
        self.assertNotIn("private", str(raised.exception.diagnostic))

    def test_invalid_type_cannot_escape_safe_diagnostic(self):
        with self.assertRaises(transport.TransportError) as raised:
            self.call(FakeResponse([b'data: {"type": {"bad": "value"}}\n\n']))
        self.assertEqual(raised.exception.diagnostic["kind"], "invalid_event_shape")

    def test_actual_adapter_settles_incomplete_usage_and_never_retries(self):
        from early_winter.sector_service import SectorModel
        from early_winter.workbench.research_api import Budget
        expected = self.completed("incomplete")
        opener = FakeOpener(FakeResponse([event("response.incomplete", expected)]))
        with tempfile.TemporaryDirectory() as folder:
            budget = Budget(Path(folder) / "budget.json", max_usd=1)
            model = SectorModel("fake-credential", budget, Path(folder) / "calls", transport=partial(transport.post_responses_stream, opener=opener))
            args = dict(stage="discover", payload={}, schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False})
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    model(**args)
            receipt = json.loads(next((Path(folder) / "calls").glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "failed_known")
            self.assertEqual(receipt["response_id"], "resp_test")
            self.assertEqual(receipt["usage"], expected["usage"])
            self.assertEqual(budget.summary()["unknown_requests"], 0)
            self.assertEqual(len(opener.calls), 1)

    def test_actual_adapter_persists_safe_unknown_and_blocks_next_request(self):
        from early_winter.sector_service import SectorModel
        from early_winter.workbench.research_api import Budget
        opener = FakeOpener(FakeResponse([event("response.created", {"id": "resp_test"})]))
        with tempfile.TemporaryDirectory() as folder:
            budget = Budget(Path(folder) / "budget.json", max_usd=1)
            model = SectorModel("fake-credential", budget, Path(folder) / "calls", transport=partial(transport.post_responses_stream, opener=opener))
            schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
            with self.assertRaises(RuntimeError):
                model(stage="discover", payload={}, schema=schema)
            with self.assertRaises(RuntimeError):
                model(stage="discover", payload={"different": True}, schema=schema)
            receipt = json.loads(next((Path(folder) / "calls").glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "unresolved")
            self.assertEqual(receipt["transport_diagnostic"]["response_id"], "resp_test")
            self.assertEqual(receipt["transport_diagnostic"]["kind"], "unexpected_eof")
            self.assertNotIn("fake-credential", json.dumps(receipt))
            self.assertEqual(budget.summary()["unknown_requests"], 1)
            self.assertEqual(len(opener.calls), 1)


if __name__ == "__main__":
    unittest.main()
