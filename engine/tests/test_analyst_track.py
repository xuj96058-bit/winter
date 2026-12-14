"""Test-only chronological registers. No service, account or installed data access."""
from __future__ import annotations

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from early_winter.analyst_track import analyst_track_report, sync_analyst_track

T0 = "2026-01-05T15:00:00+00:00"
T1 = "2026-01-07T21:15:00+00:00"
T2 = "2026-01-08T22:00:00+00:00"


def write(file, obj):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(obj, ensure_ascii=False), "utf8")


def run(root, *, name="alpha", when=T0, **updates):
    folder = root / "memory_training" / "private" / "investment_agent_runs" / name
    data = {"symbol": "MSFT", "title": "Private input"}
    sha = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    source = {"id": "E1", "available_at": when, "sha256": sha}
    review = dict(analyst="buffett", ticker="MSFT", subject="MSFT", scope="company",
                  status="reviewed", review_id="R1", horizon_days=1, confidence=80,
                  signal="bullish", evidence_ids=["E1"], supplied_evidence_ids=["E1"])
    review.update(updates)
    result = dict(status="completed", sources=[source], question="private question", completed_at=when,
                  as_of=when, company_reviews=[review])
    write(folder / "result.json", result)
    write(folder / "evidence" / "E1.json", dict(source, data=data))
    return folder, result


def panel(when=T1, start=100, end=110, q=103):
    return {"captured_at": when, "prices": {
        "MSFT": {"2026-01-06": start, "2026-01-07": end},
        "QQQ": {"2026-01-06": 100, "2026-01-07": q},
    }}


class TrackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine = Path(temp.name) / "engine"
        self.db = self.engine / "isolated.sqlite3"

    def sync(self, at=T0, folder=None, snapshots=()):
        return sync_analyst_track(self.engine, run_dir=folder, db_path=self.db,
                                  snapshots=snapshots, as_of=at)

    def read(self, at=T2):
        return analyst_track_report(self.engine, db_path=self.db, as_of=at)

    def test_readonly_empty_and_isolation(self):
        self.assertEqual(self.read()["status"], "empty")
        self.assertFalse(self.db.exists())
        with self.assertRaises(ValueError):
            self.sync(datetime(2026, 1, 1))
        with self.assertRaisesRegex(ValueError, "isolated_db"):
            sync_analyst_track(self.engine, snapshots=[panel()])
        self.sync()
        with self.assertRaisesRegex(ValueError, "mode_mismatch"):
            sync_analyst_track(self.engine, db_path=self.db, as_of=T1)
        with self.assertRaisesRegex(ValueError, "clock_regression"):
            self.sync("2026-01-01T12:00:00Z")

    def test_exact_endpoints_sealed_once_and_read_as_of(self):
        folder, _ = run(self.engine)
        early = self.sync(T0, folder, [panel()])
        row = early["records"][0]
        self.assertEqual((row["entry_date"], row["due_date"]), ("2026-01-06", "2026-01-07"))
        self.assertEqual(row["origin"], "prospective")
        self.assertEqual(row["status"], "pending")
        self.assertNotIn("closes", row)
        self.assertEqual(self.sync("2026-01-07T21:14:59Z", snapshots=[panel()])["counts"]["pending"], 1)
        late = self.sync(T1, snapshots=[panel(T2, end=1), panel()])
        result = late["records"][0]
        self.assertEqual(result["status"], "scored")
        self.assertTrue(result["hit"])
        self.assertEqual(result["return_pct"], 10)
        self.assertEqual(result["benchmark_return_pct"], 3)
        self.assertEqual(result["excess_pp"], 7)
        self.assertEqual(result["closes"], [100, 110])
        self.assertEqual(result["benchmark_closes"], [100, 103])
        self.assertEqual(late["analysts"][0]["sample_status"], "insufficient")
        self.assertIsNone(late["analysts"][0]["hit_rate_pct"])
        self.assertEqual(self.sync(T2, snapshots=[panel(end=1)])["records"], late["records"])
        self.assertEqual(self.read(T0)["records"], early["records"])
        self.assertEqual(self.read("2026-01-04T00:00:00Z")["counts"]["total"], 0)
        self.assertNotIn("private", json.dumps(late, allow_nan=False).lower())
        self.assertNotIn(b"private question", self.db.read_bytes())

    def test_never_merge_panels_fill_dates_or_score_future_captures(self):
        folder, _ = run(self.engine)
        self.sync(T0, folder)
        a, b = panel(), panel()
        del a["prices"]["QQQ"]["2026-01-06"]
        del b["prices"]["MSFT"]["2026-01-07"]
        b["prices"]["MSFT"]["2026-01-05"] = 1
        report = self.sync(T1, snapshots=[a, b, panel(T2), panel(start=0),
                                          panel(end=float("nan")), panel(q=True),
                                          panel("2026-01-07T21:14:00Z")])
        self.assertEqual(report["counts"]["due"], 1)
        self.assertEqual(report["counts"]["scored"], 0)
        self.assertGreater(report["diagnostics"]["invalid_market_snapshot"], 0)
        self.assertEqual(self.sync(T2, snapshots=[panel(T2)])["counts"]["scored"], 1)
        self.assertEqual(self.read(T1)["counts"]["due"], 1)

    def test_bearish_direction_distinct_from_benchmark_and_neutral(self):
        folder, result = run(self.engine, signal="bearish")
        result["company_reviews"].append(dict(result["company_reviews"][0], review_id="R2",
                                               analyst="munger", signal="neutral"))
        write(folder / "result.json", result)
        self.sync(T0, folder)
        report = self.sync(T1, snapshots=[panel(end=101, q=104)])
        rows = {r["analyst"]: r for r in report["records"]}
        self.assertEqual(report["counts"]["missed"], 1)
        self.assertEqual(report["errors"], {"wrong_direction": 1})
        self.assertEqual(rows["buffett"]["reason"], "wrong_direction")
        self.assertTrue(rows["buffett"]["relative_hit"])
        self.assertEqual(rows["buffett"]["signed_excess_pp"], 3)
        self.assertEqual(rows["munger"]["status"], "observed")
        self.assertIsNone(rows["munger"]["hit"])
        self.assertEqual(report["counts"]["scored"], 1)
        self.assertEqual(report["counts"]["neutral"], 1)

    def test_archive_unknown_horizon_and_duplicate_run_no_backdating(self):
        folder, result = run(self.engine, horizon_days=None)
        result["as_of"] = "2025-12-12T12:00:00Z"
        result["sources"][0]["available_at"] = result["as_of"]
        write(folder / "result.json", result)
        source = folder / "evidence" / "E1.json"
        write(source, dict(json.loads(source.read_text("utf-8")), available_at=result["as_of"]))
        old = self.sync(T0, folder)["records"][0]
        self.assertEqual(old["origin"], "archive")
        self.assertEqual(old["reason"], "missing_horizon")
        self.assertIsNone(old["due_date"])
        self.assertEqual(old["decision_at"], T0)
        other, _ = run(self.engine, name="other", horizon_days=None)
        latest = self.sync(T0, other)
        row = next(r for r in latest["records"] if r["origin"] == "prospective")
        self.assertEqual(row["horizon_days"], 63)
        self.assertEqual(row["horizon_source"], "monitor_default")
        self.assertEqual(len(latest["archive_analysts"]), 1)
        self.assertEqual(latest["analysts"][0]["total"], 1)

    def test_archive_retrospective_only(self):
        run(self.engine)
        report = self.sync(T2, snapshots=[panel()])
        self.assertEqual(report["archive_analysts"][0]["hits"], 1)
        self.assertEqual(report["analysts"], [])
        self.assertEqual(report["counts"]["prospective"], 0)
        self.assertEqual(self.read(T1)["records"], [])

    def test_revision_identical_copy_concurrent_window_and_conflicting_edit(self):
        folder, result = run(self.engine)
        result["company_reviews"].append(dict(result["company_reviews"][0], signal="bearish",
                                               review_id="R2", reassessment_of="R1"))
        write(folder / "result.json", result)
        report = self.sync(T0, folder)
        self.assertEqual(report["counts"]["pending"], 1)
        self.assertEqual(report["records"][1]["reason"], "superseded")
        self.assertEqual(self.sync(T0, folder)["event_count"], report["event_count"])
        copy, _ = run(self.engine, name="same")
        write(copy / "result.json", result)
        self.assertEqual(self.sync(T0, copy)["counts"]["total"], 2)
        other, _ = run(self.engine, name="different", confidence=86)
        self.assertEqual(self.sync(T0, other)["counts"]["unscored"], 2)
        result["company_reviews"][1]["signal"] = "bullish"
        write(folder / "result.json", result)
        scored = self.sync(T1, snapshots=[panel(end=90)])
        self.assertEqual(scored["diagnostics"]["registered_run_changed"], 1)
        self.assertEqual(scored["counts"]["scored"], 1)
        self.assertEqual(scored["counts"]["hits"], 1)

    def test_reject_bad_reviews_and_evidence_even_when_uncited_but_supplied(self):
        for i, changes in enumerate([
            {"ticker": "BTC-USD"}, {"signal": "buy"}, {"confidence": True}, {"confidence": 101},
            {"analyst": "fake"}, {"horizon_days": False}, {"horizon_days": 0},
            {"supplied_evidence_ids": ["E1", "E2"]}, {"evidence_ids": ["../result"]},
            {"scope": "market"}, {"evidence_ids": []},
        ]):
            run(self.engine, name=str(i), **changes)
        folder, result = run(self.engine, name="future")
        source = folder / "evidence" / "E1.json"
        write(source, dict(json.loads(source.read_text("utf-8")), available_at=T1))
        folder, _ = run(self.engine, name="changed")
        source = folder / "evidence" / "E1.json"
        write(source, dict(json.loads(source.read_text("utf-8")), data={"symbol": "AAPL"}))
        run(self.engine, name="abstain", status="abstained")
        run(self.engine, name="later", when=T1)
        folder, result = run(self.engine, name="incomplete")
        write(folder / "result.json", dict(result, status="incomplete"))
        report = self.sync()
        self.assertFalse(report["records"])
        self.assertEqual(report["diagnostics"]["unverified_review"], 13)
        self.assertEqual(report["diagnostics"]["rejected_future_evidence"], 1)
        self.assertEqual(report["diagnostics"]["rejected_invalid_source"], 1)
        self.assertEqual(report["diagnostics"]["invalid_research_time"], 1)
        self.assertEqual(report["diagnostics"]["incomplete_run"], 1)
        self.assertEqual(report["diagnostics"]["abstained"], 1)
        self.assertEqual(self.read()["diagnostics"], report["diagnostics"])
        self.assertEqual(self.sync()["event_count"], report["event_count"])

    def test_native_knowledge_revocation_hides_review_and_blocks_outcome(self):
        folder, result = run(self.engine, name="winter-" + "a" * 64)
        write(folder / "result.json", dict(result, knowledge_receipts=[{"example": True}]))
        with patch("early_winter.analyst_track._access", return_value=True):
            self.assertEqual(self.sync(T0, folder)["counts"]["pending"], 1)
        with patch("early_winter.analyst_track._access", return_value=False):
            report = self.sync(T1, snapshots=[panel()])
            self.assertEqual(report["diagnostics"]["withheld_runs"], 1)
            self.assertFalse(report["records"])
            self.assertFalse(self.read(T0)["records"])
        with patch("early_winter.analyst_track._access", return_value=True):
            self.assertEqual(self.read(T1)["counts"]["due"], 1)
            self.assertEqual(self.sync(T2, snapshots=[panel()])["counts"]["scored"], 1)
        with patch("early_winter.analyst_track._access", return_value=False):
            self.assertFalse(self.read()["analysts"])
            self.assertEqual(self.read()["counts"]["scored"], 0)

    def test_default_db_accepts_only_native_directories_and_reloads_without_writing(self):
        when = datetime.now(timezone.utc).isoformat()
        fake, _ = run(self.engine, when=when)
        blocked = sync_analyst_track(self.engine, run_dir=fake)
        self.assertEqual(blocked["diagnostics"]["non_native_run"], 1)
        folder, _ = run(self.engine, when=when, name="winter-" + "b" * 64)
        report = sync_analyst_track(self.engine, run_dir=folder)
        self.assertEqual(report["records"][0]["native_run_id"], folder.name)
        db = folder.parents[1] / "analyst_track.sqlite3"
        before = db.read_bytes()
        self.assertEqual(analyst_track_report(self.engine)["records"], report["records"])
        self.assertEqual(before, db.read_bytes())

    def test_parallel_hooks_keep_first_forecast_per_window(self):
        when = datetime.now(timezone.utc).isoformat()
        folders = [run(self.engine, name="winter-" + str(i) * 64, when=when, confidence=i + 65)[0]
                   for i in range(4)]
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = [executor.submit(sync_analyst_track, self.engine, run_dir=f) for f in folders * 2]
            for task in results:
                task.result(timeout=12)
        report = analyst_track_report(self.engine)
        self.assertEqual(report["counts"]["total"], 4)
        self.assertEqual(sum(r["reason"] == "duplicate_window" for r in report["records"]), 3)

    def test_ambiguous_json_rejected(self):
        folder, _ = run(self.engine)
        file = folder / "result.json"
        file.write_text('{"status":"incomplete",' + file.read_text("utf8")[1:], "utf8")
        report = self.sync(T0, folder)
        self.assertEqual(report["diagnostics"]["invalid_run"], 1)
        self.assertEqual(report["counts"]["total"], 0)

    def test_regime_only_uses_predecision_market_vintage(self):
        folder, _ = run(self.engine)
        historical = {"captured_at": "2026-01-02T22:00:00Z",
                      "prices": {"QQQ": {"2025-12-03": 100, "2026-01-02": 105}}}
        later = deepcopy(historical)
        later["captured_at"] = T1
        later["prices"]["QQQ"]["2026-01-02"] = 55
        self.sync(T0, folder, [historical, later])
        report = self.sync(T1, snapshots=[panel(), later])
        self.assertEqual(report["records"][0]["regime_qqq_pct"], 5)
        self.assertEqual(report["by_regime"][0]["regime"], "up")

    def test_half_day_and_holiday(self):
        stamp = "2026-11-24T15:00:00Z"
        folder, _ = run(self.engine, when=stamp)
        row = self.sync(stamp, folder)["records"][0]
        self.assertEqual((row["entry_date"], row["due_date"]), ("2026-11-25", "2026-11-27"))
        self.assertEqual(self.read("2026-11-27T18:14:59Z")["counts"]["pending"], 1)
        self.assertEqual(self.read("2026-11-27T18:15:00Z")["counts"]["due"], 1)

    def test_hash_chain_detects_edit_or_truncation(self):
        folder, _ = run(self.engine)
        self.sync(T0, folder)
        con = sqlite3.connect(self.db)
        self.addCleanup(con.close)
        for stmt in ("UPDATE analyst_events SET payload='{}' WHERE seq=2", "DELETE FROM analyst_events WHERE seq=2"):
            con.execute(stmt)
            con.commit()
            with self.assertRaisesRegex(ValueError, "integrity_failure"):
                self.read()
            with self.assertRaisesRegex(ValueError, "integrity_failure"):
                self.sync(T1)

    def test_confidence_is_ordinal_observed_hits_only(self):
        prices = {"MSFT": {}, "QQQ": {}}
        for i in range(20):
            when = datetime(2026, 2, 2, 15, tzinfo=timezone.utc) + timedelta(days=i // 4, minutes=i)
            name = "AB" + chr(65 + i % 4)
            folder, _ = run(self.engine, name=str(i), when=when.isoformat(), ticker=name, subject=name)
            report = self.sync(when, folder)
            row = report["records"][0]
            for j, d in enumerate((row["entry_date"], row["due_date"])):
                prices["QQQ"][d] = 100
                prices.setdefault(name, {})[d] = 100 + i // 4 + j
        end = "2026-02-11T22:00:00Z"
        bucket = self.sync(end, snapshots=[{"captured_at": end, "prices": prices}])["by_confidence"][0]
        self.assertEqual(bucket["scored"], 20)
        self.assertEqual(bucket["entry_sessions"], 5)
        self.assertEqual(bucket["sample_status"], "descriptive")
        self.assertEqual(bucket["hit_rate_pct"], 100)
        self.assertNotIn("probability", bucket)
        self.assertNotIn("brier", bucket)

    def test_native_panel_tamper_and_repair(self):
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            self.skipTest("parquet support unavailable")
        folder, _ = run(self.engine)
        market = self.engine.parent / "data" / "ndxbots_market" / "snapshot"
        market.mkdir(parents=True)
        file = market / "daily.parquet"
        table = pa.table({"code": ["US.MSFT"] * 2 + ["US.QQQ"] * 2, "close": [100, 90, 50, 52],
                          "date": [date(2026, 1, 6), date(2026, 1, 7)] * 2})
        pq.write_table(table, file)
        content = file.read_bytes()
        meta = dict(as_of="2026-01-07", capture=market.name, benchmark="QQQ", fetched_at=T1,
                    price_source="https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                    price_basis="Yahoo daily OHLC × adjusted-close / quoted-close; volume as published.",
                    panel_sha256=hashlib.sha256(content).hexdigest())
        write(market / "metadata.json", meta)
        self.sync(T0, folder, None)
        file.write_bytes(content + b"x")
        report = self.sync(T1, snapshots=None)
        self.assertEqual(report["counts"]["due"], 1)
        self.assertEqual(report["diagnostics"]["unreadable_market_panel"], 1)
        file.write_bytes(content)
        scored = self.sync(T2, snapshots=None)["records"][0]
        self.assertEqual(scored["price_source"]["panel_sha256"], meta["panel_sha256"])
        self.assertEqual(scored["excess_pp"], -14)
        self.assertEqual(scored["reason"], "wrong_direction")


if __name__ == "__main__":
    unittest.main()
