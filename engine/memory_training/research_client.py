"""Single-attempt OpenRouter JSON calls with a durable, conservative budget.

An injected ``transport(payload: dict) -> dict`` receives no credentials and
returns the OpenRouter response envelope. Injected and real ledgers cannot mix.
Reservations are never refunded, even after a successful inexpensive response.
The ledger stores hashes, validated output and allowlisted usage, never prompts,
HTTP headers, raw provider errors, or credentials. It is local trusted state;
deleting/editing a ledger is outside the resumption/budget guarantee.
"""
from __future__ import annotations

from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
TIMEOUT_SECONDS = 60
# Official units/keys: USD per million prompt/completion tokens, not per token.
# https://openrouter.ai/docs/guides/routing/provider-selection#max-price
PROMPT_USD_PER_MILLION = 1
COMPLETION_USD_PER_MILLION = 4
WRAPPER_TOKEN_ALLOWANCE = 4096
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MICRO_USD = 1_000_000


class ResearchClientError(RuntimeError):
    """A safe error message containing no provider-controlled text."""


class BudgetExceeded(ResearchClientError):
    pass


class UnresolvedRequestError(ResearchClientError):
    pass


class SchemaValidationError(ResearchClientError):
    pass


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _json(text):
    def constant(_):
        raise ValueError("Non-finite JSON number")

    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("Duplicate JSON member")
            obj[key] = value
        return obj

    return json.loads(text, parse_constant=constant, object_pairs_hook=pairs)


def _positive_int(value):
    return type(value) is int and value > 0


def _number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


_SCHEMA_KEYS = {
    "type", "properties", "required", "additionalProperties", "items",
    "minItems", "maxItems", "uniqueItems", "minLength", "maxLength",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "enum", "const", "anyOf", "oneOf", "allOf", "title", "description", "pattern",
    "$schema", "default", "examples",
}
_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


def _check_schema(schema, depth=0):
    """Reject unsupported constraints instead of pretending to validate them."""
    bad = not isinstance(schema, dict) or depth > 30
    if bad or set(schema) - _SCHEMA_KEYS:
        raise SchemaValidationError("Unsupported or invalid JSON schema.")
    if "type" in schema:
        types = schema["type"]
        types = types if isinstance(types, list) else [types]
        if not types or any(not isinstance(t, str) or t not in _TYPES for t in types):
            raise SchemaValidationError("Invalid JSON schema type.")
    props = schema.get("properties", {})
    if not isinstance(props, dict) or any(not isinstance(k, str) for k in props):
        raise SchemaValidationError("Invalid JSON schema properties.")
    for sub in props.values():
        _check_schema(sub, depth + 1)
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
        raise SchemaValidationError("Invalid JSON schema required fields.")
    additional = schema.get("additionalProperties", True)
    if isinstance(additional, dict):
        _check_schema(additional, depth + 1)
    elif type(additional) is not bool:
        raise SchemaValidationError("Invalid JSON schema additionalProperties.")
    if "items" in schema:
        _check_schema(schema["items"], depth + 1)
    for key in ("minItems", "maxItems", "minLength", "maxLength"):
        if key in schema and (type(schema[key]) is not int or schema[key] < 0):
            raise SchemaValidationError("Invalid JSON schema length constraint.")
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if key in schema and not _number(schema[key]):
            raise SchemaValidationError("Invalid JSON schema numeric constraint.")
    if "uniqueItems" in schema and type(schema["uniqueItems"]) is not bool:
        raise SchemaValidationError("Invalid JSON schema uniqueItems.")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise SchemaValidationError("Invalid JSON schema enum.")
    if "pattern" in schema and schema["pattern"] != "^[^0-9]*$":
        raise SchemaValidationError("Only the ASCII-digit exclusion JSON schema pattern is supported.")
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            subs = schema[key]
            if not isinstance(subs, list) or not subs:
                raise SchemaValidationError("Invalid JSON schema alternatives.")
            for sub in subs:
                _check_schema(sub, depth + 1)


