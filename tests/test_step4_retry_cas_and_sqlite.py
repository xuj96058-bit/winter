"""Step 4 acceptance tests: single-layer retry, timeout budget handling, CAS news store, WAL concurrency."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

import runtime
runtime.configure(preserve_test_env=True)

from early_winter_news.analysis_errors import ProviderAPIError
from early_winter_news.llm_transport import CallPolicy, execute_with_retry
from early_winter_news.news_service import compute_telegram_gap
from early_winter_news.news_store import NewsStore
from winter_agents import research_budget


class TestStep4RetryCasAndSqlite(unittest.TestCase):
    def test_429_retries_then_succeeds_and_401_stops_immediately(self):
        policy = CallPolicy("test", per_attempt_timeout=5.0, overall_deadline_seconds=30.0, max_attempts=3, base_backoff_seconds=0.01)
        calls = []

        def flaky(_timeout):
            calls.append(1)
            if len(calls) < 3:
                raise ProviderAPIError(429)
            return "ok"

        self.assertEqual(execute_with_retry(flaky, policy=policy, sleep_fn=lambda _: None), "ok")
        self.assertEqual(len(calls), 3)

        bad_calls = []
        def invalid_key(_timeout):
            bad_calls.append(1)
            raise ProviderAPIError(401)

        with self.assertRaises(ProviderAPIError):
            execute_with_retry(invalid_key, policy=policy, sleep_fn=lambda _: None)
        self.assertEqual(len(bad_calls), 1)

    def test_timeout_records_uncertain_spend_and_prevents_budget_overrun(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "budget.sqlite3"
            t0 = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
            policy = CallPolicy("timeout-test", per_attempt_timeout=2.0, overall_deadline_seconds=20.0, max_attempts=3, base_backoff_seconds=0.01)
            attempts = []

            def before(_attempt):
                res = research_budget.reserve_paid_call(
                    db, job_id="job-timeout", stage="a1", requested_usd=1.0, job_limit_usd=1.5, now=t0
                )
                if res is None:
                    raise RuntimeError("budget_exhausted")
                return res["reservation_id"]

            def in_flight(rid):
                research_budget.mark_call_in_flight(db, rid, now=t0)

            def outcome(rid, status, _payload):
                if status == "uncertain_timeout":
                    research_budget.settle_paid_call(db, rid, actual_usd=None, conservative_estimate=True, now=t0)
                elif status == "released":
                    research_budget.settle_paid_call(db, rid, actual_usd=0.0, released=True, now=t0)

            def always_timeout(_t):
                attempts.append(1)
                raise TimeoutError("read timeout")

            with self.assertRaisesRegex(RuntimeError, "budget_exhausted"):
                execute_with_retry(
                    always_timeout, policy=policy,
                    on_before_attempt=before, on_in_flight=in_flight, on_attempt_outcome=outcome,
                    sleep_fn=lambda _: None,
                )
            self.assertEqual(len(attempts), 1)
            with closing(sqlite3.connect(db)) as con:
                stat = research_budget.daily_budget_status(con, now=t0)
            self.assertAlmostEqual(stat["settled_usd"], 1.0)
            self.assertAlmostEqual(stat["conservative_estimated_usd"], 1.0)

    def test_stale_worker_cannot_wipe_newer_analyzed_result_and_caps_at_3_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "news.sqlite3"
            with NewsStore(db) as store:
                store.ingest([{
                    "source_id": "rthk_finance", "source_name": "RTHK", "source_kind": "media",
                    "region": "hong_kong", "title": "CAS Test", "url": "https://example.invalid/cas1",
                    "published_at": "2026-12-11T08:00:00+08:00", "summary": "body", "content": "full text",
                    "content_scope": "full_text",
                }], queue_notifications=False)

                claim_a = store.claim_pending(limit=1, config_version="v1", max_attempts=3, lease_seconds=0)[0]
                claim_b = store.claim_pending(limit=1, config_version="v1", max_attempts=3, lease_seconds=60)[0]
                ok_b = store.mark_analyzed(
                    claim_b["id"], {"summary": "good"},
                    expected_content_hash=claim_b["claimed_content_hash"],
                    claim_token=claim_b["claim_token"], config_version="v1",
                )
                self.assertTrue(ok_b)

                ok_a = store.mark_error(
                    claim_a["id"], "TimeoutError",
                    claim_token=claim_a["claim_token"],
                    expected_content_hash=claim_a["claimed_content_hash"], config_version="v1",
                )
                self.assertFalse(ok_a)
                rec = store.get_article(claim_b["id"])
                self.assertEqual(rec["status"], "analyzed")
                self.assertEqual(rec["analysis"]["summary"], "good")

    def test_max_three_attempts_enforced_and_wal_concurrent_rw(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "news.sqlite3"
            with NewsStore(db) as store:
                mode = store.connection.execute("PRAGMA journal_mode").fetchone()[0].lower()
                self.assertEqual(mode, "wal")
                store.ingest([{
                    "source_id": "rthk_finance", "source_name": "RTHK", "source_kind": "media",
                    "region": "hong_kong", "title": "Retry Cap", "url": "https://example.invalid/cap",
                    "published_at": "2026-12-11T08:00:00+08:00", "summary": "body", "content": "full",
                    "content_scope": "full_text",
                }], queue_notifications=False)
                for _ in range(3):
                    batch = store.claim_pending(limit=1, max_attempts=3, lease_seconds=60)
                    self.assertEqual(len(batch), 1)
                    store.mark_error(batch[0]["id"], "rate_limit", claim_token=batch[0]["claim_token"])
                self.assertEqual(store.claim_pending(limit=1, max_attempts=3, lease_seconds=60), [])

            def writer():
                with NewsStore(db) as s:
                    for i in range(15):
                        s.ingest([{
                            "source_id": "rthk_finance", "source_name": "RTHK", "source_kind": "media",
                            "region": "hong_kong", "title": f"Concurrent {i}", "url": f"https://example.invalid/c/{i}",
                            "published_at": "2026-12-11T08:00:00+08:00", "summary": "s", "content": "c",
                            "content_scope": "full_text",
                        }], queue_notifications=False)

            def reader():
                with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as con:
                    for _ in range(20):
                        con.execute("SELECT COUNT(*) FROM articles").fetchone()

            def updater():
                with NewsStore(db) as s:
                    for _ in range(10):
                        for item in s.claim_pending(limit=2, max_attempts=3, lease_seconds=60):
                            s.mark_analyzed(item["id"], {"summary": "ok"}, claim_token=item["claim_token"])

            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = [pool.submit(writer), pool.submit(reader), pool.submit(updater)]
                for f in futs:
                    f.result()

    def test_telegram_gap_detection(self):
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        ok = compute_telegram_gap((now - timedelta(hours=2)).isoformat(), now=now)
        self.assertFalse(ok["gap_warning"])
        gap = compute_telegram_gap((now - timedelta(hours=20)).isoformat(), now=now)
        self.assertTrue(gap["gap_warning"])
        self.assertGreater(gap["gap_hours"], 19.0)


if __name__ == "__main__":
    unittest.main()
