"""Offline session handoff tests; no sockets, subprocesses, or credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from memory_training import session_research_client as session

SCHEMA = {"type": "object", "properties": {"answer": {"type": "string", "pattern": "^[^0-9]*$"}},
          "required": ["answer"], "additionalProperties": False}


class SessionResearchClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.folder = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def make(self, **kwargs):
        kwargs.setdefault("timeout_seconds", .01)
        return session.SessionResearchClient(self.folder, **kwargs)

    def request(self, api, data=None, schema=None):
        return api.request("distill", "Return qualitative JSON.", data if data is not None else {"observation": "中文觀察"},
                           schema if schema is not None else SCHEMA)

    def queue(self, api, data=None, schema=None):
        with self.assertRaises(session.SessionRequestTimeout):
            self.request(api, data, schema)
        record = api.diagnostics()[-1]
        path = Path(record["request_path"])
        return record, json.loads(path.read_text(encoding="utf-8"))

    def respond(self, record, value=None, envelope=None):
        value = {"answer": "定性觀察\n原因尚未驗證。"} if value is None else value
        envelope = {"request_id": record["request_id"], "value": value} if envelope is None else envelope
        path = Path(record["response_path"])
        staging = path.with_suffix(".tmp")
        staging.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
        staging.replace(path)
        return path

    def test_queue_identity_reservation_and_pending_resume_without_redispatch(self):
        api = self.make()
        record, queued = self.queue(api)
        expected = {key: queued[key] for key in ("kind", "instruction", "data", "schema")}
        expected_hash = hashlib.sha256(session._dump(expected).encode("utf-8")).hexdigest()
        self.assertEqual(queued["request_id"], expected_hash)
        self.assertEqual(set(queued), {"request_id", "kind", "instruction", "data", "schema"})
        request_path = Path(record["request_path"])
        original_bytes, original_mtime = request_path.read_bytes(), request_path.stat().st_mtime_ns
        with closing(sqlite3.connect(api.ledger_path)) as db:
            self.assertEqual(db.execute("SELECT status,queued FROM requests").fetchone(), ("pending", 1))
        resumed = self.make(timeout_seconds=.02)
        with self.assertRaises(session.SessionRequestTimeout):
            self.request(resumed)
        self.assertEqual(request_path.read_bytes(), original_bytes)
        self.assertEqual(request_path.stat().st_mtime_ns, original_mtime)
        self.assertEqual(resumed.summary()["calls_reserved"], 1)
        self.assertEqual(resumed.summary()["calls_pending"], 1)

    def test_operator_response_is_validated_then_cached_across_restart(self):
        api = self.make()
        record, _ = self.queue(api)
        self.respond(record)
        first = self.request(api)
        self.assertFalse(first["cached"])
        self.assertEqual(first["value"], {"answer": "定性觀察\n原因尚未驗證。"})
        self.assertIsNone(first["usage"])
        with patch.object(session.SessionResearchClient, "_read_response", wraps=api._read_response) as read:
            cached = self.request(api)
            self.assertTrue(cached["cached"])
            read.assert_called_once()
        cached = self.request(self.make())
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["request_id"], first["request_id"])
        self.assertEqual(api.summary()["calls_reserved"], 1)
        self.assertEqual(api.summary()["calls_completed"], 1)

    def test_accounting_does_not_fabricate_api_costs_or_account_quota(self):
        api = self.make()
        record, _ = self.queue(api)
        self.respond(record)
        result = self.request(api)
        summary = api.summary()
        self.assertEqual(summary["mode"], "codex_session")
        self.assertEqual(summary["model"], "codex/current-session")
        self.assertEqual(summary["billing_source"], "Codex quota")
        self.assertEqual(summary["external_api_calls"], 0)
        for key in ("cost_usd", "observed_cost_usd", "reserved_cost_usd", "remaining_budget_usd",
                    "usage", "prompt_tokens", "completion_tokens", "quota_remaining"):
            self.assertIsNone(summary[key])
        self.assertIsNone(result["metadata"]["cost_usd"])
        self.assertIn("not account-wide", summary["call_limit_scope"])
        self.assertIn("not cryptographically verified", result["metadata"]["provenance"])

    def test_cap_counts_pending_and_completed_and_settings_cannot_be_raised(self):
        api = self.make(max_calls=1)
        record, _ = self.queue(api)
        with self.assertRaises(session.BudgetExceeded):
            self.request(api, {"different": True})
        self.respond(record)
        self.request(api)
        with self.assertRaises(session.BudgetExceeded):
            self.request(api, {"different": True})
        with self.assertRaisesRegex(session.SessionResearchError, "frozen"):
            self.make(max_calls=2)
        self.assertEqual(len(list(api.requests_dir.glob("*.json"))), 1)

    def test_invalid_response_envelopes_and_values_are_blocked_without_retry(self):
        bad = [None, [], {"value": {"answer": "ok"}}, {"request_id": "wrong", "value": {"answer": "ok"}},
               {"request_id": "replace", "value": {"answer": "ok"}, "extra": True},
               {"request_id": "replace", "value": {"answer": "3.35%"}},
               {"request_id": "replace", "value": {"answer": 3}},
               {"request_id": "replace", "value": {}}]
        for index, envelope in enumerate(bad):
            with self.subTest(index=index):
                api = session.SessionResearchClient(self.folder / str(index), timeout_seconds=.01)
                record, _ = self.queue(api)
                if isinstance(envelope, dict) and envelope.get("request_id") == "replace":
                    envelope["request_id"] = record["request_id"]
                Path(record["response_path"]).write_text(json.dumps(envelope), encoding="utf-8")
                with self.assertRaises(session.SessionResponseError):
                    self.request(api)
                self.assertEqual(api.summary()["calls_failed"], 1)
                with self.assertRaisesRegex(session.SessionResearchError, "redispatch is blocked"):
                    self.request(api)
                self.assertEqual(api.summary()["calls_reserved"], 1)

    def test_invalid_json_duplicate_keys_nonfinite_and_oversized_responses(self):
        raw_values = [b"not JSON", b'{"request_id":"x","request_id":"y","value":{}}',
                      b'{"request_id":"x","value":{"number":NaN}}', b"x" * 257]
        for index, raw in enumerate(raw_values):
            with self.subTest(index=index):
                api = session.SessionResearchClient(self.folder / str(index), max_response_bytes=256, timeout_seconds=.01)
                record, _ = self.queue(api)
                Path(record["response_path"]).write_bytes(raw)
                with self.assertRaises(session.SessionResponseError):
                    self.request(api)
                self.assertEqual(api.summary()["calls_failed"], 1)

    def test_modifying_queued_input_blocks_response_and_cache(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                api = session.SessionResearchClient(self.folder / str(completed), timeout_seconds=.01)
                record, queued = self.queue(api)
                self.respond(record)
                if completed:
                    self.request(api)
                queued["instruction"] = "Tampered instruction"
                Path(record["request_path"]).write_text(session._dump(queued), encoding="utf-8")
                with self.assertRaisesRegex(session.SessionResponseError, "modified"):
                    self.request(api)
                self.assertEqual(api.summary()["calls_reserved"], 1)

    def test_deleting_queued_request_does_not_redispatch(self):
        api = self.make()
        record, _ = self.queue(api)
        Path(record["request_path"]).unlink()
        with self.assertRaisesRegex(session.SessionResponseError, "redispatch is blocked"):
            self.request(api)
        self.assertFalse(Path(record["request_path"]).exists())
        self.assertEqual(api.summary()["calls_reserved"], 1)

    def test_completed_response_bytes_cannot_be_replaced_even_with_valid_schema(self):
        api = self.make()
        record, _ = self.queue(api)
        self.respond(record, {"answer": "original"})
        self.request(api)
        self.respond(record, {"answer": "replacement"})
        with self.assertRaisesRegex(session.SessionResponseError, "modified"):
            self.request(api)
        self.assertEqual(api.summary()["calls_reserved"], 1)

    def test_stored_response_cache_tampering_is_detected(self):
        api = self.make()
        record, _ = self.queue(api)
        self.respond(record)
        self.request(api)
        with closing(sqlite3.connect(api.ledger_path)) as db, db:
            db.execute("UPDATE requests SET response_json='{}'")
        with self.assertRaisesRegex(session.SessionResponseError, "modified"):
            self.request(api)

    def test_missing_completed_response_is_not_served_from_unverified_cache(self):
        api = self.make()
        record, _ = self.queue(api)
        response = self.respond(record)
        self.request(api)
        response.unlink()
        with self.assertRaisesRegex(session.SessionResponseError, "missing"):
            self.request(api)

    def test_input_limits_unsupported_schemas_and_secrets_never_queue(self):
        api = self.make()
        cases = [{"api_key": "fake-secret"}, {"text": "sk-" "or-v1-offline-fake-secret-123456789"},
                 {"text": "Bea" "rer offline-secret-123456789"}, {"text": "x" * 12001}]
        for data in cases:
            with self.subTest(keys=list(data)), self.assertRaises(session.SessionResearchError):
                self.request(api, data)
        with self.assertRaises(session.ResearchClientError):
            self.request(api, schema={"type": "object", "pattern": "arbitrary"})
        self.assertEqual(api.summary()["calls_reserved"], 0)
        self.assertFalse(list(api.requests_dir.glob("*.json")))
        self.assertNotIn(b"fake-secret", api.ledger_path.read_bytes())

    def test_secret_response_is_not_copied_to_ledger_or_exception(self):
        key = "sk-" "or-v1-offline-fake-secret-123456789"
        for index, text in enumerate((key, ''.join('\\u%04x' % ord(c) for c in key))):
            with self.subTest(index=index):
                api = session.SessionResearchClient(self.folder / str(index), timeout_seconds=.01)
                record, _ = self.queue(api)
                self.respond(record, {"answer": text})
                with self.assertRaises(session.SessionResponseError) as caught:
                    self.request(api)
                self.assertNotIn(key, str(caught.exception))
                self.assertNotIn(key.encode(), api.ledger_path.read_bytes())
                with closing(sqlite3.connect(api.ledger_path)) as db:
                    self.assertIsNone(db.execute("SELECT response_json FROM requests").fetchone()[0])

    def test_interrupt_retains_pending_reservation_and_original_request(self):
        api = self.make(timeout_seconds=1)
        with patch.object(session.time, "sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.request(api)
        self.assertEqual(api.summary()["calls_pending"], 1)
        self.assertEqual(api.summary()["calls_reserved"], 1)
        record = api.diagnostics()[0]
        stamp = Path(record["request_path"]).stat().st_mtime_ns
        self.respond(record)
        self.request(self.make())
        self.assertEqual(Path(record["request_path"]).stat().st_mtime_ns, stamp)

    def test_reservation_exists_before_operator_can_see_published_request(self):
        api = self.make()
        original = Path.rename
        observations = []
        def verify(path, target):
            if path.parent == api.requests_dir:
                with closing(sqlite3.connect(api.ledger_path)) as db:
                    observations.append(db.execute("SELECT status FROM requests").fetchone()[0])
            return original(path, target)
        if session.os.name == "nt":
            with patch.object(Path, "rename", verify):
                self.queue(api)
        else:
            original_link = session.os.link
            def link(source, target):
                with closing(sqlite3.connect(api.ledger_path)) as db:
                    observations.append(db.execute("SELECT status FROM requests").fetchone()[0])
                return original_link(source, target)
            with patch.object(session.os, "link", link):
                self.queue(api)
        self.assertEqual(observations, ["pending"])

    def test_concurrent_different_requests_cannot_exceed_cap(self):
        self.make(max_calls=1)
        barrier = threading.Barrier(2)
        def reserve(index):
            api = self.make(max_calls=1)
            barrier.wait(timeout=5)
            try:
                self.request(api, {"index": index})
            except session.SessionRequestTimeout:
                return "pending"
            except session.BudgetExceeded:
                return "capped"
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(reserve, (1, 2)))
        self.assertEqual(sorted(result), ["capped", "pending"])
        self.assertEqual(self.make(max_calls=1).summary()["calls_reserved"], 1)
        self.assertEqual(len(list((self.folder / "session_requests").glob("*.json"))), 1)

    def test_timeout_bounds_are_validated_without_external_work(self):
        for timeout in (0, -1, 1801, float("nan"), float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaises(session.SessionResearchError):
                self.make(timeout_seconds=timeout)


if __name__ == "__main__":
    unittest.main()
