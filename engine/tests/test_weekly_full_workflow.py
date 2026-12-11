"""Offline coverage of the week → research → article entry points and scheduling boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from early_winter.weekly_archive import list_reports, load_report, save_report
from early_winter.weekly_workflow import (WeeklyResearchError, current_editorial_job, generate_researched_week,
                                         scheduled_editorial, set_ai_schedule, set_schedule)


class WeeklyFullWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "weekly.db"
        self.week = "2025-04-04"
        self.now = datetime(2025, 4, 5, 0, 2, tzinfo=timezone.utc)
        self.base = self.save({"week_end": self.week, "title": "本週行情", "markdown": "# 本週行情",
                               "evidence": [{"id": "N-local", "title": "本機歸檔"}], "coverage": {},
                               "packet": {"observations": []}, "themes": [], "opportunities": []})
        source = {"id": "N-original", "title": "當週披露", "summary": "原始文件摘要", "publisher": "測試機構",
                  "published_at": self.week, "url": "https://example.org/release"}
        self.sources = self.enterContext(patch("early_winter.weekly_investigation._collect", return_value=([source], [])))

    def save(self, report):
        return load_report(save_report(report, db_path=self.db), db_path=self.db)

    def write(self, report, **kwargs):
        final = self.save({**report, "edition_type": "analyst", "parent_report_id": report["id"],
                           "weekly_editorial": {"title": "研究主文"}, "title": "研究主文"})
        return final, {"estimated_upper_usd": 0.001}

    def test_cli_week_investigates_and_archived_followup_reuses_exact_evidence(self):
        from scripts.run_weekly_research import main
        with patch("early_winter.weekly_workflow.generate_week", return_value=self.base) as collect, \
                patch("early_winter.weekly_editor.run_analyst", side_effect=self.write) as write, \
                patch("dotenv.load_dotenv"), patch.dict(os.environ, {"LLM_PROVIDER": "openai", "OPENAI_BASE_URL": "",
                                                                       "OPENAI_API_KEY": "fixture-server-key"}):
            args = ["weekly", "--week", self.week, "--offline", "--analyst", "--db", str(self.db), "--max-usd", "0.4"]
            output = StringIO()
            with patch.object(sys, "argv", args), redirect_stdout(output):
                self.assertEqual(main(), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "completed")
            collect.assert_called_once_with(self.week, db_path=self.db, allow_network=False)
            self.assertFalse(self.sources.call_args.kwargs["allow_network"])
            researched = write.call_args.args[0]
            self.assertEqual(researched["investigation"]["new_source_ids"], ["N-original"])
            self.assertEqual(write.call_args.kwargs["max_usd"], 0.4)
            self.assertEqual(load_report(result["id"], db_path=self.db)["parent_report_id"], researched["id"])
            with patch.object(sys, "argv", ["weekly", "--edition", researched["id"], "--focus", "追查",
                                            "--analyst", "--db", str(self.db)]), redirect_stdout(StringIO()):
                self.assertEqual(main(), 0)
            self.assertEqual(write.call_args.args[0]["id"], researched["id"])
            self.assertEqual(write.call_args.kwargs["focus"], "追查")
            self.assertEqual(self.sources.call_count, 1)
            self.assertEqual(collect.call_count, 1)

    def test_failure_returns_last_saved_snapshot(self):
        with self.assertRaises(WeeklyResearchError) as missing:
            generate_researched_week(self.week, report=self.base, api_key="", allow_network=False, db_path=self.db)
        self.assertEqual(missing.exception.stage, "credentials")
        self.assertEqual(missing.exception.report["edition_type"], "research")
        self.assertEqual(load_report(self.base["id"], db_path=self.db), self.base)
        self.sources.side_effect = OSError("fixture source unavailable")
        with self.assertRaises(WeeklyResearchError) as failed:
            generate_researched_week(self.week, report=self.base, api_key="fixture", db_path=self.db)
        self.assertEqual(failed.exception.stage, "research")
        self.assertEqual(failed.exception.report["id"], self.base["id"])

    def test_archived_data_exports_without_a_key_or_javascript(self):
        from scripts.run_weekly_research import main
        observation = {"id": "M-rate", "label": "Rate <A>", "change_unit": "bp", "change": -2.5}
        export = self.save({**self.base, "evidence": [observation], "packet": {"observations": [observation]}})
        pdf, html = self.db.parent / "saved.pdf", self.db.parent / "saved.html"
        with patch.object(sys, "argv", ["weekly", "--edition", export["id"], "--db", str(self.db),
                                        "--pdf", str(pdf), "--html", str(html)]), redirect_stdout(StringIO()):
            self.assertEqual(main(), 0)
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        portable = html.read_text(encoding="utf-8")
        self.assertIn('<figure class="desk-chart">', portable)
        self.assertIn("Rate &lt;A&gt;", portable)
        self.assertIn("-2.5", portable)
        self.assertNotIn("<script", portable)
        self.sources.assert_not_called()

    def test_scheduled_lookup_retries_and_only_one_worker_submits(self):
        set_schedule(True, db_path=self.db)
        self.assertEqual(scheduled_editorial(db_path=self.db, now=self.now, key="fixture"), "disabled")
        set_ai_schedule(True, 0.4, db_path=self.db)
        self.sources.side_effect = OSError("interrupted free lookup")
        settings = {"db_path": self.db, "key": "fixture", "allow_network": False}
        self.assertEqual(scheduled_editorial(**settings, now=self.now), "research_retry")
        status = current_editorial_job(db_path=self.db, now=self.now)
        self.assertEqual(status["state"], "research_retry")
        self.assertIsNone(status["report_id"])
        self.assertEqual(scheduled_editorial(**settings, now=self.now + timedelta(minutes=5)), "waiting")
        self.sources.side_effect = None
        entered, finish = Event(), Event()
        later = self.now + timedelta(minutes=31)

        def hold(report, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(8))
            return self.write(report, **kwargs)

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(scheduled_editorial, **settings, now=later, writer=hold)
            try:
                self.assertTrue(entered.wait(8))
                self.assertEqual(scheduled_editorial(**settings, now=later, writer=self.write), "reserved")
                attempt = current_editorial_job(db_path=self.db, now=later)
                self.assertEqual(load_report(attempt["report_id"], db_path=self.db)["edition_type"], "research")
            finally:
                finish.set()
            self.assertEqual(first.result(timeout=8), "published")
        job = current_editorial_job(db_path=self.db, now=later)
        self.assertEqual(job["state"], "published")
        self.assertEqual(job["cost_estimate"], 0.001)
        self.assertEqual(len(list_reports(db_path=self.db)), 3)
