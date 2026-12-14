"""Offline archive tests. Only temporary price files / ledgers are used."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

from winter_agents import a1, department_backtest_runner as runner, research_archives as archives
from winter_agents import quant_configured as audit

try:
    import test_configured_strategy_backtest as samples
except ModuleNotFoundError:
    from tests import test_configured_strategy_backtest as samples


class ConfiguredAudit(unittest.TestCase):
    def setUp(self):
        case = samples.ConfiguredStrategyBacktests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.cache = a1.PRIVATE / "sector_price_cache"
        self.settings = dict(commission_bps=3, slippage_bps=5)
        self.key = case.save(**self.settings)

    def review(self, key, status):
        result = audit.review(key)
        self.assertTrue(result["research_only"])
        self.assertIs(result["execution_authorized"], False)
        self.assertEqual(result["status"], status, result)
        json.dumps(result, allow_nan=False)
        return result

    def test_original_and_stress_match_two_real_books_without_saving(self):
        base = self.case.detail(self.key)
        stressed = self.case.detail(self.case.save(commission_bps=6, slippage_bps=10))
        before = runner._db().read_bytes()
        with patch.object(runner, "run", side_effect=AssertionError("Unexpected write")) as save:
            result = self.review(self.key, "matched")
            save.assert_not_called()
        self.assertEqual(before, runner._db().read_bytes())
        self.assertTrue(all(result["checks"].values()))
        self.assertEqual(result["reason_codes"], [])
        for name, ledger in (("base", base), ("double", stressed)):
            for key in ("return_pct", "max_drawdown_pct", "trade_count"):
                self.assertAlmostEqual(result[name][key], ledger["metrics"][key])
        self.assertLess(result["double"]["return_pct"], result["base"]["return_pct"])

    def test_locator_is_pinned_and_restricted_to_configured_archives(self):
        for bad in (None, [], self.key[11:], "factor-" + self.key[11:], self.key + "00"):
            self.assertIsNone(self.review(bad, "rejected")["base"]["return_pct"])
        with patch.object(archives, "read_archive", return_value=archives.read_archive(
                self.case.root, self.case.save(commission_bps=4))):
            self.assertIn("archive_identity_mismatch", self.review(self.key, "rejected")["reason_codes"])

    def test_payload_corruption_rejected(self):
        with closing(sqlite3.connect(runner._db())) as db, db:
            db.execute("UPDATE backtests SET evidence=?", (b"bad",))
        self.assertIsNone(self.review(self.key, "rejected")["base"]["return_pct"])

    def test_dependency_revoked_before_replay_denies_access(self):
        path = self.case.root / "data/commander/winter_a5.sqlite3"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, result TEXT, report_job_id TEXT)")
            db.execute("INSERT INTO jobs VALUES('draft','{}',NULL)")
        self.case.record["job_id"] = "draft"
        key = self.case.save(**self.settings)
        self.review(key, "matched")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM jobs")
        with patch.object(runner, "_single") as replay:
            result = self.review(key, "rejected")
            replay.assert_not_called()
        self.assertIsNone(result["double"]["return_pct"])

    def test_access_lost_during_replay_drops_both_scenarios(self):
        initial = archives.read_archive(self.case.root, self.key)
        with patch.object(archives, "read_archive", side_effect=[initial, None]) as reread:
            out = self.review(self.key, "rejected")
        self.assertEqual(reread.call_count, 2)
        self.assertIsNone(out["base"]["return_pct"])
        self.assertIsNone(out["double"]["return_pct"])
        self.assertFalse(any(out["checks"].values()))

    def test_removed_strategy_cannot_be_replayed(self):
        runner.strategy_library.set_available("strategy", self.case.record["id"], False)
        self.assertIn("strategy_unavailable", self.review(self.key, "rejected")["reason_codes"])

    def test_changed_bytes_fail_even_when_values_identical(self):
        path = self.cache / "NVDA.json"
        path.write_bytes(path.read_bytes() + b" ")
        out = self.review(self.key, "limited")
        self.assertFalse(out["checks"]["source"])
        self.assertIsNone(out["base"]["return_pct"])
        self.assertIn("source_identity_mismatch", out["reason_codes"])
        path.unlink()
        self.assertIn("replay_failed", self.review(self.key, "limited")["reason_codes"])

    def test_changed_input_between_replays_never_used_for_stress(self):
        original = runner._single
        def switched(method, spec, strategy_id, settings):
            book, source = original(method, spec, strategy_id, settings)
            if settings["commission_bps"] == 6:
                source[0]["sha256"] = "0" * 64
            return book, source
        with patch.object(runner, "_single", side_effect=switched):
            out = self.review(self.key, "limited")
        self.assertIsNotNone(out["base"]["return_pct"])
        self.assertIsNone(out["double"]["return_pct"])
        self.assertIn("double_source_mismatch", out["reason_codes"])

    def test_no_partial_matches_on_ledger_drift(self):
        original = runner._single
        for key in ("nav", "fills", "signals", "orders"):
            def drift(*args):
                book, source = original(*args)
                book[key][0]["unstable"] = True
                return book, source
            with self.subTest(key=key), patch.object(runner, "_single", side_effect=drift):
                result = self.review(self.key, "limited")
                self.assertIsNone(result["base"]["return_pct"])
                self.assertFalse(result["checks"]["ledger" if key == "orders" else key])

    def test_identical_replays_with_invalid_timing_or_math_do_not_match(self):
        original = runner._single
        for check in ("execution_time_violation", "metric_mismatch"):
            def invalid(*args):
                book, source = original(*args)
                if check == "execution_time_violation":
                    book["fills"][0]["executed_at"] = book["fills"][0]["decision_at"]
                else:
                    book["metrics"]["max_drawdown_pct"] += 2
                return book, source
            with self.subTest(check=check), patch.object(runner, "_single", side_effect=invalid):
                key = self.case.save(**self.settings)
                result = self.review(key, "limited")
                self.assertIn(check, result["reason_codes"])
                self.assertIsNone(result["base"]["return_pct"])

    def test_multi_requires_prior_close_and_identical_selection_evidence(self):
        days = ["2025-03-03", "2025-03-04", "2025-03-05"]
        schedule = dict(signal_date=days[1], trade_date=days[2], selected=["XLF"])
        fill = dict(signal_date=days[1], date=days[2])
        book = dict(selections=[schedule], fills=[fill])
        method = runner.portfolio_draft.METHOD
        audit._chronology(book, method, days)
        for wrong in (days[0], days[2]):
            with self.assertRaisesRegex(audit._Problem, "signal_time_violation"):
                audit._chronology(dict(book, selections=[dict(schedule, signal_date=wrong)]), method, days)
        with self.assertRaisesRegex(audit._Problem, "fill_without_prior_signal"):
            audit._chronology(dict(book, fills=[dict(fill, signal_date=days[0])]), method, days)

    def test_no_fake_cost_stress_if_zero_or_over_limit(self):
        out = self.review(self.case.save(), "limited")
        self.assertIn("zero_cost_baseline", out["reason_codes"])
        over = self.review(self.case.save(slippage_bps=51), "limited")
        self.assertIn("double_cost_out_of_range", over["reason_codes"])
        self.assertIsNotNone(over["base"]["return_pct"])
        self.assertIsNone(over["double"]["return_pct"])

    def test_ignoring_double_costs_does_not_pass_even_with_matching_prices_and_signals(self):
        original = runner._single
        def ignored(method, spec, strategy_id, settings):
            return original(method, spec, strategy_id, dict(settings, **self.settings))
        with patch.object(runner, "_single", side_effect=ignored):
            result = self.review(self.key, "limited")
        self.assertIn("fill_cost_mismatch", result["reason_codes"])
        self.assertIsNotNone(result["base"]["return_pct"])
        self.assertIsNone(result["double"]["return_pct"])

    def test_missing_signals_or_no_fills_disclosed(self):
        start = self.case.days[7].isoformat()
        short = self.case.save(start=start, end=start, **self.settings)
        self.assertIn("no_fills", self.review(short, "limited")["reason_codes"])
        (self.cache / "XLF.json").write_text((self.cache / "NVDA.json").read_text().replace("NVDA", "XLF"))
        self.case.record = dict(id="XLF-rule", method="sector_relative_strength_v1",
                                symbol="XLF", target_pct=80)
        legacy = self.case.save(start=self.case.days[10].isoformat(), **self.settings)
        out = self.review(legacy, "limited")
        self.assertIn("signals_not_archived", out["reason_codes"])
        self.assertIsNone(out["checks"]["signals"])
        self.assertTrue(out["checks"]["ledger"])
