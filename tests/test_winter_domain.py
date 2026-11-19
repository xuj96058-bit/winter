"""Regression checks for point-in-time selection, report immutability and actual engine fills."""
from copy import deepcopy
from contextlib import closing
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import a1, a3


class DomainIntegration(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        self.state = folder
        dbpath = folder / "weekly.sqlite3"
        report = {"week_end": "2025-11-14", "title": "Energy relative strength",
                  "weekly_editorial": {"sections": [{"heading": "能源與大市", "analysis": "XLE 與 SPY 比較。",
                                                     "evidence_ids": ["W-XLE", "W-SPY"]}]},
                  "evidence": [{"id": "W-" + symbol, "symbol": symbol, "label": symbol,
                                "source_url": "https://example.org/" + symbol} for symbol in ("XLE", "SPY")]}
        with closing(sqlite3.connect(dbpath)) as db, db:
            db.execute("CREATE TABLE weekly_reports (id,week_end,title,created_at,body)")
            for edition, created in (("early", "2025-11-15T03:00:00+00:00"), ("late", "2025-11-18T02:00:00+00:00")):
                db.execute("INSERT INTO weekly_reports VALUES (?,?,?,?,?)",
                           (edition, report["week_end"], report["title"], created, json.dumps(report)))
        patcher = patch.multiple(a1, WEEKLY_DB=dbpath, PRIVATE=folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        cache = folder / "sector_price_cache"
        cache.mkdir()
        days = []
        start = date(2025, 5, 1)
        for i in range(198):
            day = start + timedelta(days=i)
            if day.weekday() < 5:
                days.append(datetime.combine(day, time(9, 30), a3.NY))
        for symbol, slope in (("XLE", 0.6), ("SPY", 0.2)):
            closes = [100 + slope * i + (i % 31) * 0.7 for i in range(len(days))]
            chart = {"meta": {"symbol": symbol, "dataGranularity": "1d"},
                     "timestamp": [int(d.timestamp()) for d in days], "indicators": {"quote": [{
                         "open": [v - 0.1 for v in closes], "close": closes}]}}
            (cache / f"{symbol}.json").write_text(json.dumps({"chart": {"result": [chart]}}))

    def make_report(self):
        return a1.run_report({"question": "XLE 相對 SPY 價格", "as_of": "2025-11-16"}, lambda _: None)

    def test_created_cutoff_and_invalid_pinned_edition(self):
        self.assertEqual([row["id"] for row in a1.list_editions("2025-11-16")], ["early"])
        self.assertEqual(a1.list_editions("2025-11-15T02:59:59Z"), [])
        with self.assertRaises(ValueError):
            a1.run_report({"question": "週報", "as_of": "2025-11-16", "options": {"report_id": "late"}}, print)

    def test_linked_engine_receipts_and_disjoint_windows(self):
        report = self.make_report()
        result = a3.run_backtest({"question": "回測剛才的規則", "as_of": "2025-11-16", "report": report}, lambda _: None)
        self.assertEqual(result["report_revision_id"], report["revision_id"])
        self.assertEqual(result["source_report_id"], "early")
        self.assertLess(result["train"]["end"], result["holdout"]["start"])
        self.assertLessEqual(result["full"]["end"], report["as_of"])
        self.assertGreater(result["full"]["metrics"]["commission"], 0)
        self.assertTrue(all(f["decision_at"] < f["executed_at"] for f in result["full"]["fills"]))
        switched = a3.run_backtest({"question": "把剛才的假設改用回測驗證", "report": report}, lambda _: None)
        self.assertEqual(switched["report_revision_id"], report["revision_id"])

    def test_tampered_and_unsupported_rules(self):
        report = deepcopy(self.make_report())
        report["hypothesis"]["lookback_sessions"] = 100
        with self.assertRaisesRegex(ValueError, "雜湊"):
            a3.run_backtest({"report": report}, print)
        with self.assertRaises(ValueError):
            a3.run_backtest({"question": "回測 XLE RSI"}, print)

    def test_direct_rule_is_attributed_to_user(self):
        result = a3.run_backtest({"question": "回測 XLE 相對 SPY 的十日動能", "as_of": "2025-11-16"}, lambda _: None)
        self.assertEqual(result["rule_source"], "user_request")
        self.assertIsNone(result["report_id"])

    def test_a3_rejects_incompatible_requests_even_when_a_version_is_pinned(self):
        report = self.make_report()
        cases = [
            ("改用每月定投 QQQ 回測一下", {}),
            ("每月存一千再買入同一隻 ETF 呢", {}),
            ("套用剛才的假設回測QQQ", {}),
            ("把剛才的規則套在 NVDA", {}),
            ("假設換成每月調整一次", {}),
            ("回測剛才的規則", {"ticker": "QQQ"}),
            ("回測剛才的規則", {"symbol": "SPY"}),
            ("回測剛才的規則", {"benchmark": "QQQ"}),
            ("回測剛才的規則", {"strategy": "monthly_dca"}),
        ]
        with patch.object(a3, "_history", side_effect=AssertionError("Unrelated rule executed")):
            for question, options in cases:
                with self.subTest(question=question, options=options), self.assertRaises(ValueError):
                    a3.run_backtest({"report": report, "question": question, "options": options}, print)
            with self.assertRaisesRegex(ValueError, "定期投入"):
                a3.run_backtest({"question": "回測定期定額"}, print)

    def paid_task(self, **overrides):
        return {"question": "XLE 相對 SPY 價格分析", "job_id": "job-unit", "conversation_id": "chat-unit",
                "as_of": "2025-11-16", "data_root": self.state, "options": {
                    "report_id": "early", "research_mode": "weekly_research",
                    "allow_paid": True, "max_usd": 0.60, **overrides}}

    def test_opt_in_writer_uses_exact_input_and_caches_new_study(self):
        sys.path.insert(0, str(a1.ENGINE / "src"))
        self.addCleanup(sys.path.remove, str(a1.ENGINE / "src"))
        from early_winter import weekly_workflow
        task = self.paid_task()
        def writer(report, *, focus, max_usd, db_path, api_key):
            self.assertEqual(report["id"], "early")
            self.assertEqual(max_usd, 0.60)
            self.assertEqual(focus, task["question"])
            study = {"title": "本次新寫的能源研報", "question": focus, "sections": [
                {"heading": "本次專題", "analysis": "新研究內容", "alternative": "替代解釋",
                 "evidence_ids": ["W-XLE", "W-SPY"]}]}
            edition = dict(report, id="new", studies=[study], created_at="2025-11-20T02:00:00+00:00")
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("INSERT INTO weekly_reports VALUES (?,?,?,?,?)",
                           (edition["id"], edition["week_end"], edition["title"], edition["created_at"], json.dumps(edition)))
            return edition, {"estimated_upper_usd": 0.03, "requests": 1}
        with patch("early_winter.workbench.providers.provider_environment_key", return_value="test-only"), \
                patch.object(weekly_workflow, "generate_researched_week", wraps=weekly_workflow.generate_researched_week) as generate, \
                patch("early_winter.weekly_editor.run_analyst", side_effect=writer) as wrapped_writer:
            first = a1.run_report(task, lambda _: None)
            second = a1.run_report(task, lambda _: None)
        self.assertEqual(first, second)
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(wrapped_writer.call_count, 1)
        self.assertTrue(generate.call_args.kwargs["archived_only"])
        self.assertFalse(generate.call_args.kwargs["allow_network"])
        self.assertEqual(first["input_report_id"], "early")
        self.assertEqual(first["source_report_id"], "new")
        self.assertEqual(first["title"], "本次新寫的能源研報")
        self.assertIn("新研究內容", first["markdown"])
        self.assertEqual(first["costs"]["requests"], 1)
        result = a3.run_backtest({"report": first, "as_of": "2025-11-16"}, lambda _: None)
        self.assertEqual(result["report_revision_id"], first["revision_id"])

    def test_ambiguous_model_outcome_is_never_automatically_retried(self):
        sys.path.insert(0, str(a1.ENGINE / "src"))
        self.addCleanup(sys.path.remove, str(a1.ENGINE / "src"))
        with patch("early_winter.workbench.providers.provider_environment_key", return_value="test-only"), \
                patch("early_winter.weekly_editor.run_analyst", side_effect=TimeoutError("unknown")) as writer:
            for options in ({"allow_paid": False}, {"max_usd": 4.0}):
                with self.assertRaises(ValueError):
                    a1.run_report(self.paid_task(**options), lambda _: None)
            self.assertEqual(writer.call_count, 0)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    a1.run_report(self.paid_task(), lambda _: None)
            self.assertEqual(writer.call_count, 1)

    def test_new_strategy_never_inherits_unrelated_rule(self):
        report = a1.run_report({"question": "研究 XLE 價格 20 日均線與 RSI 交叉", "as_of": "2025-11-16"}, lambda _: None)
        self.assertIsNone(report["hypothesis"])
        with self.assertRaises(ValueError):
            a3.run_backtest({"report": self.make_report(), "question": "改成 20 日均線交叉"}, lambda _: None)


if __name__ == "__main__":
    unittest.main()