def _matches(value, schema):
    checks = {
        "object": isinstance(value, dict), "array": isinstance(value, list),
        "string": isinstance(value, str), "number": _number(value),
        "integer": type(value) is int or (type(value) is float and value.is_integer()),
        "boolean": type(value) is bool, "null": value is None,
    }
    types = schema.get("type", list(_TYPES))
    types = types if isinstance(types, list) else [types]
    if not any(checks[t] for t in types):
        return False
    # JSON booleans must not compare equal to numbers (Python's True == 1).
    def equal(a, b):
        if isinstance(a, bool) != isinstance(b, bool):
            return False
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
        return a == b
    if "enum" in schema and not any(equal(value, option) for option in schema["enum"]):
        return False
    if "const" in schema and not equal(value, schema["const"]):
        return False
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            results = [_matches(value, s) for s in schema[key]]
            if ((key == "anyOf" and not any(results)) or
                    (key == "oneOf" and sum(results) != 1) or
                    (key == "allOf" and not all(results))):
                return False
    if isinstance(value, dict):
        props = schema.get("properties", {})
        if any(k not in value for k in schema.get("required", [])):
            return False
        for key, item in value.items():
            sub = props.get(key, schema.get("additionalProperties", True))
            if sub is False or (isinstance(sub, dict) and not _matches(item, sub)):
                return False
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", math.inf):
            return False
        if "items" in schema and not all(_matches(item, schema["items"]) for item in value):
            return False
        if schema.get("uniqueItems") and any(equal(item, old) for i, item in enumerate(value) for old in value[:i]):
            return False
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", math.inf):
            return False
        # This sole supported pattern needs no arbitrary regular-expression
        # execution and accepts newlines as ordinary non-digit characters.
        if schema.get("pattern") == "^[^0-9]*$" and any("0" <= char <= "9" for char in value):
            return False
    if _number(value):
        if value < schema.get("minimum", -math.inf) or value > schema.get("maximum", math.inf):
            return False
        if value <= schema.get("exclusiveMinimum", -math.inf) or value >= schema.get("exclusiveMaximum", math.inf):
            return False
    return True


def _safe_usage(raw):
    """Allowlist documented fields; unknown strings and provider details vanish."""
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if type(raw.get(key)) is int and raw[key] >= 0:
            result[key] = raw[key]
    if _number(raw.get("cost")) and raw["cost"] >= 0:
        result["cost"] = raw["cost"]
    if type(raw.get("is_byok")) is bool:
        result["is_byok"] = raw["is_byok"]
    groups = {
        "prompt_tokens_details": ("cached_tokens", "cache_write_tokens", "audio_tokens", "video_tokens"),
        "completion_tokens_details": ("reasoning_tokens", "audio_tokens", "image_tokens"),
        "cost_details": ("upstream_inference_cost", "upstream_inference_prompt_cost",
                         "upstream_inference_completions_cost", "server_tool_cost"),
    }
    for group, keys in groups.items():
        if isinstance(raw.get(group), dict):
            values = {}
            for key in keys:
                value = raw[group].get(key)
                valid = _number(value) if group == "cost_details" else type(value) is int
                if valid and value >= 0:
                    values[key] = value
            if values:
                result[group] = values
    return result


_ERROR_TYPES = {
    "authentication", "permission_denied", "payment_required", "rate_limit_exceeded",
    "provider_overloaded", "provider_unavailable", "invalid_request", "invalid_prompt",
    "not_found", "precondition_failed", "payload_too_large", "unprocessable",
    "content_policy_violation", "refusal", "context_length_exceeded", "max_tokens_exceeded",
    "token_limit_exceeded", "string_too_long", "timeout", "server", "unmapped",
}
_LIMIT_SOURCES = {"openrouter_guardrail_budget", "openrouter_workspace_budget", "openrouter_key_limit",
                  "openrouter_in_flight_budget"}
_PROVIDERS = {
    "google", "google-ai-studio", "google-vertex", "google-vertex-ai", "openai", "azure",
    "anthropic", "amazon-bedrock", "bedrock", "fireworks", "deepinfra", "together", "together-ai",
    "groq", "cerebras", "nebius", "parasail", "nvidia", "sambanova", "xai", "x-ai", "deepseek",
    "novita", "cloudflare",
}
_CREDENTIAL_LIKE = re.compile(r"sk-or-v1-[A-Za-z0-9_-]{16,}")


def _contains_secret(value, key, depth=0):
    """Inspect decoded JSON, including nested/escaped provider error strings."""
    if depth > 8:
        return False
    if isinstance(value, dict):
        return any(_contains_secret(k, key, depth + 1) or _contains_secret(v, key, depth + 1)
                   for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_secret(v, key, depth + 1) for v in value)
    if isinstance(value, str):
        if (key and key in value) or _CREDENTIAL_LIKE.search(value):
            return True
        decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), value)
        if (key and key in decoded) or _CREDENTIAL_LIKE.search(decoded):
            return True
        if value.lstrip().startswith(('"', '{', '[')):
            try:
                parsed = _json(value)
            except (ValueError, TypeError, RecursionError):
                return False
            return parsed != value and _contains_secret(parsed, key, depth + 1)
    return False


