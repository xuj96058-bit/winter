from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import news_signal_replay as replay


def event(key, change=12.6, symbol="COST"):
    return dict(event_id=key, evidence_id="N-" + key, symbol=symbol, published_at="2026-11-04T23:59:59Z",
                available_at="2026-11-05T03:42:41Z", event_type=replay.news_signal_risk.EVENT_TYPES[symbol],
                direction="buy" if change > 0 else "sell", observed_pct=change, reason="verified")


class NewsIntentLedger(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "ledger.sqlite3"
        self.events = [event("1")]
        def source(first, last, *, coverage, **options):
            coverage.update(observations=len(self.events), missing_stores=[])
            return self.events
        self.collect = self.enterContext(patch.object(replay.news_signal_events, "collect_events", side_effect=source))
        self.enterContext(patch("winter_agents.vibe_daily.settings", return_value={"enabled": True, "feed_enabled": True}))

    def run_example(self, **options):
        return replay.replay(path=self.path, use_model=False, **options)

    def test_reading_empty_is_readonly_and_reruns_reuse_ledger_record(self):
        self.assertFalse(replay.list_runs(self.path))
        self.assertIsNone(replay.get_run("missing", self.path))
        self.assertFalse(replay.schedule_status(self.path)["enabled"])
        self.assertFalse(self.path.exists())
        a = self.run_example()
        b = self.run_example()
        self.assertEqual(a, b)
        self.assertEqual(a["counts"]["intents"], 1)
        self.assertEqual(a["records"][0]["intent"]["status"], "proposed")
        self.assertLess(a["remaining_cash"], a["capital"])
        self.assertEqual(replay.get_run(a["id"], self.path), a)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM execution_intents").fetchone()[0], 1)
        self.assertNotIn("records", replay.list_runs(self.path)[0])

    def test_same_event_or_open_symbol_cannot_reserve_twice(self):
        self.events.extend([dict(self.events[0], evidence_id="N-2"), event("3")])
        result = self.run_example()
        self.assertEqual(result["counts"]["intents"], 1)
        self.assertEqual([v["risk"]["reason"] for v in result["records"][1:]],
                         ["duplicate_event", "outstanding_proposal_for_symbol"])
        remaining = result["capital"] - result["records"][0]["intent"]["reserved_cash"]
        self.assertAlmostEqual(result["remaining_cash"], remaining, places=2)

    def test_sell_reserves_existing_shares_without_creating_proceeds(self):
        self.events[:] = [event("1", -12.6), event("2", -16.1)]
        self.assertIsNone(self.run_example()["records"][0]["intent"])
        result = self.run_example(opening_symbol="COST", opening_shares=3)
        sold = result["records"][0]["intent"]
        self.assertEqual((sold["side"], sold["quantity"], sold["reserved_cash"]), ("sell", 3, 0))
        self.assertIsNone(sold["stop_loss"])
        self.assertEqual(result["remaining_cash"], result["capital"])
        self.assertEqual(result["counts"]["intents"], 1)

    def test_capital_and_dates(self):
        for options in ({"capital": True}, {"capital": "nan"}, {"capital": 0}, {"capital": 0.001},
                        {"opening_symbol": "bogus"}, {"opening_shares": True}, {"opening_shares": 1},
                        {"start_date": "2020-01-01"}, {"end_date": "2099-01-01"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.run_example(**options)
        self.assertFalse(self.path.exists())

    def test_concurrent_atomic_commits(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = [v["id"] for v in pool.map(lambda _: self.run_example(), range(2))]
        self.assertEqual(ids[0], ids[1])
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM run_intents").fetchone()[0], 1)

    def test_scheduler_disabled_pre_enable_history_and_retries(self):
        self.assertIsNone(replay.after_collection("2026-11-05T04:00:00Z", path=self.path))
        with patch.object(replay, "_now", return_value="2026-11-05T00:00:00+00:00"):
            state = replay.set_schedule(True, self.path)
        self.assertTrue(state["enabled"])
        self.assertIsNone(replay.after_collection("2026-11-04T13:00:00Z", path=self.path))
        batch = "2026-11-05T03:45:00+00:00"
        with patch.object(replay, "_now", return_value="2026-11-05T04:00:00+00:00"):
            with patch.object(replay, "replay", side_effect=OSError("test")):
                with self.assertRaises(OSError):
                    replay.after_collection(batch, path=self.path)
            fault = replay.schedule_status(self.path)
            self.assertIsNone(fault["last_batch"])
            self.assertEqual(fault["last_error"], "OSError")
            run_id = replay.after_collection(batch, path=self.path)
            self.assertTrue(run_id)
            self.assertIsNone(replay.after_collection(batch, path=self.path))
        self.assertEqual(replay.schedule_status(self.path)["last_run_id"], run_id)
        self.assertEqual(self.collect.call_args.kwargs["observed_from"], state["started_at"])
        self.assertEqual(replay.get_run(run_id, self.path)["scope"], "scheduled")
        self.assertFalse(replay.set_schedule(False, self.path)["enabled"])

    def test_failure_writes_no_partial_intents(self):
        result = self.run_example()
        altered = {key: value for key, value in result.items() if key not in ("id", "created_at")}
        altered["records"].append(altered["records"][0])  # breaks the link-table uniqueness constraint
        with self.assertRaises(sqlite3.IntegrityError):
            replay._save(altered, self.path)
        self.assertEqual(len(replay.list_runs(self.path)), 1)

    def test_reservations_expire_and_old_events_are_not_reproposed(self):
        self.events.extend([dict(event("2"), published_at="2026-11-06T01:00:00Z", available_at="2026-11-06T04:00:00Z"),
                            dict(event("2"), evidence_id="N-3", published_at="2026-11-07T01:00:00Z",
                                 available_at="2026-11-07T05:00:00Z")])
        result = self.run_example(end_date="2026-11-08")
        self.assertEqual(result["counts"]["intents"], 2)
        self.assertEqual(result["reserved_cash"], 0)
        self.assertEqual(result["records"][-1]["risk"]["reason"], "duplicate_event")

    def test_disabling_in_flight_schedule_cancels_commit(self):
        with patch.object(replay, "_now", return_value="2026-11-05T00:00:00+00:00"):
            start = replay.set_schedule(True, self.path)["started_at"]
        original_save = replay._save
        def finish_after_disable(snapshot, path):
            replay.set_schedule(False, self.path)
            return original_save(snapshot, path)
        with patch.object(replay, "_save", side_effect=finish_after_disable), self.assertRaises(ValueError):
            replay.replay(path=self.path, observed_from=start, use_model=False)
        self.assertEqual(replay.list_runs(self.path), [])
