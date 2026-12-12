"""End-to-end integration tests verifying production wiring of Steps 3, 4, 5, and 7."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from unittest.mock import MagicMock, Mock, patch

import requests

import runtime
runtime.configure(preserve_test_env=True)

from early_winter_news.analysis_errors import ProviderAPIError
from early_winter_news.analyzer import analyze_news
from early_winter_news.news_service import read_status, telegram_cycle
from early_winter_news.news_store import NewsStore
from early_winter_news.notifications import NotificationConfig
from early_winter_news.research import generate_research_report, prepare_evidence
from early_winter_news.research_workflow import generate_research_workflow
from early_winter_news.rss_pipeline import analyze_pending
from early_winter_news.telegram_source import TelegramConfig, TelegramStore, sync_once
from winter_agents import coordinator_store, intent, research_budget
from winter_agents.coordinator import Coordinator

ROOT = Path(__file__).resolve().parents[1]


def _wait(coord: Coordinator, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = coord.get_job(job_id)
        if job["status"] in ("completed", "failed", "interrupted"):
            return job
        time.sleep(0.002)
    raise TimeoutError(job_id)


class TestProductionWiringIntegration(unittest.TestCase):
    def test_step3_coordinator_paid_a1_and_routing_write_and_enforce_daily_budget_ledger(self):
        calls = []

        def fake_a1(task, progress):
            calls.append(task["options"]["max_usd"])
            return {
                "type": "report",
                "title": "NVDA",
                "summary": "Synthetic paid research",
                "evidence": [],
                "costs": {"estimated_upper_usd": min(2.4, task["options"]["max_usd"])},
            }

        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), a1_runner=fake_a1, start_worker=False, daily_limit_usd=5.0)
            try:
                cid = coord.create_conversation("budget-e2e")["id"]
                opts = {"allow_paid": True, "research_mode": "investment_research", "max_usd": 2.5}

                # First paid job: spends $2.40 -> ledger settled_usd == 2.40, available == 2.60
                j1 = coord.submit(cid, "請深度研究 NVDA 財報", route="a1", options=opts, research_api_key="sk-test-1")
                self.assertTrue(coord.run_once())
                done1 = coord.get_job(j1["id"])
                self.assertEqual(done1["status"], "completed")
                with coord._db() as db:
                    stat1 = research_budget.daily_budget_status(db)
                    rows1 = db.execute("SELECT stage, state, charged_usd FROM daily_budget_ledger WHERE job_id=?", (j1["id"],)).fetchall()
                self.assertEqual(len(rows1), 1)
                self.assertEqual((rows1[0]["stage"], rows1[0]["state"]), ("a1", "settled"))
                self.assertAlmostEqual(stat1["settled_usd"], 2.4)
                self.assertAlmostEqual(stat1["available_usd"], 2.6)

                # Second paid job: spends another $2.40 -> settled_usd == 4.80, available == 0.20
                j2 = coord.submit(cid, "請深度研究 MSFT 財報", route="a1", options=opts, research_api_key="sk-test-2")
                self.assertTrue(coord.run_once())
                self.assertEqual(coord.get_job(j2["id"])["status"], "completed")
                with coord._db() as db:
                    stat2 = research_budget.daily_budget_status(db)
                self.assertAlmostEqual(stat2["settled_usd"], 4.8)
                self.assertAlmostEqual(stat2["available_usd"], 0.2)

                # Third paid job: only $0.20 left -> capped to $0.20, settles to $5.00 total
                j3 = coord.submit(cid, "請深度研究 AAPL 財報", route="a1", options=opts, research_api_key="sk-test-3")
                self.assertTrue(coord.run_once())
                self.assertEqual(coord.get_job(j3["id"])["status"], "completed")
                self.assertAlmostEqual(calls[-1], 0.2)
                with coord._db() as db:
                    stat3 = research_budget.daily_budget_status(db)
                self.assertAlmostEqual(stat3["settled_usd"], 5.0)
                self.assertAlmostEqual(stat3["available_usd"], 0.0)

                # Fourth paid job: daily $5 cap exhausted -> blocked before calling a1_runner
                before_calls = len(calls)
                j4 = coord.submit(cid, "請深度研究 AMZN 財報", route="a1", options=opts, research_api_key="sk-test-4")
                self.assertTrue(coord.run_once())
                done4 = coord.get_job(j4["id"])
                self.assertEqual(done4["status"], "failed")
                self.assertEqual(len(calls), before_calls)
            finally:
                coord.close()

    def test_step3_and_step4_paid_intent_classification_writes_ledger_and_retries_429_not_401(self):
        decision = {
            "intent": "chat",
            "reason": "一般問題直接回覆。",
            "question": "",
            "reference_job_id": "",
            "followup": False,
            "answer": "本機已收到你的問題。",
        }
        valid_resp = {
            "status": "completed",
            "output": [{
                "type": "function_call",
                "call_id": "call_1",
                "name": "classify_winter_request",
                "arguments": json.dumps(decision, ensure_ascii=False),
            }],
            "usage": {"input_tokens": 400, "output_tokens": 80},
        }

        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), start_worker=False, daily_limit_usd=5.0)
            try:
                cid = coord.create_conversation("classify-e2e")["id"]
                err_429 = HTTPError("https://api.openai.com/v1/responses", 429, "rate limit", {}, None)
                with patch.object(intent, "_post", side_effect=[err_429, valid_resp]) as post_mock, \
                     patch("early_winter_news.llm_transport.time.sleep"):
                    job = coord.submit(
                        cid,
                        "每次出糧留少少擺落去，依家開始點睇？",
                        options={"allow_paid": True, "max_usd": 1.0},
                        research_api_key="sk-valid-test-key",
                    )
                    self.assertEqual(job["routing"]["source"], "pending")
                    self.assertTrue(coord.run_once())

                self.assertEqual(post_mock.call_count, 2)
                done = coord.get_job(job["id"])
                self.assertEqual(done["status"], "completed")
                with coord._db() as db:
                    rows = db.execute(
                        "SELECT stage, attempt, state, charged_usd FROM daily_budget_ledger WHERE job_id=? ORDER BY attempt",
                        (job["id"],),
                    ).fetchall()
                    timings = coordinator_store.get_timings(db, job["id"])
                self.assertEqual([(r["stage"], r["attempt"], r["state"]) for r in rows], [
                    ("routing", 1, "released"),
                    ("routing", 2, "settled"),
                ])
                self.assertGreater(rows[1]["charged_usd"], 0.0)
                self.assertIsNotNone(timings.get("classify_ms"))
                self.assertIsNotNone(timings.get("execution_ms"))

                # 401 stops immediately without retrying
                err_401 = HTTPError("https://api.openai.com/v1/responses", 401, "unauthorized", {}, None)
                with patch.object(intent, "_post", side_effect=err_401) as post_401, \
                     patch("early_winter_news.llm_transport.time.sleep"):
                    with self.assertRaises(intent.IntentUnavailable):
                        intent.classify_intent("測試問題", [], "sk-bad-key", max_usd=0.08)
                self.assertEqual(post_401.call_count, 1)
            finally:
                coord.close()

    def test_step4_analyze_news_retries_429_stops_401_and_writes_budget_ledger(self):
        payload = {
            "extraction": {
                "event_type": "earnings",
                "entities": ["NVIDIA"],
                "fact": "Synthetic fact",
                "direction": "positive",
                "confidence": 0.85,
                "reasoning": "Synthetic reason",
            },
            "impacts": [],
            "summary": "Synthetic summary",
            "overall_confidence": 0.85,
        }

        def make_resp(status=200):
            r = MagicMock()
            r.status_code = status
            r.json.return_value = {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "stop_reason": "end_turn",
            }
            return r

        with tempfile.TemporaryDirectory() as tmp:
            budget_db = Path(tmp) / "winter_a5.sqlite3"
            with patch("early_winter_news.llm_providers.requests.post", side_effect=[make_resp(429), make_resp(429), make_resp(200)]) as post_mock, \
                 patch("early_winter_news.llm_transport.time.sleep"):
                res = analyze_news(
                    "NVIDIA beats revenue estimate.",
                    provider="anthropic",
                    model="claude-sonnet-5",
                    api_key="sk-ant-test",
                    budget_db=budget_db,
                    job_id="news-job-1",
                )
            self.assertEqual(res.summary, "Synthetic summary")
            self.assertEqual(post_mock.call_count, 3)
            # Single-item news analysis stays at 4096 tokens
            self.assertEqual(post_mock.call_args.kwargs["json"]["max_tokens"], 4096)

            import sqlite3
            with closing(sqlite3.connect(budget_db)) as con:
                con.row_factory = sqlite3.Row
                rows = con.execute(
                    "SELECT attempt, state FROM daily_budget_ledger WHERE job_id='news-job-1' ORDER BY attempt"
                ).fetchall()
            self.assertEqual([(r["attempt"], r["state"]) for r in rows], [
                (1, "released"),
                (2, "released"),
                (3, "settled"),
            ])

            # 401 stops immediately on first attempt
            with patch("early_winter_news.llm_providers.requests.post", return_value=make_resp(401)) as post_401, \
                 patch("early_winter_news.llm_transport.time.sleep"):
                with self.assertRaises(ProviderAPIError) as caught:
                    analyze_news("Test", provider="anthropic", model="claude-sonnet-5", api_key="sk-ant-bad")
            self.assertEqual(caught.exception.status_code, 401)
            self.assertEqual(post_401.call_count, 1)

    def test_step4_rss_pipeline_analyze_pending_writes_claim_token_and_blocks_stale_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "news.sqlite3"
            with NewsStore(db) as store:
                store.ingest([{
                    "source_id": "rthk_finance",
                    "source_name": "RTHK",
                    "source_kind": "media",
                    "region": "hong_kong",
                    "title": "Integration CAS Article",
                    "url": "https://example.invalid/cas-integration-1",
                    "published_at": "2026-12-11T08:00:00+08:00",
                    "summary": "Full body content for CAS integration test.",
                    "content": "Full body content for CAS integration test.",
                    "content_scope": "full_text",
                }], queue_notifications=False)

                observed_midflight = {}

                def slow_stale_analyzer(_text):
                    # Verify claim_token was persisted in SQLite by analyze_pending -> claim_pending
                    row = store.connection.execute(
                        "SELECT analysis_claim_token, analysis_attempts, claimed_config_version FROM articles"
                    ).fetchone()
                    observed_midflight["token"] = row["analysis_claim_token"]
                    observed_midflight["attempts"] = row["analysis_attempts"]
                    observed_midflight["version"] = row["claimed_config_version"]

                    # Simulate worker B reclaiming after lease expiry and finishing first
                    with NewsStore(db) as worker_b:
                        b_out = analyze_pending(
                            worker_b,
                            limit=1,
                            analyzer=lambda _t: {"summary": "fresh-worker-b"},
                            lease_seconds=60,
                        )
                        self.assertEqual(b_out["analyzed"], 1)

                    # Stale worker A now fails late; CAS must reject overwriting worker B's analyzed row
                    raise TimeoutError("late stale worker timeout")

                a_out = analyze_pending(store, limit=1, analyzer=slow_stale_analyzer, lease_seconds=0)
                self.assertIsNotNone(observed_midflight["token"])
                self.assertTrue(observed_midflight["token"].startswith("tok_"))
                self.assertEqual(observed_midflight["attempts"], 1)
                self.assertEqual(observed_midflight["version"], "v1")
                self.assertEqual(a_out["stale_skipped"], 1)
                self.assertEqual(a_out["failed"], 0)

                final_rec = store.export_articles()[0]
                self.assertEqual(final_rec["status"], "analyzed")
                self.assertEqual(final_rec["analysis"]["summary"], "fresh-worker-b")

    def test_step5_telegram_gap_detection_wired_into_service_status_and_sync_once(self):
        now = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
        old_success = (now - timedelta(hours=18)).isoformat()
        tg_cfg = TelegramConfig("654321:" + "b" * 30, -1009876543210)
        notify_cfg = NotificationConfig("123456:" + "a" * 30, -1001234567890)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tg_db = root / "data" / "telegram.sqlite3"
            with patch.dict(os.environ, {"NEWS_DATA_DIR": str(root / "data")}):
                with TelegramStore(tg_db) as store:
                    with store.connection:
                        store.connection.execute(
                            "UPDATE telegram_state SET bot_id=?, chat_id=?, last_success_at=? WHERE id=1",
                            (tg_cfg.bot_id, tg_cfg.chat_id, old_success),
                        )

                # read_status reports telegram_gap when downtime > 12h
                status = read_status(root, now=now)
                self.assertTrue(status["telegram_gap"]["gap_warning"])
                self.assertGreaterEqual(status["telegram_gap"]["gap_hours"], 18.0)

                # telegram_cycle surfaces gap_warning before updating last_success_at
                with patch("early_winter_news.news_service.sync_once", return_value={"status": "ok", "added": 0, "updated": 0}):
                    cycle = telegram_cycle(root, tg_cfg, notify_cfg, now=now)
                self.assertTrue(cycle["gap_warning"])
                self.assertEqual(cycle["gap_start"], old_success)

                # sync_once directly reports gap_warning too
                fake_client = SimpleNamespace(has_webhook=lambda: False, get_updates=lambda _offset: [])
                synced = sync_once(tg_cfg, tg_db, now=now, client=fake_client)
                self.assertTrue(synced["gap_warning"])
                self.assertGreaterEqual(synced["gap_hours"], 18.0)

    def test_step5_claude_long_report_paths_send_16000_max_tokens(self):
        sources = prepare_evidence([], [{
            "source_type": "manual",
            "title": "NVDA Q3 Results",
            "content": "NVIDIA reported Q3 revenue of $35.1B, up 94% YoY, with data center demand remaining strong.",
            "published_at": "2026-11-20T00:00:00+00:00",
            "publisher": "IR",
        }])
        report_payload = {
            "title": "NVIDIA 財報研究",
            "executive_findings": "Q3 營收達 351 億美元，年增 94%，數據中心需求強勁。[S1]",
            "chart_data_interpretation": "來源為財報摘錄，未提供完整圖表數據。[S1]",
            "differences_and_alternatives": "單一來源尚不足以代表市場共識或對立觀點。[S1]",
            "conditional_mechanisms": "若資本開支持續擴張，數據中心需求可維持支撐。[S1]",
            "watchlist": "後續追蹤下季指引與主要雲端客戶資本開支。[S1]",
            "limitations": "僅基於單一來源摘錄，尚未涵蓋完整財報附註。[S1]",
        }

        def make_http_resp(data_dict):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {
                "content": [{"type": "text", "text": json.dumps(data_dict, ensure_ascii=False)}],
                "stop_reason": "end_turn",
            }
            return r

        with patch("early_winter_news.llm_providers.requests.post", return_value=make_http_resp(report_payload)) as post_mock:
            out = generate_research_report(
                "NVIDIA Q3 Earnings",
                sources,
                api_key="sk-ant-long-test",
                provider="anthropic",
                model="claude-sonnet-5",
                as_of="2026-12-11",
            )
        self.assertEqual(out["metadata"]["provider"], "anthropic")
        self.assertEqual(post_mock.call_args.kwargs["json"]["max_tokens"], 16000)

        # Also verify research_workflow sends 16000 for writer and reviewer
        wf_review = {"draft": report_payload, "findings": [], "summary": "已比對來源摘錄。"}
        with patch(
            "early_winter_news.llm_providers.requests.post",
            side_effect=[make_http_resp(report_payload), make_http_resp(wf_review)],
        ) as wf_post:
            wf_out = generate_research_workflow(
                "NVIDIA Q3 Earnings",
                sources,
                api_key="sk-ant-long-test",
                provider="anthropic",
                model="claude-sonnet-5",
                as_of="2026-12-11",
                report_mode="gap",
            )
        self.assertEqual(wf_out["metadata"]["provider"], "anthropic")
        self.assertEqual(wf_post.call_count, 2)
        for c in wf_post.call_args_list:
            self.assertEqual(c.kwargs["json"]["max_tokens"], 16000)

    def test_step7_execution_ms_is_atomic_with_job_completion_no_flaky_race(self):
        def fast_runner(task, progress):
            time.sleep(0.01)
            return {"type": "research", "title": task["question"], "summary": "ok"}

        for _ in range(12):
            with tempfile.TemporaryDirectory() as tmp:
                coord = Coordinator(Path(tmp), a1_runner=fast_runner, start_worker=True, worker_count=3)
                try:
                    c1 = coord.create_conversation("c1")["id"]
                    c2 = coord.create_conversation("c2")["id"]
                    j1 = coord.submit(c1, "q1", route="a1", options={"allow_paid": False, "research_mode": "archive"})
                    j2 = coord.submit(c2, "q2", route="a1", options={"allow_paid": False, "research_mode": "archive"})
                    for j in (j1, j2):
                        done = _wait(coord, j["id"])
                        self.assertEqual(done["status"], "completed")
                        with coord._db() as db:
                            t = coordinator_store.get_timings(db, j["id"])
                        self.assertIsNotNone(t.get("queue_ms"))
                        self.assertIsNotNone(t.get("execution_ms"))
                finally:
                    coord.close()

    def test_gitignore_allows_uv_lock_and_winter_agents_import_has_no_runtime_side_effect(self):
        # ZIP installs and the isolated test runner deliberately omit .git.
        import shutil
        with tempfile.TemporaryDirectory() as repo:
            shutil.copyfile(ROOT / ".gitignore", Path(repo) / ".gitignore")
            subprocess.run(["git", "init", "-q", repo], check=True)
            for filename, code in (("uv.lock", 1), ("news-service.lock", 0)):
                check = subprocess.run(
                    ["git", "-C", repo, "-c", "core.excludesFile=" + os.devnull, "check-ignore", filename],
                    capture_output=True, text=True,
                )
                self.assertEqual(check.returncode, code, filename + ": " + check.stderr)

        # Fresh Python process importing winter_agents must NOT mutate sys.path via runtime.configure()
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; before = list(sys.path); import winter_agents; after = list(sys.path); "
                "assert before == after, f'sys.path mutated: {set(after) - set(before)}'",
            ],
            cwd=str(ROOT),
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)


if __name__ == "__main__":
    unittest.main()
