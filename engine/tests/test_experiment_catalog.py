"""Evidence-ledger browsing must preserve timing and source attribution."""
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from memory_training.experiment_catalog import ExperimentCatalog


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ident = "runs/replay/primary"
        self.account = self.root / self.ident
        write_csv(self.account / "curve.csv", [
            {"date": "2025-01-01", "equity": 100, "cash": 10, "gross_exp": .9, "cost": 0, "candidate_id": "h001"},
            {"date": "2025-01-02", "equity": 120, "cash": 12, "gross_exp": .9, "cost": 1, "candidate_id": "h001"},
            {"date": "2025-01-03", "equity": 90, "cash": 9, "gross_exp": .9, "cost": 2, "candidate_id": "h002"},
            {"date": "2025-01-06", "equity": 96, "cash": 9, "gross_exp": .9, "cost": 0, "candidate_id": "h002"},
        ])
        write_csv(self.account / "holdings.csv", [
            {"date": "2025-01-02", "code": "US.A", "quantity": 1, "value": 108},
            {"date": "2025-01-03", "code": "US.B", "quantity": 2, "value": 81},
        ])
        write_csv(self.account / "fills.csv", [
            {"date": "2025-01-03", "code": "US.B", "quantity": 2, "price": 40, "cost": 2, "signal_date": "2025-01-02"},
        ])
        write_csv(self.account / "decisions.csv", [
            {"date": "2025-01-02", "reason": "prior decision", "multiplier": .5, "candidate_id": "h001"},
            {"date": "2025-01-03", "reason": "next day decision", "multiplier": 0, "candidate_id": "h002"},
        ])
        write_json(self.account / "validation_metrics.json", {"total_return": .0666667, "sharpe": 1.1})
        write_json(self.account.parent / "protocol.json", {"version": "0.4"})
        self.catalog = ExperimentCatalog(self.root)

    def test_list_is_compact_and_excludes_training_grid(self):
        write_csv(self.root / "runs/replay/training/fold01/h001/curve.csv", [{"date": "2025-01-01", "equity": 1}])
        result = self.catalog.list_experiments()
        self.assertEqual([self.ident], [r["id"] for r in result])
        self.assertNotIn("curve", result[0])
        self.assertTrue(result[0]["has_holdings"])

    def test_metrics_do_not_confuse_validation_with_full_replay(self):
        detail = self.catalog.detail(self.ident)
        self.assertAlmostEqual(-.04, detail["metrics"]["total_return"])
        self.assertEqual(.0666667, detail["reported_metrics"]["total_return"])
        self.assertEqual("full_saved_curve", detail["metrics_scope"])
        self.assertEqual("saved_validation_period", detail["reported_metrics_scope"])
        self.assertEqual(3, detail["metrics"]["total_costs"])
        self.assertEqual(["h001", "h002"], detail["strategy_version"]["candidate_ids"])

    def test_single_day_drawdown_uses_earlier_peak(self):
        inspection = self.catalog.inspect(self.ident, "2025-01-03", "2025-01-03")
        self.assertAlmostEqual(-.25, inspection["drawdown"]["minimum"])
        self.assertEqual("2025-01-02", inspection["drawdown"]["peak_date"])
        self.assertEqual("2025-01-03", inspection["drawdown"]["trough_date"])
        self.assertAlmostEqual(-.25, inspection["interval"]["total_return"])
        self.assertEqual("2025-01-02", inspection["interval"]["initial_equity_date"])
        self.assertEqual(["US.B"], [h["code"] for h in inspection["holdings"]])

    def test_fill_links_to_preceding_signal_not_same_day_decision(self):
        inspection = self.catalog.inspect(self.ident, "2025-01-03", "2025-01-03")
        self.assertEqual("next day decision", inspection["decisions"][0]["reason"])
        self.assertEqual("prior decision", inspection["preceding_signal_decisions"][0]["reason"])
        self.assertEqual("2025-01-02", inspection["fills"][0]["signal_date"])

    def test_range_can_include_non_trading_dates_but_not_reverse_or_empty(self):
        inspection = self.catalog.inspect(self.ident, "2025-01-04", "2025-01-06")
        self.assertEqual("2025-01-06", inspection["interval"]["start"])
        self.assertAlmostEqual(96 / 90 - 1, inspection["interval"]["total_return"])
        for start, end in (("2025-01-06", "2025-01-01"), ("2025-01-04", "2025-01-05"),
                           ("2025-01-99", "2025-02-01"), ("2025-1-1", "2025-01-01")):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                self.catalog.inspect(self.ident, start, end)

    def test_missing_ledgers_and_provenance_are_explicit(self):
        (self.account / "holdings.csv").unlink()
        inspection = self.catalog.inspect(self.ident, "2025-01-03", "2025-01-03")
        self.assertFalse(inspection["available"]["holdings"])
        self.assertEqual([], inspection["holdings"])
        self.assertEqual("not_recorded", inspection["provenance_status"])
        self.assertEqual([], inspection["provenance"])
        self.assertTrue(any("持倉" in note and "未包含" in note for note in inspection["notes"]))

    def test_unknown_ids_and_traversal_are_not_filesystem_input(self):
        for ident in ("../secret", "/etc/passwd", "runs/replay/../../secret", "runs/replay/primary/curve.csv",
                      "runs/replay/training/fold01/h001", "runs\\replay\\primary", 1):
            with self.subTest(ident=ident), self.assertRaises(ValueError):
                self.catalog.detail(ident)

    def test_rejects_invalid_equity_and_duplicate_dates(self):
        for rows in ([{"date": "2025-01-01", "equity": "NaN"}],
                     [{"date": "2025-01-01", "equity": 0}],
                     [{"date": "2025-01-01", "equity": 1}, {"date": "2025-01-01", "equity": 2}]):
            write_csv(self.account / "curve.csv", rows)
            with self.assertRaises(ValueError):
                self.catalog.detail(self.ident)

    def test_table_truncation_is_reported_without_changing_interval_metrics(self):
        write_csv(self.account / "holdings.csv", [{"date": "2025-01-03", "code": str(i), "value": 1} for i in range(503)])
        result = self.catalog.inspect(self.ident, "2025-01-03", "2025-01-03")
        self.assertEqual(503, result["table_counts"]["holdings"])
        self.assertEqual(500, len(result["holdings"]))
        self.assertTrue(result["table_truncated"]["holdings"])
        self.assertAlmostEqual(-.25, result["drawdown"]["minimum"])

    def test_browsing_is_read_only_and_json_serializable(self):
        before = {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*") if p.is_file()}
        json.dumps(self.catalog.detail(self.ident), allow_nan=False)
        json.dumps(self.catalog.inspect(self.ident, "2025-01-01", "2025-01-06"), allow_nan=False)
        after = {p.relative_to(self.root): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_exact_research_provenance_and_feedback_updates(self):
        ident = "research_history/session/candidates/distilled-r01-c01/primary"
        account = self.root / ident
        write_csv(account / "curve.csv", [{"date": "2025-01-01", "equity": 100, "candidate_id": "distilled-r01-c01"}])
        state = {"arms": {"distilled": {"rounds": [
            {"number": 1, "snapshot_at": "2026-10-28T00:00:00Z", "memories": [
                {"memory_id": "used", "raw": "original", "draft": {"hypothesis": "unverified"}},
                {"memory_id": "context_only", "raw": "not cited", "draft": {}}],
             "records": [{"candidate_id": "distilled-r01-c01", "status": "not_eligible",
                "parent_candidate_id": "initial-h006", "proposal": {"memory_ids": ["used"], "hypothesis": "test"},
                "assessment": {"eligible": False}, "outcome_import": {"events": [{"event_id": "feedback"}]},
                "evaluation": {"metrics": {"sharpe": 1.5}, "strategy_signature": "signature"}}]},
            {"number": 2, "memories": [{"memory_id": "feedback", "raw": "result", "draft": {}}], "records": []},
        ]}}}
        write_json(self.root / "research_history/session/research_state.json", state)
        detail = self.catalog.detail(ident)
        self.assertEqual("recorded", detail["provenance_status"])
        self.assertEqual(["used_in", "available_not_cited"], [p["reference_type"] for p in detail["provenance"]])
        self.assertEqual("original", detail["provenance"][0]["raw"])
        self.assertEqual("arms.distilled.rounds[0].memories[0]", detail["provenance"][0]["locator"])
        self.assertEqual("feedback", detail["evidence"][0]["feedback_memories"][0]["memory_id"])
        self.assertEqual("not_eligible", detail["evidence"][0]["status"])
        self.assertEqual("signature", detail["strategy_version"]["strategy_signature"])
        self.assertEqual(1.5, detail["reported_metrics"]["sharpe"])


class SavedRepositoryEvidenceTests(unittest.TestCase):
    def test_real_v4_and_factor_archives(self):
        root = Path(__file__).resolve().parents[1]
        if not (root / "runs/stage4-diagnosed-20261025/primary/curve.csv").is_file():
            self.skipTest("Repository evidence not present in this distribution")
        catalog = ExperimentCatalog(root)
        primary = catalog.detail("runs/stage4-diagnosed-20261025/primary")
        self.assertEqual(527, len(primary["curve"]))
        self.assertAlmostEqual(.5325414725227726, primary["reported_metrics"]["total_return"])
        self.assertTrue(primary["available"]["holdings"])
        factor = catalog.detail("research_history/factor-session-20261028/candidates/distilled-r02-c01/primary")
        self.assertTrue(factor["provenance"])
        self.assertEqual(2, factor["provenance"][0]["round"])
        self.assertFalse(factor["available"]["holdings"])
        self.assertEqual("not_eligible", factor["evidence"][0]["status"])


if __name__ == "__main__":
    unittest.main()