def _safe_error_diagnostics(body, http_status=None, key=None, response_kind="json"):
    """Keep only fixed categories, numeric codes and allowlisted identifiers.

    No message, raw body, flagged input, pattern, remedy text or header survives.
    Official vocabulary: https://openrouter.ai/docs/api_reference/errors-and-debugging
    """
    result = {"category": "provider_error", "response_kind": response_kind}
    error = body.get("error", {}) if isinstance(body, dict) else {}
    error = error if isinstance(error, dict) else {}
    if http_status is None:
        http_status = error.get("http_status")  # sanitized bridge envelope
    if type(http_status) is int and 100 <= http_status <= 599:
        result["http_status"] = http_status
    api_code = error.get("code")
    if type(api_code) is int and 100 <= api_code <= 599:
        result["api_error_code"] = api_code
    if _contains_secret(body, key):
        result["category"] = "credential_echo"
        return result
    effective_code = result.get("api_error_code", result.get("http_status"))
    result["category"] = {
        400: "invalid_request", 401: "authentication_error", 402: "insufficient_credits",
        403: "forbidden", 404: "no_provider_or_model", 408: "timeout", 429: "rate_limited",
        500: "server_error", 502: "provider_unavailable", 503: "provider_unavailable",
    }.get(effective_code, "provider_error")
    metadata = error.get("metadata", {})
    metadata = metadata if isinstance(metadata, dict) else {}
    error_type = metadata.get("error_type")
    if isinstance(error_type, str) and error_type in _ERROR_TYPES:
        result["error_type"] = error_type
        result["category"] = {"permission_denied": "forbidden", "payment_required": "insufficient_credits",
                              "authentication": "authentication_error", "rate_limit_exceeded": "rate_limited"}.get(error_type, error_type)
    limit_source = metadata.get("limit_source")
    if isinstance(limit_source, str) and limit_source in _LIMIT_SOURCES:
        result.update(limit_source=limit_source, category="budget_exhausted")
    message = error.get("message")
    if isinstance(message, str):
        normalized = " ".join(message.lower().split()).rstrip(".")
        if normalized == "the request is prohibited due to a violation of provider terms of service":
            result["category"] = "provider_terms_restriction"
        elif normalized.startswith("budget limit exceeded"):
            result["category"] = "budget_exhausted"
    provider = metadata.get("provider_name")
    if isinstance(provider, str) and len(provider) <= 80:
        slug = re.sub(r"[ _]+", "-", provider.strip().lower())
        if slug in _PROVIDERS:
            result["provider"] = slug
    request_id = body.get("id") if isinstance(body, dict) else None
    if isinstance(request_id, str) and re.fullmatch(r"gen-[A-Za-z0-9_-]{1,156}", request_id):
        result["provider_request_id"] = request_id
    return result


def _http_error_diagnostics(error, key):
    status = error.code if type(error.code) is int and 100 <= error.code <= 599 else None
    try:
        try:
            raw = error.read(MAX_ERROR_BYTES + 1)
            if _contains_secret(raw.decode("utf-8", errors="replace"), key):
                result = _safe_error_diagnostics({}, status, response_kind="discarded")
                result["category"] = "credential_echo"
                return result
            if len(raw) > MAX_ERROR_BYTES:
                return _safe_error_diagnostics({}, status, response_kind="oversized")
            body = _json(raw.decode("utf-8"))
            if not isinstance(body, dict):
                return _safe_error_diagnostics({}, status, response_kind="invalid_json_shape")
            return _safe_error_diagnostics(body, status, key)
        except Exception:
            return _safe_error_diagnostics({}, status, response_kind="unreadable_or_non_json")
    finally:
        try:
            error.close()
        except Exception:
            pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Credentials must never follow an endpoint redirect.
        return None


