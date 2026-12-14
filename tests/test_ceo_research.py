"""CEO activity uses only disposable stores with production column types."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import zlib

from winter_agents import ceo_research as ceo


NOW = datetime.fromisoformat("2026-12-14T04:30:05.700000+00:00")
TODAY = "2026-12-13T16:00:00+00:00"
OLD = "2026-12-13T23:59:59.999999+08:00"
FUTURE = "2026-12-14T12:30:05.700001+08:00"


class ResearchDashboard(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.commander = self.root / "data/commander"
        self.private = self.root / "engine/memory_training/private"
        self.news = self.root / "engine/modules/news/data/news.sqlite3"
        self.jobs = self.commander / "winter_a5.sqlite3"
        self.desks = self.private / "vibe_paper_desk.sqlite3"
        self.enterContext(patch.object(ceo, "storage_root", return_value=self.root))

    def write(self, file, ddl, rows=()):
        file.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(file)) as db, db:
            db.execute(ddl)
            for table, values in rows:
                db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", values)

    def make_jobs(self, *jobs):
        self.write(self.jobs, """CREATE TABLE jobs(id TEXT PRIMARY KEY,conversation_id TEXT,route TEXT,
                   status TEXT,created_at TEXT,started_at TEXT,finished_at TEXT,lease_until REAL,
                   result TEXT,question TEXT,error TEXT)""", [("jobs", row) for row in jobs])

    def job(self, key, route="a1", status="completed", at=TODAY, result=None, lease=None):
        artifact = {"a1": {"type": "report", "title": "Research title"}} if result is None else result
        finished = at if status in ("failed", "completed") else None
        return (key, "chat-" + key, route, status, at, at, finished, lease, json.dumps(artifact),
                "do not project prompt", "private failure details")

    def desk(self, key, **fields):
        raw = json.dumps({"id": key, "state": "proposed", **fields}).encode()
        return "desks", (key, zlib.compress(raw), sha256(raw).hexdigest())

    def test_missing_sources_are_unknown_and_never_created(self):
        result = ceo.snapshot(NOW)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIsNone(result["today_count"])
        self.assertIsNone(result["task_count"])
        self.assertIsNone(result["pending_reviews"])
        self.assertIsNone(result["news_processed"])
        self.assertIn("jobs_missing", result["issues"])
        self.assertEqual(set(result["departments"]), {"news", "research", "strategy", "risk", "execution"})
        self.assertTrue(all(d["queued"] is None for d in result["departments"].values()))
        with self.assertRaisesRegex(ValueError, "timezone"):
            ceo.snapshot(NOW.replace(tzinfo=None))

    def test_hk_day_boundaries_multi_stage_job_and_distinct_open_work(self):
        self.make_jobs(
            self.job("yesterday", at=OLD), self.job("tomorrow", at=FUTURE), self.job("first"),
            self.job("now", at=NOW.isoformat()), self.job("error", status="failed"),
            self.job("carry", status="running", at=OLD, lease=NOW.timestamp() + 20),
            self.job("abandoned", "execution", "running", lease=NOW.timestamp() - 1),
            self.job("draft", "strategy_draft", result={"strategy_draft": {"type":"strategy_draft", "status":"clarify"}}),
            self.job("queued", "risk", "queued", at=OLD),
            self.job("compound", "a1_a3", result={"a1":{"type":"report"}, "a3":{"type":"backtest"}}),
            self.job("chatter", "chat"), self.job("partial", result={"a1":{"type":"report", "status":"incomplete"}}))
        result = ceo.snapshot(NOW)
        research = result["departments"]["research"]
        self.assertEqual((research["active"], research["failed"], research["done"]), (1, 1, 3))
        self.assertEqual(research["latest_at"], NOW.isoformat())
        self.assertEqual(result["departments"]["risk"]["queued"], 1)
        self.assertEqual(result["departments"]["execution"]["stalled"], 1)
        self.assertEqual(result["departments"]["strategy"]["done"], 2)
        self.assertEqual(result["today_count"], 3)
        self.assertEqual({r["id"] for r in result["results"]}, {"first", "compound", "now"})
        self.assertEqual(result["results"][0]["conversation_id"], "chat-now")
        self.assertEqual({t["status"] for t in result["tasks"]},
                         {"queued", "running", "failed", "stalled", "incomplete", "clarify"})
        self.assertNotIn("private failure", json.dumps(result))
        self.assertNotIn("do not project", json.dumps(result))

    def test_empty_and_limited_results_and_read_only_open(self):
        self.make_jobs()
        real_connect = sqlite3.connect

        def checked(source, **options):
            self.assertTrue(source.endswith("?mode=ro") and options["uri"])
            return real_connect(source, **options)

        with patch.object(ceo.sqlite3, "connect", side_effect=checked):
            result = ceo.snapshot(NOW)
        self.assertEqual(result["today_count"], 0)
        self.assertEqual(result["departments"]["execution"]["active"], 0)
        self.write(self.jobs, "CREATE TABLE marker(x)", [("jobs", self.job(str(i))) for i in range(20)])
        result = ceo.snapshot(NOW)
        self.assertEqual((result["today_count"], len(result["results"])), (20, 12))

    def test_saved_briefs_and_successful_macro_decisions(self):
        self.write(self.private / "vibe_daily.sqlite3", "CREATE TABLE briefs(id,created,day,summary)",
                   [("briefs", (str(i), TODAY, "2026-12-14", json.dumps({"model_status": mode, "evidence_count": count})))
                    for i, (mode, count) in enumerate([("failed", 2), ("completed", 0), ("not_requested", 2)])])
        self.write(self.private / "weekly_market.sqlite3", "CREATE TABLE weekly_reports(id,created_at,title)",
                   [("weekly_reports", ("W", NOW.isoformat(), "Weekly"))])
        self.write(self.private / "macro_research.sqlite3",
                   "CREATE TABLE macro_runs(id,account_id,done,created_at,report)",
                   [("macro_runs", (str(i), "acct", done, TODAY, json.dumps({"reason":reason})))
                    for i, (done, reason) in enumerate([(1,"research_hold"), (1,"previous_activation_or_stale"),
                                                        (0,"paper_plan_registered")])])
        result = ceo.snapshot(NOW)
        self.assertEqual(result["today_count"], 3)
        self.assertEqual(result["results"][0]["kind"], "weekly")
        by_kind = {item["kind"]: item for item in result["results"]}
        self.assertEqual(by_kind["daily"]["model_status"], "not_requested")
        self.assertEqual(by_kind["macro"]["account_id"], "acct")
        self.assertIsNone(result["departments"]["risk"]["active"])

    def test_risk_queue_matches_supervised_proposals_and_unreviewed_active_versions(self):
        self.write(self.desks, "CREATE TABLE desks(id,body,digest)",
                   [self.desk("valid"), self.desk("independent", risk_supervision=False),
                    self.desk("deleted", deleted_at=TODAY), self.desk("native", strategy_kind="ndxbots"),
                    self.desk("old", state="blocked")])
        file = self.commander / "departments.sqlite3"
        self.write(file, "CREATE TABLE versions(id,state,created_at)",
                   [("versions", (key, "selected" if key != "tested" else "tested", TODAY))
                    for key in ("tested", "waiting", "removed", "denied")])
        self.write(file, "CREATE TABLE strategy_paper_reviews(version_id)", [("strategy_paper_reviews", ("denied",))])
        self.write(self.private / "department_strategy_library.sqlite3", "CREATE TABLE removed(kind,id)",
                   [("removed", ("strategy", "removed"))])
        result = ceo.snapshot(NOW)
        self.assertEqual((result["strategy_versions"], result["strategy_available"]), (4,3))
        self.assertEqual((result["pending_vibe"], result["pending_strategy"], result["pending_reviews"]), (1,1,2))
        self.write(self.desks, "UPDATE desks SET digest='corrupt'")
        result = ceo.snapshot(NOW)
        self.assertIsNone(result["pending_reviews"])
        self.assertEqual(result["pending_strategy"], 1)
        self.assertIn("vibe_reviews_unavailable", result["issues"])

    def test_news_pending_and_processed_and_independent_database_failure(self):
        self.write(self.news, "CREATE TABLE daily_news_versions(available_at,processed_at)",
                   [("daily_news_versions", (OLD, OLD)), ("daily_news_versions", (OLD, TODAY)),
                    ("daily_news_versions", (TODAY, None)), ("daily_news_versions", (FUTURE, None))])
        self.write(self.jobs, "CREATE TABLE incompatible(x)")
        result = ceo.snapshot(NOW)
        self.assertIn("jobs_unavailable", result["issues"])
        self.assertEqual((result["news_processed"], result["news_pending"]), (1, 1))
        self.assertEqual(datetime.fromisoformat(result["news_latest_at"]), datetime.fromisoformat(TODAY))
