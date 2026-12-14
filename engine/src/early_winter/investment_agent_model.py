"""One bounded, stateless Responses turn for autonomous investment research.

Only hashes and accounting metadata are durable. Memory excerpts, tool arguments,
model text and encrypted continuation items stay in memory, so revoking a memory
does not leave a second transcript copy in provider request receipts.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from .sector_transport import TransportError, post_responses_stream
from .workbench import task_model
from .workbench.chat import _usage
from .workbench.research_api import BudgetExceeded, RATES, _safe_storage_path, provider_response_identity, write_json


MAX_REQUEST_BYTES = 110_000
MAX_OUTPUT_TOKENS = 8_000
MAX_MESSAGES = 180


_ERROR_SIGNATURES = (
    ("quota_exhausted", r"(?:you (?:have )?exceeded your current quota|billing hard limit (?:has been )?reached|insufficient quota)\b"),
    ("concurrency_limit", r"(?:too many concurrent requests|concurrent request limit (?:reached|exceeded)|maximum number of concurrent requests)\b"),
    ("rate_limited", r"(?:rate limit (?:reached|exceeded)|too many requests[.:]?$)"),
    ("model_unavailable", r"(?:the model .{1,100} does not exist|model .{1,100} (?:is not available|is not supported|was not found))\b"),
    ("tool_schema_rejected", r"(?:invalid schema for (?:function|tool)|invalid (?:function|tool) (?:parameters|schema))\b"),
    ("internal_error", r"(?:an internal server error occurred\b|internal server error[.:]?$|the server had an error (?:while )?processing your request\b)"),
)


def _transport_fields(error):
    """Project protocol labels only. Messages and other arbitrary server text may echo private input."""
    diagnostic = error.diagnostic
    allowed_kinds = {"http_error", "server_error_event", "overall_timeout", "socket_timeout", "connection_error",
                     "response_too_large", "unexpected_eof", "interrupted_http_stream", "missing_terminal_response",
                     "invalid_event_json", "invalid_event_shape", "response_id_changed", "invalid_terminal_response",
                     "invalid_event_encoding", "invalid_stream_bytes"}
    kind = diagnostic.get("kind")
    fields = {"kind": kind if kind in allowed_kinds else "transport_error"}
    status = diagnostic.get("http_status")
    if type(status) is int and 100 <= status <= 599:
        fields["http_status"] = status
    provider_code = diagnostic.get("error_code")
    if provider_code in {"invalid_api_key", "invalid_json_schema", "invalid_function_parameters", "invalid_value",
                         "invalid_request_error", "unsupported_value", "unsupported_parameter", "context_length_exceeded",
                         "model_not_found", "insufficient_quota", "rate_limit_exceeded", "permission_denied",
                         "server_error", "internal_server_error", "service_unavailable", "engine_overloaded",
                         "model_not_supported", "too_many_requests", "concurrent_requests_exceeded",
                         "billing_hard_limit_reached", "missing_required_parameter"}:
        fields["provider_code"] = provider_code
    else:
        if provider_code:
            fields["provider_code"] = "unrecognized"
        message = diagnostic.get("message")
        if isinstance(message, str):
            for category, signature in _ERROR_SIGNATURES:
                if re.match(signature, message.strip(), re.I):
                    fields["reported_category"] = category
                    break
    param = diagnostic.get("param")
    if isinstance(param, str) and re.fullmatch(
            r"(?:input|tools|model|reasoning|tool_choice|include|service_tier|stream|max_output_tokens|parallel_tool_calls|store)"
            r"(?:(?:\[\d{1,4}\]|\.\d{1,4})|\.(?:parameters|properties|items|required|name|function|"
            r"type|content|role|effort|strict|enum|additionalProperties))*", param):
        fields["param"] = param
    return fields


class InvestmentAgentModelError(RuntimeError):
    """Fixed error codes only; no provider body, arguments or exception strings."""

    def __init__(self, code, *, usage=None, request_submitted=False, excess_bytes=None, transport_diagnostic=None):
        if excess_bytes is not None and (type(excess_bytes) is not int or excess_bytes < 1):
            raise ValueError("Context overflow size must be a positive integer.")
        self.code = code
        self.usage = dict(usage or {})
        self.request_submitted = request_submitted
        self.excess_bytes = excess_bytes
        self.transport_diagnostic = transport_diagnostic
        super().__init__("Investment research model: " + code)


def _dump(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        raise InvestmentAgentModelError("invalid_request") from None


def _history_text(value, *, empty=False):
    """Capacity failures carry only their size, not private message contents."""
    if isinstance(value, str) and len(value) > MAX_REQUEST_BYTES:
        raise InvestmentAgentModelError("context_limit",
            excess_bytes=max(1, len(value.encode("utf-8")) - MAX_REQUEST_BYTES))
    return task_model._string(value, MAX_REQUEST_BYTES, "request_shape", empty=empty)


def _history(messages):
    """Validate Responses-native replay, including every tool-result pairing."""
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise InvestmentAgentModelError("invalid_history")
    result, pending, seen = [], None, set()
    for item in messages:
        if not isinstance(item, dict):
            raise InvestmentAgentModelError("invalid_history")
        kind = item.get("type")
        if kind == "function_call_output":
            if pending is None or item.get("call_id") != pending:
                raise InvestmentAgentModelError("invalid_tool_continuation")
            output = _history_text(item.get("output"), empty=True)
            result.append({"type": kind, "call_id": pending, "output": output})
            pending = None
        elif pending is not None:
            raise InvestmentAgentModelError("missing_tool_result")
        elif kind == "function_call":
            call_id = task_model._id(item.get("call_id"), "request_shape")
            if call_id in seen:
                raise InvestmentAgentModelError("duplicate_call_id")
            name = item.get("name")
            if not isinstance(name, str) or not task_model._NAME.fullmatch(name):
                raise InvestmentAgentModelError("invalid_history")
            saved = {"type": kind, "call_id": call_id, "name": name,
                     "arguments": _dump(task_model._arguments(item.get("arguments")))}
            if item.get("id"):
                saved["id"] = task_model._id(item["id"], "request_shape")
            result.append(saved)
            pending = call_id
            seen.add(call_id)
        elif kind == "reasoning":
            result.append(task_model._reasoning(item))
        elif item.get("role") in {"system", "developer", "user", "assistant"}:
            role, content = item["role"], item.get("content")
            if isinstance(content, list) and role == "assistant":
                # Provider output messages are reduced to public assistant text.
                if not content or any(not isinstance(b, dict) or b.get("type") != "output_text" for b in content):
                    raise InvestmentAgentModelError("invalid_history")
                content = "\n".join(_history_text(b.get("text")) for b in content)
            content = _history_text(content, empty=role == "assistant")
            result.append({"role": role, "content": content})
        else:
            raise InvestmentAgentModelError("invalid_history")
    if pending is not None:
        raise InvestmentAgentModelError("missing_tool_result")
    if result[-1].get("role") not in {"user", "system", "developer"} and result[-1].get("type") != "function_call_output":
        raise InvestmentAgentModelError("invalid_history_end")
    return result


def _result(data, names, definitions, model):
    """Reuse the tested provider protocol parser; retain encrypted replay only."""
    if not isinstance(data, dict):
        raise InvestmentAgentModelError("invalid_response")
    parsed = task_model._responses_result(data, names, model)
    calls, texts, output = [], [], []
    for item in data["output"]:
        kind = item["type"]
        if kind == "reasoning":
            if item.get("encrypted_content"):
                output.append(task_model._reasoning(item))
        elif kind == "function_call":
            args = task_model._arguments(item["arguments"])
            # A completed submit_conclusion call is a draft. The investment runtime validates
            # its fields and references and can return precise feedback for the next turn.
            if item["name"] != "submit_conclusion":
                from jsonschema import validate
                definition = next(d for d in definitions if d["name"] == item["name"])
                validate(args, definition["parameters"])
            call = {"name": item["name"], "arguments": args, "call_id": item["call_id"]}
            calls.append(call)
            replay = {"type": kind, **call, "arguments": _dump(args)}
            if item.get("id"):
                replay["id"] = task_model._id(item["id"])
            output.append(replay)
        elif kind == "message":
            text = "\n".join(b["text"] for b in item["content"])
            texts.append(text)
            output.append({"role": "assistant", "content": text})
    if parsed["kind"] == "final" and not texts:
        raise InvestmentAgentModelError("empty_response")
    return {"output": output, "calls": calls, "text": "\n".join(texts)}


class ResponsesInvestmentAgentModel:
    """Use existing model/pricing/transport; each invocation sends at most once."""

    supports_analyst_tools = True

    def __init__(self, api_key, budget, records, *, model="gpt-6.1-sol", transport=None,
                 max_output_tokens=MAX_OUTPUT_TOKENS):
        if (not isinstance(model, str) or model not in RATES or not isinstance(api_key, str) or not api_key
                or len(api_key) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in api_key)):
            raise ValueError("A priced research model and an in-memory API credential are required")
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise ValueError("Invalid research output limit")
        self._key, self.budget, self.model = api_key, budget, model
        self.max_output_tokens = max_output_tokens
        self.transport = transport or post_responses_stream
        self.records = _safe_storage_path(records)
        self.records.mkdir(parents=True, exist_ok=True)
        self._completed = {}

    def prepare_request(self, *, messages, tools, tool_choice="auto"):
        """No request, file write or budget mutation; excerpts remain in memory."""
        try:
            definitions, names = ([], set()) if tools == [] and tool_choice == "none" else task_model._definitions(tools)
            history = _history(messages)
        except task_model.TaskModelError as exc:
            raise InvestmentAgentModelError(exc.code) from None
        if tool_choice not in ("auto", "required", "none"):
            if not isinstance(tool_choice, dict) or set(tool_choice) != {"type", "name"} or tool_choice.get("type") != "function" or tool_choice.get("name") not in names:
                raise InvestmentAgentModelError("invalid_tool_choice")
        request = {"model": self.model, "input": history, "tools": definitions,
                   "tool_choice": deepcopy(tool_choice), "parallel_tool_calls": False,
                   "store": False, "stream": True, "include": ["reasoning.encrypted_content"],
                   "reasoning": {"effort": "low"}, "service_tier": "default",
                   "max_output_tokens": self.max_output_tokens}
        encoded = _dump(request)
        if self._key in encoded:
            raise InvestmentAgentModelError("credential_content")
        excess_bytes = len(encoded.encode("utf-8")) - MAX_REQUEST_BYTES
        if excess_bytes > 0:
            raise InvestmentAgentModelError("context_limit", excess_bytes=excess_bytes)
        return request

    def request_budget(self, *, messages, tools, tool_choice="auto", reserve_usd=0.0):
        """Quote a concrete provider envelope without a request or reservation.

        The runner can quote its actual final-delivery envelope first, then hold
        that amount while deciding whether another exploratory turn is useful.
        No private prompt or tool arguments are persisted by this operation.
        """
        request = self.prepare_request(messages=messages, tools=tools, tool_choice=tool_choice)
        return self.budget.quote(request, reserve_usd=reserve_usd)

    def __call__(self, *, messages, tools, tool_choice="auto"):
        request = self.prepare_request(messages=messages, tools=tools, tool_choice=tool_choice)
        identifier = hashlib.sha256(_dump(request).encode("utf-8")).hexdigest()
        if identifier in self._completed:
            return deepcopy(self._completed[identifier])
        path = _safe_storage_path(self.records / (identifier + ".json"))
        if path.exists():
            raise InvestmentAgentModelError("request_already_recorded")
        if self.budget.summary()["unknown_requests"]:
            raise InvestmentAgentModelError("unresolved_request")
        # No request/response text is ever written, even on failures.
        receipt = {"version": 1, "request_sha256": identifier, "model": self.model,
                   "status": "preparing", "request_submitted": False,
                   "created_at": datetime.now(timezone.utc).isoformat()}
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump(receipt, stream)
        except FileExistsError:
            raise InvestmentAgentModelError("request_already_recorded") from None
        reservation, usage, submitted, settled = None, None, False, False
        try:
            reservation = self.budget.reserve(request, "investment_agent_turn")
            receipt.update(budget_request_id=reservation, status="submitted", request_submitted=True)
            write_json(path, receipt)
            submitted = True
            data = self.transport("https://api.openai.com/v1/responses", request,
                                  {"Authorization": "Bearer " + self._key})
            metadata, conflict = provider_response_identity(data, self.model, self._key)
            receipt.update(metadata)
            if conflict:
                # Reported token counts cannot settle a different tariff.
                raise InvestmentAgentModelError(conflict)
            usage = _usage(data) if isinstance(data, dict) else None
            result = _result(data, {d["name"] for d in request["tools"]}, request["tools"], self.model)
            if self._key in _dump(result):
                raise InvestmentAgentModelError("credential_content")
            result.update(usage=dict(usage or {}), request_id=identifier)
            self.budget.settle(reservation, usage)
            settled = True
            receipt.update(status="completed", usage=dict(usage or {}))
            # IDs are optional metadata; accept only protocol identifiers.
            response_id = data.get("id")
            if isinstance(response_id, str) and task_model._IDENTIFIER.fullmatch(response_id) and self._key not in response_id:
                receipt["response_id"] = response_id
            write_json(path, receipt)
        except Exception as exc:
            known = isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("input_tokens", "output_tokens"))
            if reservation is not None and not settled:
                self.budget.settle(reservation, usage if submitted else {"input_tokens": 0, "output_tokens": 0}, failed=True)
            diagnostic = None
            if isinstance(exc, TransportError):
                diagnostic = _transport_fields(exc)
                receipt["transport_diagnostic"] = diagnostic
                code = diagnostic["kind"]
            elif isinstance(exc, (task_model.TaskModelError, InvestmentAgentModelError)):
                code = exc.code
            else:
                code = "budget_exceeded" if isinstance(exc, BudgetExceeded) else "provider_or_validation_error"
            receipt.update(status="not_submitted" if not submitted else "failed_known" if known else "unresolved",
                           request_submitted=submitted, error_code=code)
            if known:
                receipt["usage"] = usage
            write_json(path, receipt)
            if isinstance(exc, BudgetExceeded) and not submitted:
                exc.request_submitted = False
                raise
            raise InvestmentAgentModelError(code, usage=usage, request_submitted=submitted,
                                           transport_diagnostic=diagnostic) from None
        self._completed[identifier] = deepcopy(result)
        return deepcopy(result)
