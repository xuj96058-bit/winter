"""Offline provider-continuation, privacy and budget checks for the agent loop."""
from copy import deepcopy
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from early_winter.investment_agent_model import (
    InvestmentAgentModelError, ResponsesInvestmentAgentModel, MAX_REQUEST_BYTES,
)
from early_winter.workbench.research_api import Budget, BudgetExceeded
from early_winter.sector_transport import TransportError
from early_winter.investment_agent_model import _transport_fields


KEY = "fake-investment-agent-key"
TOOLS = [{"type": "function", "name": "lookup", "description": "Look up evidence.",
          "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                         "required": ["query"], "additionalProperties": False}}]
MESSAGES = [{"role": "system", "content": "Apply research methods."},
            {"role": "user", "content": "private-memory-excerpt-should-never-persist"}]


def tool_response(arguments='{"query":"demand evidence"}', *, status="completed"):
    return {"id": "resp_first", "status": status,
            "output": [{"type": "reasoning", "id": "rs_first", "encrypted_content": "opaque-private-continuation",
                        "summary": [{"type": "summary_text", "text": "private raw model reasoning"}]},
                       {"type": "function_call", "id": "fc_first", "call_id": "call_first",
                        "name": "lookup", "arguments": arguments}],
            "usage": {"input_tokens": 30, "output_tokens": 20}}


def final_response():
    return {"id": "resp_final", "status": "completed", "output": [
        {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "private-answer-does-not-belong-in-receipts"}]}],
        "usage": {"input_tokens": 45, "output_tokens": 30}}


class InvestmentAgentModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.budget = Budget(self.root / "budget.json", max_usd=5, max_requests=10, timeout_seconds=100)
        self.transport = Mock(return_value=tool_response())
        self.model = ResponsesInvestmentAgentModel(KEY, self.budget, self.root / "receipts", transport=self.transport)
        self.guard = patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden"))
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def call(self, messages=None, **kwargs):
        return self.model(messages=messages or deepcopy(MESSAGES), tools=deepcopy(TOOLS), **kwargs)

    def receipts(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in self.model.records.glob("*.json")]

    def test_two_turn_protocol_uses_encrypted_replay_and_correct_pairing(self):
        self.transport.side_effect = [tool_response(), final_response()]
        first = self.call()
        self.assertEqual(first["calls"], [{"name": "lookup", "arguments": {"query": "demand evidence"}, "call_id": "call_first"}])
        self.assertEqual(first["output"][0]["summary"], [])
        messages = [*MESSAGES, *first["output"], {"type": "function_call_output", "call_id": "call_first", "output": '{"evidence_id":"E1"}'}]
        final = self.call(messages)
        self.assertEqual(final["calls"], [])
        self.assertIn("private-answer", final["text"])
        payload = self.transport.call_args.args[1]
        self.assertEqual(payload["input"][2]["encrypted_content"], "opaque-private-continuation")
        self.assertEqual(payload["input"][-1]["call_id"], "call_first")
        self.assertEqual(payload["include"], ["reasoning.encrypted_content"])
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertFalse(payload["store"])
        self.assertFalse(payload["parallel_tool_calls"])
        self.assertEqual(self.budget.summary()["requests"], 2)
        self.assertEqual(self.budget.summary()["unknown_requests"], 0)

    def test_receipts_contain_no_memory_arguments_text_or_encrypted_reasoning(self):
        self.call()
        persisted = "\n".join(p.read_text(encoding="utf-8") for p in self.root.rglob("*.json"))
        for private in (KEY, MESSAGES[-1]["content"], "demand evidence", "opaque-private", "private raw"):
            self.assertNotIn(private, persisted)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue(receipt["request_submitted"])
        self.assertNotIn("request", receipt)
        self.assertNotIn("result", receipt)

    def test_prepare_is_network_and_budget_free(self):
        request = self.model.prepare_request(messages=MESSAGES, tools=TOOLS)
        self.assertEqual(request["model"], "gpt-6.1-sol")
        self.assertEqual(self.budget.summary()["requests"], 0)
        self.assertEqual(self.receipts(), [])
        self.transport.assert_not_called()

    def test_quote_keeps_ledger_unchanged_and_matches_actual_reservation(self):
        before = self.budget.path.read_bytes()
        quote = self.model.request_budget(messages=MESSAGES, tools=TOOLS, reserve_usd=0.4)
        self.assertTrue(quote["affordable"])
        self.assertEqual(quote["reserve_usd"], 0.4)
        self.assertEqual(quote["requests_left"], 10)
        self.assertEqual(self.budget.path.read_bytes(), before)
        self.assertEqual(self.receipts(), [])
        self.transport.assert_not_called()
        self.call()
        entry = json.loads(self.budget.path.read_text(encoding="utf-8"))["entries"][0]
        self.assertEqual(entry["reserved_usd"], quote["reservation_usd"])
        self.assertEqual(entry["input_ceiling"], quote["input_ceiling"])

    def test_62_sol_uses_cache_write_ceiling_and_records_provider_model(self):
        model = ResponsesInvestmentAgentModel(KEY, self.budget, self.model.records,
                                              model="gpt-6.2-sol", transport=self.transport)
        self.transport.return_value = {**tool_response(), "model": "gpt-6.2-sol-2026-12-01"}
        quote = model.request_budget(messages=MESSAGES, tools=TOOLS)
        self.assertEqual(quote["model"], "gpt-6.2-sol")
        self.assertEqual(quote["reservation_usd"],
                         (quote["input_ceiling"] * 5 + quote["output_ceiling"] * 10) / 1_000_000)
        model(messages=MESSAGES, tools=TOOLS)
        request = self.transport.call_args.args[1]
        self.assertEqual((request["model"], request["service_tier"]), ("gpt-6.2-sol", "default"))
        entry, = json.loads(self.budget.path.read_text(encoding="utf-8"))["entries"]
        self.assertEqual((entry["model"], entry["reserved_usd"]), ("gpt-6.2-sol", quote["reservation_usd"]))
        self.assertEqual(entry["charged_upper_usd"], (30 * 5 + 20 * 10) / 1_000_000)
        self.assertEqual(self.receipts()[0]["response_model"], "gpt-6.2-sol-2026-12-01")

    def test_preupgrade_61_ledger_keeps_its_price_source_and_settles_at_old_rate(self):
        payload = self.model.prepare_request(messages=MESSAGES, tools=TOOLS)
        identifier = self.budget.reserve(payload, "prior request")
        state = json.loads(self.budget.path.read_text(encoding="utf-8"))
        state["price_source"] = "https://developers.openai.com/api/docs/models/gpt-6.1-sol"
        state["price_date"] = "2026-11-16"
        del state["entries"][0]["input_upper_usd_per_million"]
        del state["entries"][0]["output_usd_per_million"]
        self.budget.path.write_text(json.dumps(state), encoding="utf-8")
        reopened = Budget(self.budget.path, **state["limits"])
        self.assertEqual(reopened.settle(identifier, {"input_tokens": 30, "output_tokens": 20}),
                         (30 * 2.5 + 20 * 10) / 1_000_000)
        self.assertEqual(reopened.summary()["price_source"], state["price_source"])
        self.assertEqual(reopened.summary()["price_date"], state["price_date"])

    def test_one_dollar_planning_protects_a_real_final_request(self):
        budget = Budget(self.root / "dollar.json", max_usd=1, max_requests=20)
        model = ResponsesInvestmentAgentModel(KEY, budget, self.root / "dollar_receipts", transport=self.transport)
        research = [{"role": "user", "content": "long case " * 9000}]
        final = [{"role": "user", "content": "verified facts and counterevidence " * 600}]
        # Earlier successful calls consumed $0.4087, as in the failed live run.
        payload = model.prepare_request(messages=[{"role": "user", "content": "x" * 100000}], tools=TOOLS)
        previous = budget.reserve(payload, "previous_completed")
        budget.settle(previous, {"input_tokens": 150000, "output_tokens": 3370})
        final_quote = model.request_budget(messages=final, tools=TOOLS)
        self.assertTrue(final_quote["affordable"])
        quote = model.request_budget(messages=research, tools=TOOLS,
                                     reserve_usd=final_quote["reservation_usd"])
        self.assertFalse(quote["affordable"])
        self.assertAlmostEqual(quote["remaining_usd"], 0.5913)
        self.assertEqual(budget.summary()["requests"], 1)
        self.transport.assert_not_called()

    def test_quote_blocks_unknown_outcomes_and_rejects_invalid_reserve(self):
        self.transport.side_effect = RuntimeError("provider outcome unknown")
        with self.assertRaises(InvestmentAgentModelError):
            self.call()
        quote = self.model.request_budget(messages=MESSAGES, tools=TOOLS)
        self.assertEqual(quote["unknown_requests"], 1)
        self.assertFalse(quote["affordable"])
        for reserve in (-1, float("nan"), float("inf"), True):
            with self.subTest(reserve=reserve), self.assertRaises(ValueError):
                self.model.request_budget(messages=MESSAGES, tools=TOOLS, reserve_usd=reserve)

    def test_completed_request_is_cached_in_memory_and_never_repaid_on_reopen(self):
        first = self.call()
        first["calls"][0]["arguments"]["query"] = "mutated"
        second = self.call()
        self.assertEqual(second["calls"][0]["arguments"]["query"], "demand evidence")
        self.assertEqual(self.transport.call_count, 1)
        self.model = ResponsesInvestmentAgentModel(KEY, self.budget, self.model.records, transport=self.transport)
        with self.assertRaisesRegex(InvestmentAgentModelError, "request_already_recorded"):
            self.call()
        self.assertEqual(self.transport.call_count, 1)

    def test_transport_failure_preserves_safe_status_and_drops_body(self):
        self.transport.side_effect = TransportError({"kind": "http_error", "http_status": 400,
            "error_code": "invalid_function_parameters", "param": "tools[2].parameters",
            "message": KEY + " private provider text", "response_id": "private-id"})
        with self.assertRaises(InvestmentAgentModelError) as exc:
            self.call()
        fields = {"kind": "http_error", "http_status": 400, "provider_code": "invalid_function_parameters",
                  "param": "tools[2].parameters"}
        self.assertEqual(exc.exception.transport_diagnostic, fields)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["error_code"], "http_error")
        self.assertEqual(receipt["transport_diagnostic"], fields)
        self.assertEqual(receipt["status"], "unresolved")
        self.assertEqual(self.transport.call_count, 1)
        self.assertNotIn("private", json.dumps(receipt))
        self.assertNotIn(KEY, json.dumps(receipt))

    def test_uncoded_stream_events_keep_only_a_recognized_failure_category(self):
        examples = {"You exceeded your current quota, PRIVATE": "quota_exhausted",
                    "The model PRIVATE does not exist": "model_unavailable",
                    "Invalid schema for function PRIVATE": "tool_schema_rejected",
                    "Too many concurrent requests for PRIVATE": "concurrency_limit",
                    "The server had an error while processing your request, PRIVATE": "internal_error",
                    "PRIVATE said something about insufficient quota": None}
        for message, category in examples.items():
            with self.subTest(category=category):
                fields = _transport_fields(TransportError({"kind": "server_error_event", "http_status": 200,
                    "message": message, "error_code": "PRIVATE unrecognized error code"}))
                self.assertEqual(fields.get("reported_category"), category)
                self.assertEqual(fields["provider_code"], "unrecognized")
                self.assertNotIn("PRIVATE", json.dumps(fields))

    def test_unknown_provider_failure_keeps_reservation_and_stops_new_requests(self):
        self.transport.side_effect = RuntimeError(KEY + " private remote body")
        with self.assertRaises(InvestmentAgentModelError) as failed:
            self.call()
        self.assertNotIn(KEY, str(failed.exception))
        self.assertEqual(self.budget.summary()["unknown_requests"], 1)
        self.assertGreater(self.budget.summary()["estimated_upper_usd"], 0)
        with self.assertRaisesRegex(InvestmentAgentModelError, "unresolved_request"):
            self.call([*MESSAGES, {"role": "user", "content": "changed request"}])
        self.assertEqual(self.transport.call_count, 1)
        self.assertNotIn(KEY, json.dumps(self.receipts()))

    def test_incomplete_response_settles_known_usage_without_executing_partial_call(self):
        self.transport.return_value = tool_response(status="incomplete")
        with self.assertRaisesRegex(InvestmentAgentModelError, "truncated"):
            self.call()
        self.assertEqual(self.budget.summary()["unknown_requests"], 0)
        self.assertEqual(self.budget.summary()["input_tokens"], 30)
        self.assertEqual(self.receipts()[0]["status"], "failed_known")

    def test_invalid_argument_schema_and_multiple_calls_are_rejected(self):
        cases = [tool_response('{"query":12}'), tool_response('{"query":"a","query":"b"}')]
        multiple = tool_response()
        multiple["output"].append({"type": "function_call", "call_id": "call_second", "name": "lookup", "arguments": '{"query":"q"}'})
        cases.append(multiple)
        for index, data in enumerate(cases):
            self.transport.return_value = data
            with self.assertRaises(InvestmentAgentModelError):
                self.call([*MESSAGES, {"role": "user", "content": str(index)}])
        self.assertEqual(self.budget.summary()["unknown_requests"], 0)

    def test_bad_continuation_and_missing_tool_result_never_submit(self):
        first = self.call()
        count = self.transport.call_count
        for tail in ([], [{"type": "function_call_output", "call_id": "wrong", "output": "x"}]):
            with self.assertRaises(InvestmentAgentModelError):
                self.call([*MESSAGES, *first["output"], *tail])
        self.assertEqual(self.transport.call_count, count)

    def test_credentials_in_context_or_response_are_not_persisted(self):
        with self.assertRaisesRegex(InvestmentAgentModelError, "credential_content"):
            self.call([{"role": "user", "content": KEY}])
        self.assertEqual(self.receipts(), [])
        self.transport.return_value = tool_response(json.dumps({"query": KEY}))
        with self.assertRaisesRegex(InvestmentAgentModelError, "credential_content"):
            self.call()
        self.assertNotIn(KEY, json.dumps(self.receipts()))

    def test_context_limit_never_reserves_or_submits(self):
        messages = [{"role": "user", "content": "x" * 40_000} for _ in range(3)]
        with self.assertRaisesRegex(InvestmentAgentModelError, "context_limit") as failed:
            self.call(messages)
        self.assertIs(type(failed.exception.excess_bytes), int)
        self.assertGreater(failed.exception.excess_bytes, 10_000)
        self.assertEqual(self.budget.summary()["requests"], 0)
        self.assertEqual(self.receipts(), [])
        self.transport.assert_not_called()

    def test_large_single_state_reports_exact_utf8_envelope_overflow_without_writes(self):
        # A state above the former 48k character guard must reach byte fitting.
        content = "私" * 50_000
        baseline = self.model.prepare_request(messages=[{"role": "user", "content": "x"}], tools=TOOLS)
        baseline_bytes = len(json.dumps(baseline, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
        expected = baseline_bytes - 1 + len(content.encode("utf-8")) - MAX_REQUEST_BYTES
        before = {str(p): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(InvestmentAgentModelError, "context_limit") as failed:
            self.call([{"role": "user", "content": content}])
        self.assertEqual(failed.exception.excess_bytes, expected)
        self.assertFalse(failed.exception.request_submitted)
        self.assertNotIn("私", str(failed.exception))
        after = {str(p): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(self.budget.summary()["requests"], 0)
        self.transport.assert_not_called()

    def test_single_state_above_old_guard_is_accepted_when_envelope_fits(self):
        request = self.model.prepare_request(messages=[{"role": "user", "content": "x" * 50_000}], tools=TOOLS)
        self.assertEqual(len(request["input"][0]["content"]), 50_000)
        self.assertEqual(request["max_output_tokens"], 8_000)
        self.assertEqual(self.budget.summary()["requests"], 0)
        self.assertEqual(self.receipts(), [])
        self.transport.assert_not_called()

    def test_overlarge_message_reports_numeric_overflow_and_malformed_stays_invalid(self):
        content = "字" * (MAX_REQUEST_BYTES + 1)
        with self.assertRaisesRegex(InvestmentAgentModelError, "context_limit") as failed:
            self.call([{"role": "user", "content": content}])
        self.assertEqual(failed.exception.excess_bytes, len(content.encode("utf-8")) - MAX_REQUEST_BYTES)
        for malformed in (None, {}, 123):
            with self.subTest(malformed=malformed), self.assertRaises(InvestmentAgentModelError) as invalid:
                self.call([{"role": "user", "content": malformed}])
            self.assertNotEqual(invalid.exception.code, "context_limit")
            self.assertIsNone(invalid.exception.excess_bytes)
        self.assertEqual(self.budget.summary()["requests"], 0)
        self.assertEqual(self.receipts(), [])
        self.transport.assert_not_called()

    def test_overflow_metadata_never_accepts_message_contents(self):
        for invalid in ("private-memory", True, 0, -1, 1.5):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                InvestmentAgentModelError("context_limit", excess_bytes=invalid)

    def test_budget_limit_is_proven_not_submitted(self):
        small = Budget(self.root / "small.json", max_usd=0.001)
        self.model = ResponsesInvestmentAgentModel(KEY, small, self.root / "small_receipts", transport=self.transport)
        with self.assertRaises(BudgetExceeded) as failed:
            self.call()
        self.assertFalse(failed.exception.request_submitted)
        self.assertEqual(self.receipts()[0]["status"], "not_submitted")
        self.assertEqual(small.summary()["requests"], 0)
        self.transport.assert_not_called()

    def test_pre_send_receipt_failure_does_not_charge_a_provider_request(self):
        from early_winter import investment_agent_model as module
        real_write = module.write_json
        count = [0]
        def fail_once(path, value):
            count[0] += 1
            if count[0] == 1:
                raise OSError("simulated local failure")
            return real_write(path, value)
        with patch.object(module, "write_json", side_effect=fail_once), self.assertRaises(InvestmentAgentModelError):
            self.call()
        self.assertEqual(self.budget.summary()["estimated_upper_usd"], 0)
        self.assertFalse(self.receipts()[0]["request_submitted"])
        self.transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
