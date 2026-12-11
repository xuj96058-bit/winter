"""Bounded OpenAI channel for research experiments; credentials stay in memory.

The budget is a conservative estimate, not a provider billing receipt. Unknown
request outcomes retain their entire reservation and are never retried here.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
import math
import os
import re
from pathlib import Path
import stat
import threading
import time
import uuid

from . import chat, task_model
from .task_store import clean


PRICE_SOURCE = "https://developers.openai.com/api/docs/pricing"
PRICE_DATE = "2026-12-04"
# Standard-tier input ceilings include cache writes; cache hits are not discounted.
# 6.2 Sol input is $2/M, or $2.50/M and $5/M for short and 12-hour cache writes.
# These requests do not specify retention, so use the higher rate for all input.
RATES = {"gpt-6.1-sol": (2.50, 10.00), "gpt-6.2-sol": (5.00, 10.00)}


def provider_response_identity(data, requested_model, secret):
    """Return safe response metadata and any conflict with the priced request."""
    response = data if isinstance(data, dict) else {}
    model, tier = response.get("model"), response.get("service_tier")
    metadata = {"response_service_tier": None}
    if isinstance(tier, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", tier) and secret not in tier:
        metadata["response_service_tier"] = tier
    if isinstance(model, str) and re.fullmatch(r"gpt-[A-Za-z0-9._-]{1,96}", model) and secret not in model:
        metadata["response_model"] = model
    if model is not None and model != requested_model:
        dated = re.fullmatch(re.escape(requested_model) + r"-([0-9]{4}-[0-9]{2}-[0-9]{2})",
                             model) if isinstance(model, str) else None
        if dated is None:
            return metadata, "response_model_mismatch"
        try:
            date.fromisoformat(dated[1])
        except ValueError:
            return metadata, "response_model_mismatch"
    if tier is not None and tier != "default":
        return metadata, "response_service_tier_mismatch"
    return metadata, None


def _safe_storage_path(value):
    """Inspect the supplied path before resolve can conceal a reparse point."""
    path = Path(value).absolute()
    if ".." in path.parts:
        raise ValueError("Experiment paths must not traverse parent directories.")
    for part in (path, *path.parents):
        try:
            attributes = getattr(part.lstat(), "st_file_attributes", 0)
        except FileNotFoundError:
            attributes = 0
        if (part.is_symlink() or getattr(part, "is_junction", lambda: False)()
                or attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("Experiment paths must not contain symlinks, junctions or reparse points.")
    return path


def write_json(path, value):
    path = _safe_storage_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with _safe_storage_path(temporary).open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2))
        os.replace(_safe_storage_path(temporary), _safe_storage_path(path))
    finally:
        _safe_storage_path(temporary).unlink(missing_ok=True)


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    def __init__(self, path, *, max_usd=15.0, max_requests=100, timeout_seconds=3600):
        if (not isinstance(max_usd, (float, int)) or not math.isfinite(max_usd) or max_usd <= 0
                or type(max_requests) is not int or not 1 <= max_requests <= 1000
                or type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400):
            raise ValueError("Invalid experiment budget.")
        self.path = _safe_storage_path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread_lock = threading.RLock()
        self.limits = dict(max_usd=float(max_usd), max_requests=max_requests, timeout_seconds=timeout_seconds)
        with self._locked():
            if self.path.exists():
                state = self._read()
                if state["limits"] != self.limits:
                    raise ValueError("Existing budget limits cannot be changed on resume.")
            else:
                write_json(self.path, {"version": 1, "limits": self.limits, "started_at": time.time(),
                    "price_source": PRICE_SOURCE, "price_date": PRICE_DATE, "entries": []})

    @contextmanager
    def _locked(self):
        with self._thread_lock:
            _safe_storage_path(self.path)
            lock = _safe_storage_path(self.path.with_suffix(self.path.suffix + ".lock"))
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                raise BudgetExceeded("Budget is in use; do not start a second experiment process.") from None
            try:
                os.close(fd)
                yield
            finally:
                _safe_storage_path(lock).unlink(missing_ok=True)

    def _read(self):
        return json.loads(_safe_storage_path(self.path).read_text(encoding="utf-8"))

    @staticmethod
    def estimate(payload):
        """Return the same conservative ceiling as reserve, without ledger writes.

        Planning must not consume a request or create a pending reservation. Keep
        this shared with the actual send gate so a cheap-looking plan cannot use
        a different accounting rule from the final reservation.
        """
        model = payload.get("model")
        if model not in RATES or payload.get("service_tier") != "default":
            raise ValueError("No verified standard price ceiling for this model/service tier.")
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        # A text token cannot require less than one byte; extra headroom covers protocol tokens.
        input_ceiling = len(encoded) * 2 + 8192
        if input_ceiling > 250000:
            raise BudgetExceeded("Context exceeds the short-context experiment limit; it was not truncated.")
        output_ceiling = payload["max_output_tokens"]
        if type(output_ceiling) is not int or output_ceiling <= 0:
            raise ValueError("A positive output token ceiling is required.")
        inp, out = RATES[model]
        reservation = (input_ceiling * inp + output_ceiling * out) / 1_000_000
        return {"model": model, "input_ceiling": input_ceiling,
                "output_ceiling": output_ceiling, "reservation_usd": reservation}

    def quote(self, payload, *, reserve_usd=0.0):
        """Read-only affordability check including money held for final delivery.

        This is advisory: reserve still checks the ledger atomically immediately
        before submission. Unknown outcomes remain fully charged and block plans.
        """
        if (type(reserve_usd) not in (float, int) or not math.isfinite(reserve_usd)
                or reserve_usd < 0):
            raise ValueError("Invalid finalization reserve.")
        estimate = self.estimate(payload)
        with self._locked():
            state = self._read()
        used = sum(e["charged_upper_usd"] for e in state["entries"])
        remaining = max(0.0, self.limits["max_usd"] - used)
        requests_left = max(0, self.limits["max_requests"] - len(state["entries"]))
        seconds_left = max(0.0, self.limits["timeout_seconds"] - (time.time() - state["started_at"]))
        unknown = sum(e["status"] in {"reserved", "unknown"} for e in state["entries"])
        blocked = unknown > 0 or any(e.get("overrun") for e in state["entries"])
        affordable = (not blocked and requests_left > 0 and seconds_left > 0
                      and estimate["reservation_usd"] + reserve_usd <= remaining)
        return {**estimate, "remaining_usd": remaining, "reserve_usd": float(reserve_usd),
                "affordable": affordable, "requests_left": requests_left,
                "seconds_left": seconds_left, "unknown_requests": unknown,
                "remaining_after_request_usd": max(0.0, remaining - estimate["reservation_usd"])}

    def reserve(self, payload, label):
        estimate = self.estimate(payload)
        model = estimate["model"]
        input_ceiling, output_ceiling = estimate["input_ceiling"], estimate["output_ceiling"]
        reservation = estimate["reservation_usd"]
        with self._locked():
            state = self._read()
            used = sum(e["charged_upper_usd"] for e in state["entries"])
            if (time.time() - state["started_at"] >= self.limits["timeout_seconds"]
                    or len(state["entries"]) >= self.limits["max_requests"]
                    or used + reservation > self.limits["max_usd"]
                    or any(e.get("overrun") for e in state["entries"])):
                raise BudgetExceeded("Experiment request/time/USD limit reached before sending a request.")
            identifier = uuid.uuid4().hex
            input_rate, output_rate = RATES[model]
            state["entries"].append({"id": identifier, "label": label, "model": model,
                "status": "reserved", "reserved_usd": reservation, "charged_upper_usd": reservation,
                "input_upper_usd_per_million": input_rate, "output_usd_per_million": output_rate,
                "input_ceiling": input_ceiling, "output_ceiling": output_ceiling,
                "created_at": datetime.now(timezone.utc).isoformat()})
            if model == "gpt-6.2-sol":
                state.update(price_source=PRICE_SOURCE, price_date=PRICE_DATE)
            write_json(self.path, state)
        return identifier

    def settle(self, identifier, usage=None, *, failed=False):
        with self._locked():
            state = self._read()
            entry = next(e for e in state["entries"] if e["id"] == identifier)
            if entry["status"] != "reserved":
                raise ValueError("A request reservation can only be settled once.")
            usage = usage or {}
            inp, out = usage.get("input_tokens"), usage.get("output_tokens")
            known = type(inp) is int and inp >= 0 and type(out) is int and out >= 0
            entry["status"] = "failed_known" if failed and known else "completed" if known else "unknown"
            if known:
                legacy_input, legacy_output = RATES[entry["model"]]
                input_rate = entry.get("input_upper_usd_per_million", legacy_input)
                output_rate = entry.get("output_usd_per_million", legacy_output)
                entry["usage"] = {"input_tokens": inp, "output_tokens": out}
                entry["charged_upper_usd"] = (inp * input_rate + out * output_rate) / 1_000_000
                entry["overrun"] = inp > entry["input_ceiling"] or out > entry["output_ceiling"]
            write_json(self.path, state)
            return entry["charged_upper_usd"]

    def summary(self):
        with self._locked():
            state = self._read()
        return {"limits": state["limits"], "requests": len(state["entries"]),
            "estimated_upper_usd": sum(e["charged_upper_usd"] for e in state["entries"]),
            "unknown_requests": sum(e["status"] in {"reserved", "unknown"} for e in state["entries"]),
            "input_tokens": sum(e.get("usage", {}).get("input_tokens", 0) for e in state["entries"]),
            "output_tokens": sum(e.get("usage", {}).get("output_tokens", 0) for e in state["entries"]),
            "price_source": state["price_source"], "price_date": state["price_date"]}


class ResearchAPI:
    """A single-request native Responses channel, also usable as runner.model_step."""
    def __init__(self, api_key, budget, *, model="gpt-6.1-sol", transport=None):
        if not isinstance(api_key, str) or not api_key.strip() or any(c.isspace() for c in api_key):
            raise ValueError("An in-memory API credential is required.")
        if model not in RATES:
            raise ValueError("Configure and verify a price ceiling before using this model.")
        self._key, self.budget, self.model = api_key, budget, model
        self.transport = transport or chat._post_json
        self.label = "research"

    def __call__(self, provider_id, model, api_key, messages, tool_definitions):
        if provider_id != "openai" or model != self.model or api_key != self._key:
            raise ValueError("Experiment model/credential identity changed.")
        definitions, names = task_model._definitions(tool_definitions)
        history = task_model._messages(messages)
        payload = {"model": model, "input": task_model._responses_input(history, model),
            "tools": definitions, "tool_choice": "auto", "parallel_tool_calls": False,
            "store": False, "include": ["reasoning.encrypted_content"],
            "max_output_tokens": 4096, "service_tier": "default"}
        if self._key in json.dumps(payload, ensure_ascii=False):
            raise ValueError("Credential found in model context.")
        identifier = self.budget.reserve(payload, self.label)
        usage = None
        try:
            data = self.transport("https://api.openai.com/v1/responses", payload,
                                  {"Authorization": "Bearer " + self._key})
            usage = chat._usage(data)
            result = task_model._responses_result(data, names, model)
            result["usage"] = usage
        except Exception:
            self.budget.settle(identifier, usage, failed=True)
            raise task_model.TaskModelError("experiment_provider_error") from None
        self.budget.settle(identifier, usage)
        return clean(result, (self._key,))

    def submit(self, name, properties, prompt, *, system, label):
        definition = {"type": "function", "name": name, "description": "Submit the requested structured result.",
            "parameters": {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}}
        previous = self.label
        self.label = label
        try:
            result = self("openai", self.model, self._key,
                [{"role": "system", "content": system}, {"role": "user", "content": prompt}], [definition])
        finally:
            self.label = previous
        if result.get("kind") != "tool" or result.get("name") != name:
            raise ValueError("The model did not submit the required structured result; no automatic retry.")
        return result["arguments"]