class ResearchClient:
    def __init__(self, ledger_path, model, max_calls=12, max_cost_usd=0.50,
                 max_output_tokens=2048, max_input_chars=12000, transport=None):
        if (not isinstance(model, str) or len(model) > 200 or
                not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.:-]+", model) or
                model.startswith("openrouter/")):
            raise ResearchClientError("A specific provider/model identifier is required.")
        if not all(_positive_int(v) for v in (max_calls, max_output_tokens, max_input_chars)):
            raise ResearchClientError("Call, output-token and input-character limits must be positive integers.")
        try:
            amount = Decimal(str(max_cost_usd))
            if not amount.is_finite() or amount <= 0:
                raise ValueError
            budget = int((amount * MICRO_USD).to_integral_value(rounding=ROUND_FLOOR))
            if budget < 1 or budget > 2**62:
                raise ValueError
        except (ValueError, InvalidOperation, OverflowError):
            raise ResearchClientError("The cost budget must be a positive finite USD amount.") from None
        if transport is not None and not callable(transport):
            raise ResearchClientError("Transport must be callable.")
        if str(ledger_path) == ":memory:":
            raise ResearchClientError("A durable ledger file is required.")
        self.ledger_path = Path(ledger_path)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.transport = transport
        self._settings = {
            "version": 1, "endpoint": ENDPOINT, "model": model,
            "max_calls": max_calls, "max_cost_microusd": budget,
            "max_output_tokens": max_output_tokens, "max_input_chars": max_input_chars,
            "prompt_usd_per_million": PROMPT_USD_PER_MILLION,
            "completion_usd_per_million": COMPLETION_USD_PER_MILLION,
            "wrapper_token_allowance": WRAPPER_TOKEN_ALLOWANCE,
            "mode": "injected" if transport is not None else "live",
        }
        self._settings_json = _dump(self._settings)
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    reserved_microusd INTEGER NOT NULL, input_token_ceiling INTEGER NOT NULL,
                    output_token_ceiling INTEGER NOT NULL, response_json TEXT,
                    usage_json TEXT NOT NULL DEFAULT '{}', error_code TEXT,
                    diagnostics_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "diagnostics_json" not in {column[1] for column in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN diagnostics_json TEXT NOT NULL DEFAULT '{}'")
            row = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
            if row is None:
                if db.execute("SELECT count(*) FROM requests").fetchone()[0]:
                    raise ResearchClientError("Ledger settings are missing; refusing to reset its budget.")
                db.execute("INSERT INTO settings(id,body) VALUES(1,?)", (self._settings_json,))
            elif row[0] != self._settings_json:
                raise ResearchClientError("Ledger settings differ; model and budget limits are frozen for resumption.")

    def _connect(self):
        db = sqlite3.connect(self.ledger_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _reserve(self, request_id, input_ceiling):
        cost = (input_ceiling * self._settings["prompt_usd_per_million"] +
                self._settings["max_output_tokens"] * self._settings["completion_usd_per_million"])
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            settings = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
            if settings is None or settings[0] != self._settings_json:
                raise ResearchClientError("Ledger settings changed; request blocked.")
            row = db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row:
                if row["status"] == "completed":
                    result = _json(row["response_json"])
                    result["cached"] = True
                    return result, cost
                raise UnresolvedRequestError(
                    "This request is pending or failed; a paid attempt may already exist. Automatic repeat is blocked.")
            if db.execute("SELECT 1 FROM requests WHERE error_code='provider_budget_violation'").fetchone():
                raise BudgetExceeded("A provider exceeded its reserved limits; further calls are blocked.")
            calls, reserved = db.execute(
                "SELECT count(*), coalesce(sum(reserved_microusd),0) FROM requests").fetchone()
            if calls >= self._settings["max_calls"]:
                raise BudgetExceeded("The reserved call limit has been reached.")
            if reserved + cost > self._settings["max_cost_microusd"]:
                raise BudgetExceeded("This request would exceed the reserved USD budget.")
            db.execute("INSERT INTO requests(request_id,status,reserved_microusd,input_token_ceiling,output_token_ceiling) VALUES(?,?,?,?,?)",
                       (request_id, "pending", cost, input_ceiling, self._settings["max_output_tokens"]))
        # COMMIT completes before the caller can perform any network side effect.
        return None, cost

    def _finish(self, request_id, *, result=None, usage=None, error_code=None, diagnostics=None):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE requests SET status=?,response_json=?,usage_json=?,error_code=?,diagnostics_json=?,finished_at=CURRENT_TIMESTAMP WHERE request_id=? AND status='pending'",
                       ("completed" if result is not None else "error",
                        _dump(result) if result is not None else None,
                        _dump(usage or {}), error_code, _dump(diagnostics or {}), request_id))

    def _send(self, payload, key):
        req = Request(ENDPOINT, data=_dump(payload).encode("utf-8"), method="POST",
                      headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        opener = build_opener(_NoRedirect())
        with opener.open(req, timeout=TIMEOUT_SECONDS) as response:
            content = response.read(MAX_RESPONSE_BYTES + 1)
        if len(content) > MAX_RESPONSE_BYTES:
            raise ResearchClientError("Provider response exceeded the size limit.")
        return _json(content.decode("utf-8"))

    def _transport_call(self, payload, key):
        try:
            return self._send(payload, key) if self.transport is None else self.transport(payload)
        except HTTPError:
            raise
        except Exception:
            # Even a user-injected transport may raise our exception class with
            # secret-bearing text. Never trust exception text at this boundary.
            raise ResearchClientError(
                "Transport failed or timed out; its reservation remains charged and automatic retry is disabled.") from None

    def request(self, kind, instruction, data, schema):
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", kind):
            raise ResearchClientError("Request kind must be a short identifier.")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ResearchClientError("A nonempty instruction is required.")
        _check_schema(schema)
        try:
            envelope = _dump({"kind": kind, "instruction": instruction, "data": data, "schema": schema})
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise ResearchClientError("Request input must be finite JSON data.") from None
        if len(envelope) > self._settings["max_input_chars"]:
            raise ResearchClientError("Request input exceeds max_input_chars; no call was made.")
        # Normalize/detach objects so caller mutations cannot alter a reserved body.
        clean = _json(envelope)
        payload = {
            "model": self._settings["model"], "stream": False,
            "max_tokens": self._settings["max_output_tokens"],
            "reasoning": {"enabled": False},
            "messages": [
                {"role": "system", "content": clean["instruction"]},
                {"role": "user", "content": _dump({"kind": kind, "data": clean["data"]})},
            ],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": kind, "strict": True, "schema": clean["schema"]}},
            "provider": {"require_parameters": True, "allow_fallbacks": False,
                         "max_price": {"prompt": self._settings["prompt_usd_per_million"],
                                       "completion": self._settings["completion_usd_per_million"],
                                       "request": 0}},
        }
        wire = _dump(payload).encode("utf-8")
        request_id = hashlib.sha256(wire).hexdigest()
        input_ceiling = len(wire) + self._settings["wrapper_token_allowance"]
        cached, reserved = self._reserve(request_id, input_ceiling)
        if cached is not None:
            return cached
        key = None
        usage = {}
        diagnostics = {}
        code = "request_failed"
        try:
            if self.transport is None:
                try:
                    key = os.environ["EW_API_KEY"]
                except KeyError:
                    raise ResearchClientError("EW_API_KEY is not set; no network call was made.") from None
                if not key or any(c.isspace() for c in key):
                    raise ResearchClientError("EW_API_KEY is invalid; no network call was made.")
                if key in wire.decode("utf-8"):
                    raise ResearchClientError("Credential detected in request data; no network call was made.")
            response = self._transport_call(payload, key)
            if not isinstance(response, dict):
                raise ResearchClientError("Provider response is not a JSON object.")
            # Scan the full parsed response, including JSON-escaped and unknown
            # fields, before any provider material can enter the ledger.
            serialized_response = _dump(response)
            if _contains_secret(response, key):
                code = "credential_echo"
                diagnostics = {"category": "credential_echo", "response_kind": "json"}
                raise ResearchClientError("Provider response contained a credential; output was discarded.")
            if len(serialized_response.encode("utf-8")) > MAX_RESPONSE_BYTES:
                raise ResearchClientError("Provider response exceeded the size limit.")
            usage = _safe_usage(response.get("usage"))
            if (usage.get("prompt_tokens", 0) > input_ceiling or
                    usage.get("completion_tokens", 0) > self._settings["max_output_tokens"] or
                    Decimal(str(usage.get("cost", 0))) * MICRO_USD > reserved):
                code = "provider_budget_violation"
                raise ResearchClientError("Provider usage exceeded its reservation; further calls are blocked.")
            if "error" in response:
                diagnostics = _safe_error_diagnostics(response, key=key)
                code = "provider_" + diagnostics["category"]
                raise ResearchClientError("Provider error category: " + diagnostics["category"] + "; automatic retry is disabled.")
            choices = response.get("choices")
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise ResearchClientError("Provider response must contain exactly one choice.")
            choice = choices[0]
            if choice.get("finish_reason") != "stop" or "error" in choice:
                raise ResearchClientError("Provider did not finish normally; output was discarded.")
            message = choice.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                raise ResearchClientError("Provider response has no text content.")
            if message.get("tool_calls") or message.get("refusal"):
                raise ResearchClientError("Provider returned a tool call or refusal.")
            try:
                value = _json(message["content"])
            except (ValueError, TypeError, RecursionError):
                raise ResearchClientError("Provider content is not valid strict JSON.") from None
            if key and key in _dump(value):
                code = "credential_echo"
                raise ResearchClientError("Provider response contained a credential; output was discarded.")
            if not isinstance(value, dict) or not _matches(value, clean["schema"]):
                raise SchemaValidationError("Provider content does not match the requested object schema.")
            provider_id = response.get("id")
            if not isinstance(provider_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", provider_id):
                provider_id = None
            result = {"value": value, "request_id": request_id, "usage": usage, "cached": False,
                      "metadata": {"model": self._settings["model"], "provider_request_id": provider_id,
                                   "reserved_cost_usd": reserved / MICRO_USD,
                                   "input_token_ceiling": input_ceiling,
                                   "output_token_ceiling": self._settings["max_output_tokens"],
                                   "finish_reason": "stop"}}
            self._finish(request_id, result=result, usage=usage)
            return result
        except Exception as exc:
            # All exceptions, including transport-supplied ones, are sanitized.
            # KeyboardInterrupt/SystemExit deliberately leave a pending row.
            if isinstance(exc, HTTPError):
                diagnostics = _http_error_diagnostics(exc, key)
                status = diagnostics.get("http_status", 0)
                safe_message = ("OpenRouter HTTP status " + str(status) + " (" + diagnostics["category"] +
                                "); automatic retry is disabled.")
                code = "credential_echo" if diagnostics["category"] == "credential_echo" else "http_" + str(status)
            elif type(exc) in (ResearchClientError, SchemaValidationError):
                safe_message = str(exc)
            else:
                safe_message = "Request failed or timed out; its reservation remains charged and automatic retry is disabled."
            self._finish(request_id, usage=usage, error_code=code, diagnostics=diagnostics)
            error_type = SchemaValidationError if type(exc) is SchemaValidationError else ResearchClientError
            raise error_type(safe_message) from None

    def diagnostics(self):
        """Inspect safe failed/pending attempt records without request bodies."""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT request_id,status,error_code,diagnostics_json FROM requests WHERE status!='completed' ORDER BY created_at,request_id").fetchall()
        return [{"request_id": row["request_id"], "status": row["status"], "error_code": row["error_code"],
                 "diagnostics": _json(row["diagnostics_json"])} for row in rows]

    def summary(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT status,reserved_microusd,usage_json,error_code,diagnostics_json FROM requests").fetchall()
        reserved = sum(row["reserved_microusd"] for row in rows)
        usages = [_json(row["usage_json"]) for row in rows]
        observed = sum((Decimal(str(u["cost"])) for u in usages if "cost" in u), Decimal(0))
        failure_categories = {}
        for row in rows:
            if row["status"] == "error":
                category = _json(row["diagnostics_json"]).get("category", "unspecified")
                failure_categories[category] = failure_categories.get(category, 0) + 1
        return {
            "model": self._settings["model"], "mode": self._settings["mode"],
            "max_calls": self._settings["max_calls"],
            "max_cost_usd": self._settings["max_cost_microusd"] / MICRO_USD,
            "calls_reserved": len(rows), "calls_completed": sum(r["status"] == "completed" for r in rows),
            "calls_pending": sum(r["status"] == "pending" for r in rows),
            "calls_failed": sum(r["status"] == "error" for r in rows),
            "remaining_calls": max(0, self._settings["max_calls"] - len(rows)),
            "reserved_cost_usd": reserved / MICRO_USD,
            "remaining_budget_usd": max(0, self._settings["max_cost_microusd"] - reserved) / MICRO_USD,
            "observed_cost_usd": float(observed),
            "calls_with_observed_cost": sum("cost" in u for u in usages),
            "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usages),
            "completion_tokens": sum(u.get("completion_tokens", 0) for u in usages),
            "blocked_by_provider_usage": any(r["error_code"] == "provider_budget_violation" for r in rows),
            "failure_categories": failure_categories,
            "accounting": "Every attempt retains its full reservation; observed cost never restores budget.",
        }
