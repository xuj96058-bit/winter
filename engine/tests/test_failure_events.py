"""Independent numerical and integration checks for extracted observations."""
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
import csv
from datetime import date, datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memory_training import failure_events, memory_agent

CLI_SPEC = importlib.util.spec_from_file_location("extract_failures_cli", ROOT / "scripts/extract_failures_to_memory.py")
cli = importlib.util.module_from_spec(CLI_SPEC)
CLI_SPEC.loader.exec_module(cli)


class FailureEventTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.folder = Path(self.temp.name)
        self.run = self.folder / "run"
        self.guards = ExitStack()
        self.addCleanup(self.guards.close)
        self.addCleanup(self.temp.cleanup)
        for target in ("socket.create_connection", "socket.socket.connect", "urllib.request.urlopen"):
            self.guards.enter_context(patch(target, side_effect=AssertionError("Network use is forbidden")))
        self.guards.enter_context(patch.object(memory_agent, "ask_json", side_effect=AssertionError("API call is forbidden")))

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def write_csv(self, path, rows, fields=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields or list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def read_rows(self, case="primary", name="curve.csv"):
        with (self.run / case / name).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def fixture(self, values=(100, 80, 110), *, start=1, initial=100,
                fixed_half=None, baseline=None, multipliers=None):
        days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(len(values))]
        self.write_json(self.run / "summary.json", {"validation_start": days[start], "validation_end": days[-1]})
        self.write_json(self.run / "protocol.json", {"version": "0.4", "settings": {"initial_cash": initial}})
        curves = {"primary": values, "fixed_half": fixed_half or [initial] * len(values),
                  "baseline": baseline or [initial] * len(values)}
        for name, navs in curves.items():
            previous = initial
            rows = []
            for i, (day, nav) in enumerate(zip(days, navs)):
                rows.append({"date": day, "equity": nav, "port_ret": nav / previous - 1,
                             "cost": i, "gross_exp": .5,
                             "agent_multiplier": multipliers[i] if multipliers is not None else .5,
                             "phase": "bootstrap" if i < start else "validation"})
                previous = nav
            self.write_csv(self.run / name / "curve.csv", rows)
        return days

    def events(self, **kwargs):
        return failure_events.build_events(self.run, **kwargs)

    def max_event(self, events):
        return next(event for event in events if event["identity"]["event_type"] == "max_drawdown")

    def test_drawdown_keeps_historical_peak_after_later_new_high(self):
        days = self.fixture(fixed_half=[100, 90, 110], baseline=[100, 70, 120])
        events = self.events()
        result = self.max_event(events)["identity"]
        metrics = result["metrics"]
        self.assertEqual(metrics["peak_date"], days[0])
        self.assertEqual(metrics["trough_date"], days[1])
        self.assertEqual(metrics["recovery_date"], days[2])
        self.assertTrue(metrics["recovered"])
        self.assertAlmostEqual(metrics["max_drawdown"], -.2)
        self.assertEqual((metrics["start_equity"], metrics["end_equity"], metrics["net_pnl"]), (100, 80, -20))
        self.assertEqual(metrics["sessions"], 1)
        self.assertEqual(metrics["recorded_cost"], 1)
        self.assertEqual(result["interval"]["loss_start"], days[1])
        self.assertAlmostEqual(result["comparisons"]["fixed_half"]["net_return"], -.1)
        self.assertAlmostEqual(result["comparisons"]["fixed_half"]["strategy_minus_comparator_return"], -.1)
        self.assertAlmostEqual(result["comparisons"]["baseline"]["strategy_minus_comparator_return"], .1)
        self.assertEqual(result["hypotheses"], [])
        self.assertEqual(result["status"], "observation")
        self.assertNotIn("降倉太晚", self.max_event(events)["note"])

    def test_all_rising_has_no_drawdown_or_loss_event(self):
        self.fixture([100, 101, 102, 103])
        self.assertEqual(self.events(), [])

    def test_unrecovered_drawdown_retains_open_status(self):
        days = self.fixture([100, 80, 90, 85])
        metrics = self.max_event(self.events())["identity"]["metrics"]
        self.assertEqual(metrics["trough_date"], days[1])
        self.assertFalse(metrics["recovered"])
        self.assertIsNone(metrics["recovery_date"])
        self.assertAlmostEqual(metrics["max_drawdown"], -.2)

    def test_equal_peaks_use_last_peak_and_equal_troughs_first(self):
        days = self.fixture([100, 100, 80, 80, 110])
        metrics = self.max_event(self.events())["identity"]["metrics"]
        self.assertEqual(metrics["peak_date"], days[1])
        self.assertEqual(metrics["trough_date"], days[2])
        self.assertEqual(metrics["sessions"], 1)
        self.assertEqual(metrics["recovery_date"], days[4])

    def test_first_session_loss_uses_initial_capital_anchor(self):
        days = self.fixture([80, 90], start=0)
        result = self.max_event(self.events())["identity"]
        self.assertIsNone(result["metrics"]["peak_date"])
        self.assertIsNone(result["interval"]["anchor_date"])
        self.assertEqual(result["interval"]["loss_start"], days[0])
        self.assertEqual(result["metrics"]["start_equity"], 100)
        self.assertAlmostEqual(result["metrics"]["net_return"], -.2)

    def test_first_session_requires_initial_capital(self):
        self.fixture([80, 90], start=0)
        self.write_json(self.run / "protocol.json", {"version": "0.4", "settings": {}})
        with self.assertRaisesRegex(ValueError, "initial_cash"):
            self.events()

    def test_bootstrap_loss_is_excluded_and_previous_close_is_anchor(self):
        days = self.fixture([100, 40, 100, 95, 97], start=3)
        events = self.events()
        result = self.max_event(events)["identity"]
        self.assertEqual(result["evaluation"]["sessions"], 2)
        self.assertEqual(result["metrics"]["peak_date"], days[2])
        self.assertAlmostEqual(result["metrics"]["max_drawdown"], -.05)
        self.assertEqual([e["identity"]["interval"]["end"] for e in events], [days[3], days[3]])

    def test_close_multiplier_zero_does_not_discard_real_loss(self):
        self.fixture(multipliers=[.5, 0, .5])
        losses = [e for e in self.events() if e["identity"]["event_type"] == "worst_day"]
        self.assertEqual(len(losses), 1)
        self.assertAlmostEqual(losses[0]["identity"]["metrics"]["net_return"], -.2)

    def test_optional_execution_context_preserves_signal_timing(self):
        days = self.fixture()
        self.write_csv(self.run / "primary" / "decisions.csv", [
            {"date": days[1], "multiplier": 0, "previous_multiplier": .5, "reason": "risk_exit"}])
        self.write_csv(self.run / "primary" / "fills.csv", [
            {"date": days[1], "signal_date": days[0], "cost": .1, "quantity": -1, "price": 80}])
        self.write_csv(self.run / "primary" / "completion.csv", [
            {"date": days[1], "signal_date": days[0], "execution_status": "capped"}])
        item = self.max_event(self.events())
        context = item["identity"]["context"]
        self.assertEqual(context["causal_attribution"], "not_established")
        self.assertIn("later session", context["decision_timing"])
        self.assertEqual(context["fill_signal_dates"], [days[0]])
        self.assertEqual(context["last_close_decision"]["multiplier"], 0)
        self.assertEqual(context["fill_count"], 1)
        self.assertEqual(context["completion_status_counts"], {"capped": 1})
        self.assertIn("不能直接用來解釋當日損益", item["note"])
        self.assertTrue({"primary/decisions.csv", "primary/fills.csv", "primary/completion.csv"}
                        <= {s["role"] for s in item["identity"]["sources"]})

    def test_missing_optional_context_is_explicit(self):
        self.fixture()
        context = self.max_event(self.events())["identity"]["context"]
        self.assertEqual(context["available_context_tables"], [])
        self.assertIsNone(context["fill_count"])
        self.assertIsNone(context["last_close_decision"])

    def test_nonfinite_and_missing_values_are_rejected(self):
        self.fixture()
        original = self.read_rows()
        for field, invalid in (("equity", "NaN"), ("equity", "inf"), ("equity", ""),
                               ("port_ret", "NaN"), ("gross_exp", ""), ("cost", "inf")):
            rows = [dict(row) for row in original]
            rows[1][field] = invalid
            self.write_csv(self.run / "primary" / "curve.csv", rows)
            with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                self.events()

    def test_missing_required_column_is_rejected(self):
        self.fixture()
        rows = [{k: v for k, v in row.items() if k != "equity"} for row in self.read_rows()]
        self.write_csv(self.run / "primary" / "curve.csv", rows)
        with self.assertRaisesRegex(ValueError, "columns"):
            self.events()

    def test_duplicate_and_unordered_dates_are_rejected(self):
        self.fixture()
        original = self.read_rows()
        for invalid in (original[0]["date"], "2024-12-31"):
            rows = [dict(row) for row in original]
            rows[1]["date"] = invalid
            self.write_csv(self.run / "primary" / "curve.csv", rows)
            with self.subTest(date=invalid), self.assertRaisesRegex(ValueError, "unique and increasing"):
                self.events()

    def test_portfolio_return_must_reconcile_to_net_equity(self):
        self.fixture()
        rows = self.read_rows()
        rows[1]["port_ret"] = -.19
        self.write_csv(self.run / "primary" / "curve.csv", rows)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.events()

    def test_benchmark_missing_evaluation_date_is_rejected(self):
        self.fixture([100, 90, 80, 100])
        rows = self.read_rows("fixed_half")
        rows.pop(2)  # A flat benchmark still reconciles numerically despite this missing date.
        self.write_csv(self.run / "fixed_half" / "curve.csv", rows)
        with self.assertRaisesRegex(ValueError, "dates do not match"):
            self.events()

    def test_missing_benchmark_file_is_not_silently_ignored(self):
        self.fixture()
        (self.run / "baseline" / "curve.csv").unlink()
        with self.assertRaises(FileNotFoundError):
            self.events()

    def test_optional_future_signal_date_is_rejected(self):
        days = self.fixture()
        self.write_csv(self.run / "primary" / "fills.csv", [{"date": days[1], "signal_date": days[2]}])
        with self.assertRaisesRegex(ValueError, "after execution"):
            self.events()

    def test_same_source_in_new_directory_has_same_ids(self):
        self.fixture()
        moved = self.folder / "renamed-run"
        shutil.copytree(self.run, moved)
        self.assertEqual([e["event_id"] for e in self.events()],
                         [e["event_id"] for e in failure_events.build_events(moved)])

    def test_new_extraction_timestamp_does_not_change_identity(self):
        self.fixture()
        batches = []
        for day in (26, 27):
            with patch.object(failure_events, "datetime") as clock:
                clock.now.return_value = datetime(2026, 10, day, tzinfo=timezone.utc)
                batches.append(self.events())
        self.assertNotEqual(batches[0][0]["created_at"], batches[1][0]["created_at"])
        self.assertEqual([e["event_id"] for e in batches[0]], [e["event_id"] for e in batches[1]])

    def test_zero_worst_days_keeps_only_drawdown(self):
        self.fixture()
        self.assertEqual([e["identity"]["event_type"] for e in self.events(worst_days=0)], ["max_drawdown"])

    def test_cli_outputs_and_second_import_deduplicates(self):
        self.fixture()
        database = self.folder / "private" / "memory.db"
        reports = []
        for number in range(2):
            output = self.folder / f"output-{number}"
            captured = io.StringIO()
            with redirect_stdout(captured):
                self.assertEqual(cli.main([str(self.run), "--out", str(output), "--db", str(database)]), 0)
            reports.append(json.loads(captured.getvalue()))
            events = json.loads((output / "events.json").read_text(encoding="utf-8"))
            self.assertEqual(len(events), 2)
            self.assertEqual(len(list(output.glob("*.txt"))), 2)
            self.assertEqual(json.loads((output / "manifest.json").read_text(encoding="utf-8")), reports[-1])
        self.assertEqual((reports[0]["import"]["inserted"], reports[0]["import"]["skipped"]), (2, 0))
        self.assertEqual((reports[1]["import"]["inserted"], reports[1]["import"]["skipped"]), (0, 2))
        self.assertEqual(reports[0]["event_ids"], reports[1]["event_ids"])
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM cards").fetchone()[0], 0)

    def test_cli_preview_creates_no_database(self):
        self.fixture()
        output = self.folder / "preview"
        with redirect_stdout(io.StringIO()):
            cli.main([str(self.run), "--out", str(output)])
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        self.assertIsNone(manifest["import"])
        self.assertEqual(list(self.folder.rglob("*.db")), [])

    def test_cli_existing_output_is_rejected_without_changes(self):
        self.fixture()
        output = self.folder / "existing"
        output.mkdir()
        marker = output / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        database = self.folder / "untouched.db"
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            cli.main([str(self.run), "--out", str(output), "--db", str(database)])
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
        self.assertFalse(database.exists())

    def test_cli_invalid_input_creates_neither_output_nor_database(self):
        self.fixture()
        rows = self.read_rows()
        rows[1]["equity"] = "NaN"
        self.write_csv(self.run / "primary" / "curve.csv", rows)
        output, database = self.folder / "invalid-output", self.folder / "invalid.db"
        with self.assertRaises(ValueError):
            cli.main([str(self.run), "--out", str(output), "--db", str(database)])
        self.assertFalse(output.exists())
        self.assertFalse(database.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
