"""Step 4 acceptance tests: single-layer retry, timeout budget handling, CAS news store, WAL concurrency."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sqlite3
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import runtime
runtime.configure(preserve_test_env=True)

from early_winter_news.analysis_errors import ProviderAPIError
from early_winter_news.llm_transport import CallPolicy, execute_with_retry
from early_winter_news.news_service import compute_telegram_gap, read_status
from early_winter_news.news_store import NewsStore
from early_winter_news.rss_pipeline import analyze_pending
from early_winter_news.telegram_source import TelegramConfig, sync_once
from winter_agents import research_budget


class TestStep4RetryCasAndSqlite(unittest.TestCase):
    @staticmethod
    def _article(index=1):
        return {
            "source_id": "rthk_finance", "source_name": "RTHK", "source_kind": "media",
            "region": "hong_kong", "title": f"News {index}", "url": f"https://example.invalid/item{index}",
            "published_at": "2026-12-11T08:00:00+08:00", "content": f"Article body {index}.",
            "content_scope": "full_text",
        }

    def test_queue_counts_actual_sends_across_restarts_and_respects_config(self):
        from early_winter_news.analyzer import analyze_news
        for status, expected in [(401, 1), (403, 1), (429, 3), (503, 3)]:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                db, ledger = Path(tmp) / "news.sqlite3", Path(tmp) / "ledger.sqlite3"
                with NewsStore(db) as store:
                    store.ingest([self._article()], queue_notifications=False)
                def analyze(text):
                    return analyze_news(text, provider="anthropic", model="claude-sonnet-5",
                                        api_key="test-only", budget_db=ledger)

                with patch("early_winter_news.llm_providers.requests.post",
                           return_value=Mock(status_code=status)) as post:
                    for _ in range(4):
                        with NewsStore(db) as store:
                            analyze_pending(store, limit=5, analyzer=analyze, config_version="model-1")
                    self.assertEqual(post.call_count, expected)
                with closing(sqlite3.connect(ledger)) as con:
                    self.assertEqual(con.execute(
                        "SELECT COUNT(*), COUNT(DISTINCT job_id) FROM daily_budget_ledger"
                    ).fetchone(), (expected, 1))
                with NewsStore(db) as store:
                    self.assertEqual(store.pending(), [])
                    out = analyze_pending(store, analyzer=lambda _: {}, config_version="model-2")
                    self.assertEqual(out["analyzed"], 1)

    def test_only_current_item_claimed_and_rejected_budget_consumes_no_attempt(self):
        from winter_agents.paid_calls import PaidBudgetError
        with NewsStore(":memory:") as store:
            store.ingest([self._article(1), self._article(2)], queue_notifications=False)
            counts = []
            def denied(_):
                counts.append(store.connection.execute(
                    "SELECT count(*) FROM articles WHERE analysis_claim_token IS NOT NULL"
                ).fetchone()[0])
                raise PaidBudgetError("denied")
            analyze_pending(store, limit=2, analyzer=denied)
            self.assertEqual(counts, [1])
            self.assertEqual(store.connection.execute("SELECT sum(analysis_attempts) FROM articles").fetchone()[0], 0)
            self.assertEqual(analyze_pending(store, limit=2, analyzer=lambda _: {})["analyzed"], 2)

    def test_missing_key_does_not_consume_attempts_or_poison_the_queue(self):
        from early_winter_news.analyzer import analyze_news
        with NewsStore(":memory:") as store, patch("early_winter_news.analyzer.OpenAI") as client:
            store.ingest([self._article()], queue_notifications=False)
            for provider in (None, "openai"):
                def no_key(text):
                    return analyze_news(text, provider=provider, api_key="")
                self.assertEqual(analyze_pending(store, analyzer=no_key)["failed"], 1)
            client.assert_not_called()
            counts = store.connection.execute("SELECT analysis_attempts, analysis_terminal FROM articles").fetchone()
            self.assertEqual(tuple(counts), (0, 0))
            self.assertEqual(analyze_pending(store, analyzer=lambda _: {})["analyzed"], 1)

    def test_expired_unreclaimed_token_cannot_write_or_trigger_paid_request(self):
        from early_winter_news.analyzer import analyze_news
        with NewsStore(":memory:") as store:
            store.ingest([self._article()], queue_notifications=False)
            old = store.claim_pending(limit=1, lease_seconds=0)[0]
            self.assertFalse(store.mark_analyzed(old["id"], {}, claim_token=old["claim_token"]))
            self.assertFalse(store.mark_error(old["id"], "late", claim_token=old["claim_token"]))
            with patch("early_winter_news.llm_providers.requests.post") as post:
                outcome = analyze_pending(store, lease_seconds=0, analyzer=lambda body: analyze_news(
                    body, provider="anthropic", model="claude-sonnet-5", api_key="test-only"))
                self.assertEqual(outcome["stale_skipped"], 1)
                post.assert_not_called()

    def test_recovered_telegram_gap_survives_poll_and_reopen(self):
        config = TelegramConfig("123456:" + "a" * 30, -1001234567890)
        start = datetime(2026, 12, 1, 2, tzinfo=timezone.utc)
        client = SimpleNamespace(has_webhook=lambda: False, get_updates=lambda _offset: [])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"NEWS_DATA_DIR": tmp}):
            root = Path(tmp)
            path = root / "telegram.sqlite3"
            for hour in (0, 18, 19):
                result = sync_once(config, path, now=start + timedelta(hours=hour), client=client)
                self.assertEqual(result["status"], "ok")
            gap = read_status(root, now=start + timedelta(hours=20))["telegram_gap"]
            self.assertTrue(gap["gap_warning"])
            self.assertEqual(gap["gap_hours"], 18)
            self.assertEqual(gap["gap_start"], start.isoformat())
            other = TelegramConfig(config.token, config.chat_id - 1)
            sync_once(other, path, now=start + timedelta(hours=21), client=client)
            self.assertFalse(read_status(root, now=start + timedelta(hours=21))["telegram_gap"]["gap_warning"])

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

    def test_simultaneous_first_opens_enable_wal_and_complete_migration(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=5) as pool:
            db = Path(tmp) / "cold-start.sqlite3"
            gate = Barrier(5, timeout=10)

            def open_store():
                gate.wait()
                with NewsStore(db) as store:
                    self.assertEqual(store.connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                    return store.claim_pending(limit=1)

            futures = [pool.submit(open_store) for _ in range(5)]
            self.assertEqual([future.result() for future in futures], [[]] * 5)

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
