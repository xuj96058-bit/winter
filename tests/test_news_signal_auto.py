from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import news_signal_auto as auto, news_signal_dispatch as dispatch, news_signal_replay as ledger


class AutoRunTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "ledger.db"
        self.at = datetime(2026, 11, 5, 4, 0, tzinfo=timezone.utc)
        self.enterContext(patch.object(auto, "_now", side_effect=lambda: self.at))
        self.event = dict(symbol="COST", evidence_id="N-1", event_id="E-1", event_type="monthly_net_sales_yoy",
                          observed_pct=12.6, direction="buy", published_at="2026-11-04T22:00:00+00:00",
                          rule_id="costco_monthly_net_sales_yoy_v1", period="2026-10",
                          available_at="2026-11-05T03:00:00+00:00", reason="verified", title="Costco monthly net sales",
                          excerpt="Net sales rose by 12.6% year over year", url="https://investor.costco.com/example",
                          publisher="Costco")
        self.enterContext(patch("winter_agents.news_signal_events.collect_events",
                                side_effect=lambda *a, **k: [dict(self.event)]))
        self.enterContext(patch("winter_agents.news_signal_market.refresh_market",
                                return_value={"status":"ready", "latest_session":"2026-11-04"}))
        self.collect = self.enterContext(patch("winter_agents.news_signal_channels.refresh",
                                               return_value={"sources":[{"status":"ok"}],"added":1}))
        self.enterContext(patch.object(auto, "_daily_brief", return_value="brief"))
        self.enterContext(patch("winter_agents.news_risk_manager.review", side_effect=lambda report, inputs:
            dict(status="decided", inputs=inputs, capacity_pct=75, stop_atr_multiple=1.5, rationale_code="direct_evidence")))
        self.model = self.enterContext(patch.object(dispatch.model, "route", return_value={
            "status":"completed","labels":[{"evidence_id":"N-1","route":"verify_increase"}]}))

    def test_start_tick_resume_and_cross_cycle_dedup(self):
        self.assertFalse(auto.status(self.path)["enabled"])
        self.assertFalse(self.path.exists())
        self.assertRaises(ValueError, auto.request_run, self.path)
        s = auto.set_enabled(True, self.path)
        self.assertEqual(s["state"], "queued")
        self.assertEqual(s, auto.set_enabled(True, self.path))
        result = auto.tick(self.path)
        self.assertEqual(result["state"], "completed")
        cycle = result["last_cycle"]
        self.assertEqual(cycle["counts"]["intents"], 1)
        row = ledger.get_run(cycle["run_id"], self.path)["records"][0]
        self.assertEqual(row["intent"]["as_of"], self.at.isoformat())
        self.assertEqual(row["event"]["workflow_action"], "verify_increase")
        self.assertEqual(row["risk"]["last_session"], "2026-11-04")
        auto.tick(self.path)
        self.collect.assert_called_once()
        auto.request_run(self.path)
        self.assertEqual(auto.tick(self.path)["last_cycle"]["counts"]["events"], 0)
        self.model.assert_called_once()
        with closing(ledger._read(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM auto_proposals").fetchone()[0], 1)
        self.assertEqual(auto.set_enabled(False, self.path)["state"], "manual")
        self.assertFalse(auto.tick(self.path)["enabled"])

    def test_retry_model_outage_without_unreviewed_order(self):
        self.model.return_value = {"status":"failed","reason":"busy","labels":[]}
        auto.set_enabled(True, self.path)
        s = auto.tick(self.path)
        self.assertEqual(s["state"], "partial")
        self.assertEqual(s["last_cycle"]["counts"]["intents"], 0)
        self.assertEqual(s["last_cycle"]["analysis"]["failed"], 1)
        self.at += timedelta(minutes=31)
        self.model.return_value = {"status":"completed","labels":[{"evidence_id":"N-1","route":"verify_increase"}]}
        self.assertEqual(auto.tick(self.path)["last_cycle"]["counts"]["intents"], 1)

    def test_model_cannot_override_metric_or_declined_verification(self):
        self.model.return_value = {"status":"completed","labels":[{"evidence_id":"N-1","route":"verify_decrease"}]}
        auto.set_enabled(True, self.path)
        s = auto.tick(self.path)["last_cycle"]
        self.assertEqual(s["counts"]["intents"], 0)
        row = ledger.get_run(s["run_id"], self.path)["records"][0]
        self.assertEqual(row["event"]["candidate_direction"], "buy")
        self.assertEqual(row["event"]["direction"], "hold")

    def test_disable_during_collection_discards_work(self):
        self.collect.side_effect = lambda: auto.set_enabled(False,self.path)
        auto.set_enabled(True,self.path)
        self.assertFalse(auto.tick(self.path)["enabled"])
        self.model.assert_not_called()
        self.assertEqual(ledger.list_runs(self.path), [])

    def test_research_actions_collect_distinct_local_references(self):
        event = dict(self.event)
        other = dict(self.event,evidence_id="N-2",url="https://investor.costco.com/other")
        self.model.return_value = {"status":"completed","labels":[{"evidence_id":"N-1","route":"request_evidence"}]}
        mixed = dispatch.dispatch([event], [event, other], self.at, lambda _:None)
        self.assertEqual(mixed["routes"], {"request_evidence":1})
        self.assertEqual(event["related_evidence_ids"], ["N-2"])
        self.assertEqual(event["direction"], "hold")

    def test_expired_items_do_not_trigger_model_or_orders(self):
        self.at += timedelta(days=4)
        auto.set_enabled(True,self.path)
        cycle = auto.tick(self.path)["last_cycle"]
        self.assertEqual(cycle["analysis"]["expired"], 1)
        self.assertEqual(cycle["counts"]["intents"], 0)
        self.model.assert_not_called()
