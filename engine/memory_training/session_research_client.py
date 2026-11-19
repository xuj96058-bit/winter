"""Durable handoff to the current Codex session, with no external API calls.

An operator reads session_requests/<request_id>.json and atomically writes
session_responses/<request_id>.json as {"request_id": ..., "value": {...}}.
Files establish content integrity, not the identity of the responding operator.
The local request cap is not an account-wide Codex quota measurement. No token
or monetary usage is inferred. Pending requests survive timeout/interruption.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .research_client import (
    BudgetExceeded, ResearchClientError, _check_schema, _dump, _json, _matches,
)


MODEL = "codex/current-session"
BILLING_SOURCE = "Codex quota"
_SECRET_PATTERN = re.compile(
    r"sk-(?:or-v1-|proj-|svcacct-)?[A-Za-z0-9_-]{16,}|"
    r"gh[opusr]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._~-]{8,}", re.IGNORECASE)
_SECRET_FIELDS = {"api_key", "apikey", "authorization", "access_token", "refresh_token", "password", "client_secret"}


class SessionResearchError(ResearchClientError):
    pass


class SessionRequestTimeout(SessionResearchError):
    """The request stays pending and may resume without redispatch."""


class SessionResponseError(SessionResearchError):
    pass


def _reject_secrets(value, depth=0):
    """Reject recognizable credentials without reading environment/auth files."""
    if depth > 64:
        raise SessionResponseError("JSON nesting exceeds the session limit.")
    if isinstance(value, dict):
        for name, item in value.items():
            if isinstance(name, str) and name.lower() in _SECRET_FIELDS and isinstance(item, str) and item:
                raise SessionResponseError("Credential-like data is not permitted in session files.")
            _reject_secrets(name, depth + 1)
            _reject_secrets(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _reject_secrets(item, depth + 1)
    elif isinstance(value, str):
        decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), value)
        if _SECRET_PATTERN.search(value) or _SECRET_PATTERN.search(decoded):
            raise SessionResponseError("Credential-like data is not permitted in session files.")
        if value.lstrip().startswith(('"', '{', '[')):
            try:
                nested = _json(value)
            except (ValueError, TypeError, RecursionError):
                return
            if nested != value:
                _reject_secrets(nested, depth + 1)


class SessionResearchClient:
    def __init__(self, output_dir, max_calls=6, max_input_chars=12000,
                 max_response_bytes=131072, timeout_seconds=1800):
        if any(type(value) is not int or value <= 0 for value in (max_calls, max_input_chars, max_response_bytes)):
            raise SessionResearchError("Session call and size limits must be positive integers.")
        if max_response_bytes > 1024 * 1024 or max_input_chars > 1024 * 1024:
            raise SessionResearchError("Session JSON limits cannot exceed one MiB.")
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or not 0 < timeout_seconds <= 1800):
            raise SessionResearchError("Session timeout must be greater than zero and at most 1800 seconds.")
        self.output = Path(output_dir).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.requests_dir = self.output / "session_requests"
        self.responses_dir = self.output / "session_responses"
        self.ledger_path = self.output / "session_ledger.db"
        for directory in (self.requests_dir, self.responses_dir):
            if directory.is_symlink() or not directory.resolve().is_relative_to(self.output):
                raise SessionResearchError("Session directory must remain inside the output directory.")
            directory.mkdir(exist_ok=True)
        if self.ledger_path.is_symlink():
            raise SessionResearchError("Session ledger cannot be a symbolic link.")
        self.timeout_seconds = float(timeout_seconds)
        self._settings = {"version": 1, "model": MODEL, "billing_source": BILLING_SOURCE,
                          "max_calls": max_calls, "max_input_chars": max_input_chars,
                          "max_response_bytes": max_response_bytes}
        self._settings_json = _dump(self._settings)
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                    status TEXT NOT NULL, queued INTEGER NOT NULL DEFAULT 0,
                    response_json TEXT, response_sha256 TEXT, error_code TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT);
            """)
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
            if row is None:
                if db.execute("SELECT count(*) FROM requests").fetchone()[0]:
                    raise SessionResearchError("Session ledger settings are missing; refusing to reset its cap.")
                db.execute("INSERT INTO settings(id,body) VALUES(1,?)", (self._settings_json,))
            elif row[0] != self._settings_json:
                raise SessionResearchError("Session ledger settings differ; request and size limits are frozen.")

    def _connect(self):
        db = sqlite3.connect(self.ledger_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _paths(self, request_id):
        return (self.requests_dir / (request_id + ".json"), self.responses_dir / (request_id + ".json"))

    @staticmethod
    def _read_file(path, limit):
        if path.is_symlink() or not path.resolve().is_relative_to(path.parent.resolve()):
            raise SessionResponseError("Session file cannot redirect to another location.")
        try:
            with path.open("rb") as stream:
                raw = stream.read(limit + 1)
        except OSError:
            raise SessionResponseError("Session file is missing or unreadable.") from None
        if len(raw) > limit:
            raise SessionResponseError("Session file exceeds its byte limit.")
        return raw

    def _claim(self, request_id, payload_json):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            settings = db.execute("SELECT body FROM settings WHERE id=1").fetchone()
            if settings is None or settings[0] != self._settings_json:
                raise SessionResearchError("Session ledger settings changed; request blocked.")
            row = db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is not None:
                if row["payload_json"] != payload_json:
                    raise SessionResponseError("Stored session request was modified.")
                if row["status"] == "error":
                    raise SessionResearchError("This session request failed validation; redispatch is blocked.")
                return dict(row)
            if any(path.exists() for path in self._paths(request_id)):
                raise SessionResponseError("Untracked session files already exist; request blocked.")
            if db.execute("SELECT count(*) FROM requests").fetchone()[0] >= self._settings["max_calls"]:
                raise BudgetExceeded("The local session request limit has been reached.")
            db.execute("INSERT INTO requests(request_id,payload_json,status) VALUES(?,?,'pending')",
                       (request_id, payload_json))
        # The reservation is durably committed before any operator-visible file.
        return {"status": "pending", "queued": 0, "response_json": None, "response_sha256": None}

    def _queue_bytes(self, request_id, payload_json):
        return _dump({"request_id": request_id, **_json(payload_json)}).encode("utf-8")

    def _verify_queue(self, request_id, payload_json):
        path, _ = self._paths(request_id)
        expected = self._queue_bytes(request_id, payload_json)
        if self._read_file(path, len(expected)) != expected:
            raise SessionResponseError("Queued session request was modified.")

    def _ensure_queued(self, request_id, payload_json):
        path, _ = self._paths(request_id)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,queued,payload_json FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None or row["payload_json"] != payload_json or row["status"] == "error":
                raise SessionResponseError("Session request state changed; queue publication blocked.")
            if path.exists():
                self._verify_queue(request_id, payload_json)
            elif row["queued"]:
                raise SessionResponseError("A previously queued session request is missing; redispatch is blocked.")
            else:
                temporary = self.requests_dir / ("." + request_id + "." + uuid.uuid4().hex + ".tmp")
                try:
                    with temporary.open("xb") as stream:
                        stream.write(self._queue_bytes(request_id, payload_json))
                        stream.flush()
                        os.fsync(stream.fileno())
                    # Windows rename refuses existing targets; POSIX rename
                    # overwrites them, so use a no-overwrite hard link there.
                    if os.name == "nt":
                        temporary.rename(path)
                    else:
                        os.link(temporary, path)
                except OSError:
                    raise SessionResearchError("Session queue could not be published atomically.") from None
                finally:
                    temporary.unlink(missing_ok=True)
            db.execute("UPDATE requests SET queued=1 WHERE request_id=?", (request_id,))

    def _read_response(self, request_id, schema):
        _, path = self._paths(request_id)
        raw = self._read_file(path, self._settings["max_response_bytes"])
        try:
            envelope = _json(raw.decode("utf-8-sig"))
            _dump(envelope)  # Reject overflow to nonfinite floats and non-JSON values.
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise SessionResponseError("Session response is not finite, strict JSON.") from None
        _reject_secrets(envelope)
        if (not isinstance(envelope, dict) or set(envelope) != {"request_id", "value"}
                or envelope["request_id"] != request_id):
            raise SessionResponseError("Session response envelope does not match its request.")
        if not isinstance(envelope["value"], dict) or not _matches(envelope["value"], schema):
            raise SessionResponseError("Session response does not match its object schema.")
        return envelope, hashlib.sha256(raw).hexdigest()

    def _result(self, request_id, envelope, cached):
        request_path, response_path = self._paths(request_id)
        return {"request_id": request_id, "value": envelope["value"], "usage": None, "cached": cached,
                "metadata": {"model": MODEL, "billing_source": BILLING_SOURCE, "external_api_calls": 0,
                             "cost_usd": None, "request_path": str(request_path), "response_path": str(response_path),
                             "provenance": "operator-supplied response; operator identity is not cryptographically verified"}}

    def _accept(self, request_id, envelope, response_hash):
        canonical = _dump(envelope)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,response_json,response_sha256 FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None or row["status"] == "error":
                raise SessionResponseError("Session request is no longer pending or completed.")
            if row["status"] == "completed":
                if row["response_json"] != canonical or row["response_sha256"] != response_hash:
                    raise SessionResponseError("Completed session response was modified.")
                return self._result(request_id, envelope, True)
            db.execute("UPDATE requests SET status='completed',response_json=?,response_sha256=?,finished_at=CURRENT_TIMESTAMP WHERE request_id=? AND status='pending'",
                       (canonical, response_hash, request_id))
        return self._result(request_id, envelope, False)

    def _mark_invalid(self, request_id):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE requests SET status='error',error_code='session_validation_failed',finished_at=CURRENT_TIMESTAMP WHERE request_id=?",
                       (request_id,))

    def request(self, kind, instruction, data, schema):
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", kind):
            raise SessionResearchError("Session request kind must be a short identifier.")
        if not isinstance(instruction, str) or not instruction.strip():
            raise SessionResearchError("Session request needs a nonempty instruction.")
        _check_schema(schema)
        try:
            payload_json = _dump({"kind": kind, "instruction": instruction, "data": data, "schema": schema})
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise SessionResearchError("Session request must contain finite JSON only.") from None
        if len(payload_json) > self._settings["max_input_chars"]:
            raise SessionResearchError("Session request exceeds max_input_chars.")
        payload = _json(payload_json)
        _reject_secrets(payload)
        request_id = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        deadline = time.monotonic() + self.timeout_seconds
        try:
            row = self._claim(request_id, payload_json)
            self._ensure_queued(request_id, payload_json)
            _, response_path = self._paths(request_id)
            if row["status"] == "completed" or response_path.exists():
                self._verify_queue(request_id, payload_json)
                envelope, response_hash = self._read_response(request_id, payload["schema"])
                return self._accept(request_id, envelope, response_hash)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SessionRequestTimeout("Session response wait timed out; request remains pending: " + request_id)
                time.sleep(min(1.0, remaining))
                self._verify_queue(request_id, payload_json)
                if response_path.exists():
                    envelope, response_hash = self._read_response(request_id, payload["schema"])
                    return self._accept(request_id, envelope, response_hash)
        except SessionResponseError:
            self._mark_invalid(request_id)
            raise

    def diagnostics(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT request_id,status,queued,error_code FROM requests ORDER BY created_at,request_id").fetchall()
        return [{**dict(row), "request_path": str(self._paths(row["request_id"])[0]),
                 "response_path": str(self._paths(row["request_id"])[1])} for row in rows]

    def summary(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT status FROM requests").fetchall()
        return {"mode": "codex_session", "model": MODEL, "billing_source": BILLING_SOURCE,
                "external_api_calls": 0, "max_calls": self._settings["max_calls"],
                "calls_reserved": len(rows), "calls_completed": sum(row["status"] == "completed" for row in rows),
                "calls_pending": sum(row["status"] == "pending" for row in rows),
                "calls_failed": sum(row["status"] == "error" for row in rows),
                "remaining_calls": max(0, self._settings["max_calls"] - len(rows)),
                "cost_usd": None, "observed_cost_usd": None, "reserved_cost_usd": None,
                "remaining_budget_usd": None, "usage": None, "prompt_tokens": None, "completion_tokens": None,
                "quota_remaining": None, "call_limit_scope": "local research requests only; not account-wide Codex quota",
                "session_requests_dir": str(self.requests_dir), "session_responses_dir": str(self.responses_dir)}
