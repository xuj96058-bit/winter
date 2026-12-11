"""Single-layer retry, timeout, deadline, and budget-aware transport for paid LLM calls."""
from __future__ import annotations

from dataclasses import dataclass
import random
import socket
import time
from typing import Callable
from urllib.error import HTTPError, URLError

from .analysis_errors import ProviderAPIError

RETRYABLE_HTTP_STATUSES = {429, 500, 502, 503, 504}
NON_RETRYABLE_HTTP_STATUSES = {400, 401, 402, 403, 404, 422}


@dataclass(frozen=True)
class CallPolicy:
    name: str
    per_attempt_timeout: float
    overall_deadline_seconds: float
    max_attempts: int = 3
    base_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 12.0
    retry_on_timeout: bool = True


INTERACTIVE_CLASSIFY_POLICY = CallPolicy(
    "interactive_classify",
    per_attempt_timeout=15.0,
    overall_deadline_seconds=35.0,
    max_attempts=2,
    retry_on_timeout=False,
)
NEWS_ANALYZE_POLICY = CallPolicy(
    "news_analyze", per_attempt_timeout=45.0, overall_deadline_seconds=120.0, max_attempts=3
)
LONG_REPORT_POLICY = CallPolicy(
    "long_report",
    per_attempt_timeout=90.0,
    overall_deadline_seconds=240.0,
    max_attempts=2,
    retry_on_timeout=False,
)


def classify_error(exc: Exception) -> tuple[str, int | None]:
    """Return (category, http_status) to guide outer-layer retry & budget settlement."""
    status = getattr(exc, "status_code", None)
    if status is None and isinstance(exc, HTTPError):
        status = getattr(exc, "code", None)
    if status is None and isinstance(exc, ProviderAPIError):
        status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status in NON_RETRYABLE_HTTP_STATUSES:
            return "non_retryable", status
        if status == 504:
            return "timeout_uncertain", status
        if status in RETRYABLE_HTTP_STATUSES:
            return "retryable_rate_or_server", status
        return "non_retryable", status
    name = type(exc).__name__.lower()
    if "timeout" in name or isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout_uncertain", None
    if isinstance(exc, URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
            return "timeout_uncertain", None
        return "retryable_pre_delivery", None
    if "authentication" in name or "permission" in name or "badrequest" in name:
        return "non_retryable", None
    if "ratelimit" in name or "internalserver" in name or "serviceunavailable" in name:
        return "retryable_rate_or_server", None
    if "connection" in name or isinstance(exc, ConnectionError):
        return "retryable_pre_delivery", None
    return "non_retryable", None


def execute_with_retry(
    call_fn: Callable[[float], object],
    *,
    policy: CallPolicy,
    on_before_attempt: Callable[[int], str | None] | None = None,
    on_in_flight: Callable[[str | None], None] | None = None,
    on_attempt_outcome: Callable[[str | None, str, object | None], None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
):
    """Outer retry loop with SDK max_retries=0, budget reservation hooks, and overall deadline."""
    deadline = clock_fn() + policy.overall_deadline_seconds
    last_exc: Exception | None = None

    for attempt in range(1, policy.max_attempts + 1):
        remaining = deadline - clock_fn()
        if remaining <= 0.5:
            raise TimeoutError(f"{policy.name}: overall deadline exceeded")
        timeout = min(policy.per_attempt_timeout, remaining)
        reservation_id = on_before_attempt(attempt) if on_before_attempt else None
        try:
            if on_in_flight:
                on_in_flight(reservation_id)
            result = call_fn(timeout)
            if on_attempt_outcome:
                on_attempt_outcome(reservation_id, "ok", result)
            return result
        except Exception as exc:
            last_exc = exc
            category, _ = classify_error(exc)
            if on_attempt_outcome:
                outcome = "uncertain_timeout" if category == "timeout_uncertain" else "released"
                on_attempt_outcome(reservation_id, outcome, exc)
            if (
                category == "non_retryable"
                or (category == "timeout_uncertain" and not policy.retry_on_timeout)
                or attempt >= policy.max_attempts
            ):
                raise
            backoff = min(policy.max_backoff_seconds, policy.base_backoff_seconds * (2 ** (attempt - 1)))
            wait_sec = backoff + random.uniform(0.0, 0.25 * backoff)
            if clock_fn() + wait_sec >= deadline:
                raise
            sleep_fn(wait_sec)

    assert last_exc is not None
    raise last_exc
