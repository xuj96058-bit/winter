"""Bounded, non-retrying Responses SSE transport for sector research.

The terminal Response is returned unmodified, including failed/incomplete usage.
Only TransportError.diagnostic is suitable for error receipts; request headers,
partial model output, and raw server bodies are deliberately never attached.
"""
from __future__ import annotations

import json
from http.client import HTTPException
import math
import os
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

RESPONSES_URL = "https://api.openai.com/v1/responses"
MAX_BYTES = 8 * 1024 * 1024
TERMINAL_EVENTS = {"response.completed", "response.incomplete", "response.failed"}


class TransportError(RuntimeError):
    """A safe transport failure, with no implicit retry or usage inference."""

    def __init__(self, diagnostic: dict):
        self.diagnostic = diagnostic
        super().__init__("Responses stream failed: " + diagnostic["kind"] + "; no retry attempted")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _safe_text(value, secrets: tuple[str, ...], limit: int = 1000):
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)\bsk-[a-z0-9_-]+", "[REDACTED]", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s\"'<>]+", "Bearer [REDACTED]", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    return text[:limit]


def _set_read_timeout(response, timeout: float):
    """Adjust urllib's body socket before each single-read operation.

    HTTPResponse.read1 performs at most one underlying read; reducing its socket
    timeout to the remaining deadline prevents a new 180-second wait near expiry.
    Simple injected in-memory readers need no socket.
    """
    pending = [response]
    visited = set()
    for _ in range(12):
        if not pending:
            break
        current = pending.pop(0)
        if id(current) in visited:
            continue
        visited.add(id(current))
        setter = getattr(current, "settimeout", None)
        if callable(setter):
            setter(timeout)
            return
        for attr in ("fp", "raw", "_sock"):
            child = getattr(current, attr, None)
            if child is not None:
                pending.append(child)


