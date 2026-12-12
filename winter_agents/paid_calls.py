"""One send gate for cloud calls in Winter. Never persist prompts, keys or headers."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
import os
from pathlib import Path
from uuid import uuid4

from . import research_budget as ledger

_stage_reservation = ContextVar("winter_stage_reservation", default=None)
_job = ContextVar("winter_cloud_job", default=None)


class PaidBudgetError(ValueError):
    """Raised before sending when the daily or task budget cannot cover a request."""


@contextmanager
def covered_stage(reservation_id):
    """The coordinator has already reserved this whole bounded department stage."""
    token = _stage_reservation.set(reservation_id)
    try:
        yield
    finally:
        _stage_reservation.reset(token)


@contextmanager
def job_scope(job_id=None):
    token = _job.set(_job.get() or job_id or f"cloud-{uuid4().hex}")
    try:
        yield
    finally:
        _job.reset(token)


def _rates(model):
    # Local accounting policy, not a provider price list. Explicit overrides
    # are in USD per million input/output tokens. Unquoted usage stays estimated.
    from early_winter.workbench.research_api import RATES
    try:
        overrides = json.loads(os.environ.get("WINTER_MODEL_RATES_JSON") or "{}")
    except ValueError:
        raise PaidBudgetError("Invalid WINTER_MODEL_RATES_JSON") from None
    if not isinstance(overrides, dict):
        raise PaidBudgetError("Invalid WINTER_MODEL_RATES_JSON")
    rates = overrides.get(model, RATES.get(model, overrides.get("*", [10, 40])))
    if not isinstance(rates, (list, tuple)) or len(rates) != 2 or any(
        type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in rates
    ):
        raise PaidBudgetError("Invalid input or output budget rate")
    return rates, model not in RATES and model not in overrides


def _reserve_cost(payload):
    model = payload.get("model")
    rates, estimated = _rates(model)
    output = next((payload[k] for k in ("max_output_tokens", "max_completion_tokens", "max_tokens")
                   if k in payload), None)
    if type(output) is not int or output < 1:
        raise PaidBudgetError("Missing positive model output limit")
    # Match the existing native Budget estimate for UTF-8 prompts and protocol overhead.
    size = len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    inputs = (2 * size + 8192) * rates[0] / 1_000_000
    return inputs, output * rates[1] / 1_000_000, rates, estimated


def _usage_cost(response, rates):
    def field(obj, name):
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    usage = field(response, "usage")
    for a, b in (("input_tokens", "output_tokens"), ("prompt_tokens", "completion_tokens")):
        pair = (field(usage, a), field(usage, b))
        if all(type(v) is int and v >= 0 for v in pair):
            return sum(v * r for v, r in zip(pair, rates)) / 1_000_000
    return None


def attempt_hooks(payload, *, stage, budget_db=None, job_id=None, job_limit_usd=None,
                  estimated_usd=None, adjustable_output=None):
    """Each retry must win its own reservation. A nested, pre-funded stage pays once."""
    if _stage_reservation.get() is not None:
        return {}
    path = Path(budget_db) if budget_db is not None else ledger._file(None)
    identifier = job_id or _job.get() or f"{stage}-{uuid4().hex}"
    inputs, outputs, rates, estimated = _reserve_cost(payload)
    requested = inputs + outputs
    if estimated_usd is not None:
        if not math.isfinite(estimated_usd) or estimated_usd <= 0:
            raise PaidBudgetError("Invalid reservation")
        requested = max(requested, estimated_usd)
    # Even a caller-supplied limit cannot raise the configured task ceiling.
    def before(attempt):
        cap = ledger.task_limit_for_path(path)
        if job_limit_usd is not None:
            cap = min(cap, ledger.checked(job_limit_usd))
        output_rate = rates[1] / 1_000_000
        minimum = None
        if adjustable_output is not None:
            minimum = inputs + min(outputs, 1024 * output_rate)
        res = ledger.reserve_paid_call(path, job_id=identifier, stage=stage,
                                       requested_usd=math.ceil(requested * 1e6) / 1e6,
                                       job_limit_usd=cap, min_usd=minimum)
        if not res:
            raise PaidBudgetError("本次任務或今日模型預算不足，尚未發送請求。")
        if adjustable_output is not None:
            adjustable_output["budget_cap_tokens"] = int((res["reserved_usd"] - inputs + 1e-12) / output_rate)
        return res["reservation_id"]

    def mark(rid):
        ledger.mark_call_in_flight(path, rid)

    def settle(rid, status, result):
        if status == "released":
            ledger.settle_paid_call(path, rid, actual_usd=0.0, released=True)
        else:
            cost = _usage_cost(result, rates) if status == "ok" else None
            ledger.settle_paid_call(path, rid, actual_usd=cost, conservative_estimate=estimated or cost is None)

    return dict(on_before_attempt=before, on_in_flight=mark, on_attempt_outcome=settle)


def send_once(payload, send, *, stage="workbench", job_id=None):
    """Wrap a transport that sends once, including the full response read."""
    hooks = attempt_hooks(payload, stage=stage, job_id=job_id)
    if not hooks:
        return send()
    rid = hooks["on_before_attempt"](1)
    hooks["on_in_flight"](rid)
    finish = hooks["on_attempt_outcome"]
    try:
        result = send()
    except Exception as exc:
        status = (getattr(exc, "http_status", None) or getattr(exc, "status_code", None)
                  or getattr(exc, "code", None))
        if not status and isinstance(getattr(exc, "diagnostic", None), dict):
            status = exc.diagnostic.get("http_status")
        outcome = "released" if status in (400, 401, 402, 403, 404, 422, 429) else "uncertain"
        finish(rid, outcome, exc)
        raise
    finish(rid, "ok", result)
    return result
