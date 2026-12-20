"""OpenAI Responses adapter for the same restricted choices used by Winter's news desk."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from time import monotonic, sleep, time
from uuid import uuid4

from early_winter.workbench import chat
from early_winter.workbench.research_api import provider_response_identity
from . import model_tools


ENDPOINT = "https://api.openai.com/v1/responses"
PRICE_URL = "https://developers.openai.com/api/docs/models/gpt-6.2-sol"
RATES = {"ordinary_input_tokens": 2., "cached_input_tokens": .10, "cache_write_tokens": 2.50, "output_tokens": 10.}
FIELDS = ("input_tokens", "ordinary_input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")


class NewsProviderError(RuntimeError):
    """An operational error with a code suitable for the public desk ledger."""


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _usage(data):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    inp, out = usage.get("input_tokens"), usage.get("output_tokens")
    detail = usage.get("input_tokens_details") or {}
    output_detail = usage.get("output_tokens_details") or {}
    if not isinstance(detail, dict) or not isinstance(output_detail, dict):
        return None
    cached, written, reasoning = detail.get("cached_tokens", 0), detail.get("cache_write_tokens", 0), output_detail.get("reasoning_tokens", 0)
    if not all(type(v) is int and v >= 0 for v in (inp, out, cached, written, reasoning)):
        return None
    if cached + written > inp or reasoning > out:
        return None
    return dict(input_tokens=inp, ordinary_input_tokens=inp-cached-written, cached_input_tokens=cached,
                cache_write_tokens=written, output_tokens=out, reasoning_tokens=reasoning)


def _choices(response, allowed):
    if response.get("status") != "completed" or response.get("error"):
        raise NewsProviderError("response_incomplete")
    messages = [item for item in response.get("output", []) if isinstance(item, dict) and item.get("type") != "reasoning"]
    if len(messages) != 1 or messages[0].get("type") != "message" or messages[0].get("role") != "assistant":
        raise NewsProviderError("unexpected_response_items")
    parts = messages[0].get("content") or []
    if len(parts) != 1 or parts[0].get("type") != "output_text" or not isinstance(parts[0].get("text"), str):
        raise NewsProviderError("no_structured_response")
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise NewsProviderError("duplicate_response_fields")
        return dict(pairs)
    try:
        values = json.loads(parts[0]["text"], object_pairs_hook=unique)
    except (ValueError, TypeError):
        raise NewsProviderError("invalid_response_json") from None
    if not isinstance(values, dict) or values.keys() != allowed.keys() or any(values[k] not in allowed[k] for k in allowed):
        raise NewsProviderError("invalid_response_choices")
    return values


class SolNewsModel:
    MODEL_NAME = "gpt-6.2-sol"
    MODEL_SHA = None
    ENGINE_NAME = "OpenAI Responses API"
    model_identity = "openai:gpt-6.2-sol"
    MAX_ITEMS = model_tools.MAX_ITEMS
    WORKFLOW_POLICY = model_tools.WORKFLOW_POLICY
    ROUTES = model_tools.ROUTES

    def __init__(self, api_key, run_directory, *, transport=None):
        if not isinstance(api_key, str) or not api_key or any(c.isspace() for c in api_key):
            raise ValueError("A session API credential is required")
        self._key = api_key
        self.transport = transport or chat._post_json
        self.directory = Path(run_directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "api_receipts.sqlite3"
        self.scope = "news-replay"
        self.last_receipt = {}
        with closing(self._db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY, request_sha256 TEXT NOT NULL, scope TEXT NOT NULL,
                    client_request_id TEXT NOT NULL, started REAL NOT NULL, status TEXT NOT NULL,
                    response_id TEXT, response_model TEXT, service_tier TEXT, usage_json TEXT,
                    estimated_usd REAL, choices_json TEXT, error TEXT, elapsed_ms INTEGER);
                CREATE INDEX IF NOT EXISTS attempts_by_request ON attempts(request_sha256, status);
                CREATE TABLE IF NOT EXISTS requests (
                    request_sha256 TEXT PRIMARY KEY, scope TEXT NOT NULL, payload_json TEXT NOT NULL);
            """)

    def _db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def set_context(self, scope):
        self.scope = str(scope)

    def status(self):
        return dict(available=True, provider="openai", model=self.MODEL_NAME, engine=self.ENGINE_NAME,
                    model_identity=self.model_identity, weights_sha256=None, reason="configured")

    @staticmethod
    def _receipt(row, cached=False):
        return dict(request_sha256=row["request_sha256"], response_id=row["response_id"], response_model=row["response_model"],
                    service_tier=row["service_tier"], usage=json.loads(row["usage_json"] or "{}"),
                    estimated_usd=row["estimated_usd"], elapsed_ms=row["elapsed_ms"], cached_result=cached)

    def _start(self, digest, payload):
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO requests(request_sha256,scope,payload_json) VALUES(?,?,?)",
                       (digest,self.scope,_json(payload)))
            cached = db.execute("SELECT * FROM attempts WHERE request_sha256=? AND status='completed' ORDER BY id LIMIT 1", (digest,)).fetchone()
            if cached:
                self.last_receipt = self._receipt(cached, cached=True)
                return None, None, json.loads(cached["choices_json"])
            if db.execute("SELECT 1 FROM attempts WHERE request_sha256=? AND status='running' AND started>?",
                          (digest,time()-180)).fetchone():
                raise NewsProviderError("request_in_progress")
            db.execute("UPDATE attempts SET status='unconfirmed',error='interrupted' WHERE request_sha256=? AND status='running'", (digest,))
            client_id = str(uuid4())
            ticket = db.execute("INSERT INTO attempts(request_sha256,scope,client_request_id,started,status) VALUES(?,?,?,?,'running')",
                                (digest, self.scope, client_id, time())).lastrowid
            return ticket, client_id, None

    def _settle(self, ticket, status, elapsed, *, identity=None, response_id=None, usage=None, values=None, error=None):
        meta = identity or {}
        cost = sum(usage[k] * rate for k,rate in RATES.items())/1e6 if usage is not None else None
        with closing(self._db()) as db, db:
            db.execute("""UPDATE attempts SET status=?,response_id=?,response_model=?,service_tier=?,usage_json=?,
                       estimated_usd=?,choices_json=?,error=?,elapsed_ms=? WHERE id=?""",
                       (status,response_id,meta.get("response_model"),meta.get("response_service_tier"),
                        _json(usage) if usage is not None else None,cost,_json(values) if values is not None else None,
                        error,round(elapsed*1000),ticket))
            row = db.execute("SELECT * FROM attempts WHERE id=?", (ticket,)).fetchone()
            self.last_receipt = self._receipt(row)
        self._write_summary()

    def summary(self):
        with closing(self._db()) as db:
            rows = db.execute("SELECT status, response_model, usage_json, estimated_usd FROM attempts ORDER BY id").fetchall()
        totals = dict.fromkeys(FIELDS, 0)
        statuses = [r["status"] for r in rows]
        for row in rows:
            if row["usage_json"]:
                usage = json.loads(row["usage_json"])
                for key in FIELDS:
                    totals[key] += usage[key]
        return dict(model=self.MODEL_NAME, provider="openai", requests=len(rows), successful_requests=statuses.count("completed"),
                    failed_requests=statuses.count("failed"), unconfirmed_requests=statuses.count("unconfirmed")+statuses.count("running"),
                    requests_with_usage=sum(bool(r["usage_json"]) for r in rows), **totals,
                    estimated_usd=round(sum(r["estimated_usd"] or 0 for r in rows), 8),
                    response_models=sorted({r["response_model"] for r in rows if r["response_model"]}),
                    pricing_url=PRICE_URL, rates_usd_per_million=RATES, price_basis="Reported API token categories at Standard rates, 30m cache writes; excludes unreported usage, taxes and account discounts.",
                    reasoning_effort="low", service_tier="default", budget_limit_usd=None)

    def _write_summary(self):
        out = self.directory / "api_usage.json"
        tmp = out.with_name(out.name+"."+uuid4().hex+".tmp")
        tmp.write_text(json.dumps(self.summary(), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out)

    def complete_fields(self, messages, instruction, choices=(), *, field_choices=None):
        refs = [m["ref"] for m in messages]
        if not 1 <= len(refs) <= 24 or len(set(refs)) != len(refs) or any(not re.fullmatch(r"[A-Za-z][\w.-]{0,63}",r) for r in refs):
            raise ValueError("Invalid decision field names")
        if field_choices is not None and set(field_choices) != set(refs):
            raise ValueError("Invalid decision schema")
        allowed = {r: list(field_choices[r] if field_choices is not None else choices) for r in refs}
        if any(not vs or len(vs)>200 or len(set(vs))!=len(vs) or any(not isinstance(v,str) or not v or len(v)>120 for v in vs) for vs in allowed.values()):
            raise ValueError("Invalid allowed choices")
        schema = dict(type="object",required=refs, additionalProperties=False,
                      properties={r:dict(type="string",enum=values) for r,values in allowed.items()})
        payload = dict(model=self.MODEL_NAME, instructions=instruction, input=_json(messages), service_tier="default",
                       store=False, reasoning={"effort":"low"}, max_output_tokens=4096,
                       text={"format":dict(type="json_schema",name="winter_decision",strict=True,schema=schema)})
        if self._key in _json(payload) or self._key in self.scope:
            raise ValueError("Credential cannot be sent as model input")
        digest = sha256(_json([self.scope,ENDPOINT,payload]).encode("utf-8")).hexdigest()
        self.last_receipt = {}
        for attempt in range(3):
            ticket,client_id,values = self._start(digest,payload)
            if values is not None:
                return values
            start = monotonic()
            try:
                data = self.transport(ENDPOINT, payload, {"Authorization":"Bearer "+self._key,"X-Client-Request-Id":client_id})
            except (chat.ChatError, TimeoutError, OSError) as exc:
                code = getattr(exc, "http_status", None)
                detail = getattr(exc, "provider_error_code", "") or ""
                if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", detail) or self._key in detail:
                    detail = ""
                reason = f"http_{code}" if type(code) is int else "provider_connection"
                if detail:
                    reason += "_"+detail
                self._settle(ticket, "failed" if code and code<500 and code!=408 else "unconfirmed", monotonic()-start, error=reason)
                if detail in {"insufficient_quota","billing_hard_limit_reached"} or (code is not None and code not in (408,409,429,500,502,503,504)) or attempt==2:
                    raise NewsProviderError(reason) from None
                sleep(2**(attempt+1))
                continue
            meta, identity_error = provider_response_identity(data, self.MODEL_NAME, self._key)
            usage = _usage(data)
            rid = data.get("id")
            if not isinstance(rid,str) or not re.fullmatch(r"resp_[a-zA-Z0-9_-]{1,200}", rid) or self._key in rid:
                rid = None
            try:
                if identity_error or not meta.get("response_model") or not rid:
                    raise NewsProviderError(identity_error or "missing_response_identity")
                if not usage:
                    raise NewsProviderError("missing_response_usage")
                values = _choices(data, allowed)
            except NewsProviderError as exc:
                self._settle(ticket,"failed",monotonic()-start,identity=meta,response_id=rid,usage=usage,error=str(exc))
                raise
            self._settle(ticket,"completed",monotonic()-start,identity=meta,response_id=rid,usage=usage,values=values)
            return values

    _constrained = complete_fields

    def choose_fields(self, messages, instruction, field_choices):
        rows = [dict(m,allowed_outputs=list(field_choices[m["ref"]])) for m in messages]
        picks = self.complete_fields(rows, instruction, field_choices=field_choices)
        receipt = self.last_receipt.copy()
        return dict(status="completed", reason="ok", model=self.MODEL_NAME, engine=self.ENGINE_NAME, weights_sha256=None,
                    choices=picks, elapsed_ms=receipt["elapsed_ms"], provider_receipt=receipt)

    def route(self, evidence):
        ids,messages = model_tools._evidence(evidence,300)
        base = dict(model=self.MODEL_NAME, engine=self.ENGINE_NAME, weights_sha256=None,label_policy=self.WORKFLOW_POLICY)
        if not ids:
            return dict(base,status="skipped",reason="no_evidence",labels=[])
        labels = model_tools._route(messages,constrain=self.complete_fields)
        return dict(base,status="completed",reason="ok",provider_receipt=self.last_receipt.copy(),
                    labels=[dict(evidence_id=eid,route=labels[m["ref"]]) for eid,m in zip(ids,messages,strict=True)])