def post_responses_stream(
    url: str,
    payload: dict,
    headers: dict,
    *,
    opener=None,
    clock=time.monotonic,
    socket_timeout: float = 180,
    overall_timeout: float = 360,
    max_bytes: int = MAX_BYTES,
) -> dict:
    """POST once to the official endpoint and consume bounded SSE events.

    opener is a urllib-style object exposing open(request, timeout=...). clock
    is injectable for offline deadline tests. Lower limits may be supplied;
    callers cannot increase the 8 MiB / 180 s socket / 360 s overall limits.
    Nonterminal disconnects always raise, even after apparently complete output
    deltas. Usage is known only when returned by the server's terminal Response.
    """
    if url != RESPONSES_URL:
        raise ValueError("Only the official Responses endpoint is allowed")
    if not isinstance(payload, dict) or not isinstance(headers, dict):
        raise ValueError("payload and headers must be dictionaries")
    for value, upper in ((socket_timeout, 180), (overall_timeout, 360)):
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 < value <= upper:
            raise ValueError("Transport time limit is invalid")
    if type(max_bytes) is not int or not 0 < max_bytes <= MAX_BYTES:
        raise ValueError("Transport byte limit is invalid")
    secrets = tuple(
        str(value).split(" ", 1)[-1]
        for name, value in headers.items() if name.lower() == "authorization"
    )
    request_payload = {**payload, "stream": True}
    try:
        body = json.dumps(request_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = Request(url, data=body, headers={**headers, "Content-Type": "application/json", "Accept": "text/event-stream"}, method="POST")
    except (ValueError, TypeError):
        raise ValueError("Invalid Responses request") from None
    started = clock()
    received = 0
    response_id = None
    status = None

    def fail(kind, *, detail=None):
        error = detail if isinstance(detail, dict) else {}
        return TransportError({
            "kind": kind,
            "http_status": status,
            "error_code": _safe_text(error.get("code"), secrets, 200),
            "param": _safe_text(error.get("param"), secrets, 200),
            "message": _safe_text(error.get("message"), secrets),
            "response_id": _safe_text(response_id, secrets, 200),
            "bytes_received": received,
        })

    def remaining():
        left = overall_timeout - (clock() - started)
        if left <= 0:
            raise fail("overall_timeout")
        return min(socket_timeout, left)

    def consume(response):
        nonlocal received, response_id
        buffer = b""
        data_lines = []
        event_name = ""
        first_line = True

        def dispatch():
            nonlocal data_lines, event_name, response_id
            data, named = "\n".join(data_lines), event_name
            data_lines, event_name = [], ""
            if not data:
                return None
            if data == "[DONE]":
                raise fail("missing_terminal_response")
            try:
                event = json.loads(data)
            except (ValueError, TypeError):
                raise fail("invalid_event_json") from None
            if not isinstance(event, dict):
                raise fail("invalid_event_shape")
            kind = event.get("type", named)
            if not isinstance(kind, str):
                raise fail("invalid_event_shape")
            embedded = event.get("response")
            known_id = embedded.get("id") if isinstance(embedded, dict) else event.get("response_id")
            if isinstance(known_id, str):
                if response_id is not None and response_id != known_id:
                    raise fail("response_id_changed")
                response_id = known_id
            if kind in TERMINAL_EVENTS:
                if not isinstance(embedded, dict) or embedded.get("status") != kind.split(".", 1)[1] or not isinstance(embedded.get("id"), str) or not embedded["id"]:
                    raise fail("invalid_terminal_response")
                return embedded
            if kind == "error":
                detail = event.get("error") if isinstance(event.get("error"), dict) else event
                raise fail("server_error_event", detail=detail)
            return None

        def line(raw):
            nonlocal event_name, first_line
            try:
                text = raw.rstrip(b"\r").decode("utf-8-sig" if first_line else "utf-8")
            except UnicodeDecodeError:
                raise fail("invalid_event_encoding") from None
            first_line = False
            if not text:
                return dispatch()
            if text.startswith(":"):
                return None
            field, sep, value = text.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "data":
                data_lines.append(value)
            elif field == "event":
                event_name = value
            return None

        reader = getattr(response, "read1", None) or response.read
        while True:
            timeout = remaining()
            if received >= max_bytes:
                raise fail("response_too_large")
            _set_read_timeout(response, timeout)
            chunk = reader(min(65536, max_bytes - received))
            remaining()
            if not isinstance(chunk, bytes):
                raise fail("invalid_stream_bytes")
            received += len(chunk)
            if received > max_bytes:
                raise fail("response_too_large")
            if not chunk:
                if buffer:
                    result = line(buffer)
                    if result is not None:
                        return result
                result = dispatch()
                if result is not None:
                    return result
                raise fail("unexpected_eof")
            buffer += chunk
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                result = line(raw)
                if result is not None:
                    return result

    def send():
        nonlocal status
        client = opener if opener is not None else build_opener(_NoRedirect())
        with client.open(request, timeout=remaining()) as response:
            status = response.getcode()
            if type(status) is not int or not 200 <= status < 300:
                raise fail("http_error")
            # Injected openers are trusted test seams; the production opener
            # blocks redirects before any credentials could reach another host.
            return consume(response)

    try:
        if os.environ.get("WINTER_BUDGET_DB"):
            from winter_agents.paid_calls import PaidBudgetError, send_once
            try:
                return send_once(request_payload, send, stage="sector_stream")
            except PaidBudgetError:
                raise fail("budget_blocked") from None
        return send()
    except TransportError:
        raise
    except HTTPError as error:
        status = error.code
        detail = None
        try:
            raw = b""
            reader = getattr(error, "read1", None) or error.read
            limit = min(65536, max_bytes)
            while len(raw) < limit:
                _set_read_timeout(error, remaining())
                chunk = reader(limit - len(raw))
                if not chunk:
                    break
                received += len(chunk)
                raw += chunk
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                detail = parsed.get("error")
        except (ValueError, OSError, HTTPException, TransportError):
            pass
        finally:
            error.close()
        raise fail("http_error", detail=detail) from None
    except (TimeoutError, socket.timeout):
        kind = "overall_timeout" if clock() - started >= overall_timeout else "socket_timeout"
        raise fail(kind) from None
    except URLError as error:
        kind = "socket_timeout" if isinstance(error.reason, (TimeoutError, socket.timeout)) else "connection_error"
        raise fail(kind) from None
    except HTTPException:
        raise fail("interrupted_http_stream") from None
    except (OSError, ValueError):
        raise fail("connection_error") from None
