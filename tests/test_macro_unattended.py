"""Synthetic regular sessions. Never use production state, external news, models or broker APIs."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from early_winter_news import news_store
from winter_agents import background_mandate, forward_monitor
from winter_agents import macro_news, macro_paper as paper, macro_research as research
from winter_agents import macro_research_model, macro_review, macro_worker, vibe_paper_desk as desk


class MacroUnattended(TestCase):
    def setUp(self):
        self.bind(Path(self.enterContext(TemporaryDirectory())))

    def stub(self, obj, name, **kwargs):
        return self.enterContext(patch.object(obj, name, **kwargs))

    def bind(self, root):
        self.now = datetime(2026,12,7,14,30,tzinfo=timezone.utc)
        self.stub(desk, "_db", return_value=root / "paper.sqlite3")
        self.stub(desk, "_now", side_effect=lambda: self.now)
        self.stub(news_store, "_now", side_effect=lambda: self.now.isoformat(timespec="microseconds"))
        self.stub(macro_worker, "NEWS_DB", new=root / "news.sqlite3")
        self.stub(macro_news, "_now", side_effect=lambda: self.now)
        self.stub(macro_news, "_investat", return_value=({"status":"not_configured"}, 120))
        self.stub(macro_news, "_yahoo", side_effect=self.wire)
        self.stub(macro_news.daily, "process_batch", return_value={"processed_chunks":0,"inference_calls":0})
        self.stub(research, "_connections", new={})
        self.stub(research, "_rejected", new=set())
        self.grant = self.stub(background_mandate, "connection", return_value=("gpt-6.2-sol","fixture-macro-credential"))
        self.stub(research.research_budget, "task_limit", return_value=3.)
        self.stub(paper, "reference", side_effect=lambda *a,**k: dict(price=100., atr14=2., symbol="TLT",
            as_of=self.now.isoformat(), price_type="regular_daily_close"))
        self.send = self.stub(macro_research_model, "send", side_effect=self.response)
        self.bars = self.stub(paper, "_market", side_effect=self.market)
        record = paper.create()
        self.key = record["id"]
        if record["state"] == "configured":
            paper.start(self.key,record["revision"],confirmed=True)

    def wire(self, store, sequence):
        stamp = self.now.date().isoformat()
        article = dict(source_id=macro_news.YAHOO, source_name="Synthetic news", source_kind="media",
                       title="Economic release " + stamp, summary=f"Output for {stamp} was unchanged.",
                       url="https://finance.yahoo.com/news/paper-fixture-" + stamp,
                       content_scope="attributed_summary", published_at=(self.now-timedelta(minutes=3)).isoformat())
        store.ingest([article], queue_notifications=False)
        return {"status":"ok","added":1}, 1800

    def response(self, payload, credential):
        import json
        self.assertNotIn(credential, str(payload))
        context = json.loads(payload["input"])
        if payload["tool_choice"]["name"].endswith("research"):
            self.assertEqual(len(context["evidence"]), 2 if self.now.day == 11 else 1)
            source = context["evidence"][0]
            self.assertEqual(source["provider"], "yahoo")
            hold = self.now.day == 8
            return dict(action="hold" if hold else "investigate", symbol="" if hold else "TLT",
                        thesis="Synthetic rate surprise", invalidation="Revision", evidence_ids=[source["id"]]), {}
        return dict(action="buy", entry_limit=100., take_profit=105., valid_hours=6, rationale="Synthetic pullback"), {}

    def market(self, symbol, since, now):
        price = 106. if now.minute == 32 else 100.
        return [dict(at=(now-timedelta(minutes=1)).isoformat(),open=price,low=price-1.,high=price+1.,
                     close=price,volume=5000)], {}

    def begin(self):
        forward_monitor.run_once(strategy_kind="macro")
        forward_monitor.run_once(strategy_kind="macro_news")
        forward_monitor.run_once(strategy_kind="macro_research")
        return research.status(self.key)

    def test_missing_shared_ledger_cannot_send_even_with_a_valid_grant(self):
        import os
        with patch.dict(os.environ, WINTER_BUDGET_DB=""):
            self.assertEqual(self.begin()["state"],"waiting_budget")
        self.send.assert_not_called()
        self.assertFalse(desk.get(self.key)["macro_plans"])

    def test_zero_budget_collects_sources_but_only_authorized_research_can_create_a_plan(self):
        with patch.object(research.research_budget, "task_limit", return_value=0):
            self.assertEqual(self.begin()["state"], "waiting_budget")
        self.send.assert_not_called()
        self.assertFalse(desk.get(self.key)["macro_plans"])
        source, = macro_news.evidence(macro_worker.NEWS_DB, as_of=self.now)
        self.assertEqual(source["quote"], "Output for 2026-12-07 was unchanged.")
        self.now += timedelta(minutes=6)
        result = self.begin()
        self.assertEqual(result["state"], "plan_ready")
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(result["reports"][0]["evidence"][0]["id"], source["id"])
        self.assertFalse(desk.get(self.key)["journal"])

    def shift(self, day):
        self.now = self.now.replace(day=day,hour=14,minute=30)
        research._connections.clear()
        self.grant.return_value = None if day == 10 else ("gpt-6.2-sol","fixture-macro-credential")
        state = self.begin()
        self.assertEqual(state["state"], {8:"watching",10:"waiting_cloud"}.get(day, "plan_ready"))
        self.grant.return_value = None
        for minute in (31,32):
            self.now = self.now.replace(minute=minute)
            forward_monitor.run_once(strategy_kind="macro")
            forward_monitor.run_once(strategy_kind="macro")
        end = self.now.replace(hour=21, minute=0)
        while self.now < end:
            self.now = min(end, self.now+timedelta(minutes=4))
            paper.update(self.key)
        self.now = end+timedelta(minutes=15)
        forward_monitor.run_once(strategy_kind="macro")
        paper.update(self.key)
        return macro_review.snapshot(self.key)["latest"]

    def test_week_persistent_daily_reports_and_independent_grant(self):
        self.assertIsNone(research._connection())
        self.assertIsNotNone(research._connection(allow_background=True))
        for day in range(7,12):
            row = self.shift(day)
            self.assertEqual(row["outcome"], {8:"held",10:"blocked"}.get(day,"traded"))
            self.assertTrue(row["reconciled"])
            self.assertFalse(row["incidents"])
            self.assertEqual(row["fill_count"], 0 if day in (8,10) else 2)
        reports = macro_review.snapshot(self.key)["reports"]
        self.assertEqual(len(reports),5)
        self.assertIn("awaiting_winter_session",reports[1]["blocked_reasons"])
        self.assertIn("research_hold",reports[3]["decisions"])
        self.assertEqual(len(desk.get(self.key)["journal"]),6)
        self.assertEqual(self.send.call_count,7)

    def test_entry_pause_cancels_only_buys_and_does_not_disable_stop(self):
        self.begin()
        self.now += timedelta(minutes=1)
        row = paper.update(self.key)
        self.assertTrue(row["account"]["positions"])
        terms = dict(entry_limit=100., stop_loss=95., take_profit=110., weight_pct=10.,
                     expires_at=self.now+timedelta(hours=3), thesis="Synthetic", evidence=[{"id":"sample"}])
        paper.submit_plan(self.key, symbol="XLK",idea_id="pending", **terms)
        paper.submit_plan(self.key, symbol="TLT",idea_id="exit",side="sell", **(terms|{"entry_limit":120.}))
        row = paper.set_entry_pause(self.key,desk.get(self.key)["revision"],True)
        self.assertEqual([p["status"] for p in row["macro_plans"]],["open","cancelled","pending"])
        with self.assertRaises(ValueError):
            paper.submit_plan(self.key, symbol="GLD",idea_id="new",**terms)
        self.now += timedelta(minutes=1)
        self.bars.side_effect = lambda *args: ([dict(at=(self.now-timedelta(minutes=1)).isoformat(),open=90.,
                                               low=89.,high=92.,close=91.,volume=10000)],{})
        row = paper.update(self.key)
        self.assertEqual(row["journal"][-1]["reason"],"stop_loss")
        self.assertFalse(row["account"]["positions"])
        with self.assertRaises(ValueError):
            paper.set_entry_pause(self.key,row["revision"],False)
        fresh = paper.set_entry_pause(self.key,row["revision"],False,confirmed=True)
        self.assertFalse(fresh["entry_paused"])
        self.assertEqual(fresh["macro_plans"][1]["status"],"cancelled")
        with self.assertRaises(ValueError):
            paper.submit_plan(self.key, symbol="GLD",idea_id="new",entry_epoch="initial",**terms)

    def test_missing_bars_latch_hold_and_never_invent_stale_fill(self):
        self.begin()
        self.now += timedelta(minutes=1)
        paper.update(self.key)
        self.now += timedelta(minutes=12)
        self.bars.side_effect = lambda *args: ([dict(at=(self.now-timedelta(minutes=10)).isoformat(),
                                            open=70.,high=72.,low=69.,close=70.,volume=2000)],{})
        row = paper.update(self.key)
        self.assertTrue(row["entry_paused"])
        self.assertEqual(len(row["journal"]),1)
        self.assertIn("position_quote_gap",[n["reason"] for n in macro_review.snapshot(self.key)["incidents"]])
        self.now = self.now.replace(day=9,hour=14,minute=30)
        paper.update(self.key)
        self.assertEqual([i["outcome"] for i in macro_review.snapshot(self.key)["reports"]],["missed","degraded"])
        self.assertIsNone(macro_review.snapshot(self.key)["latest"]["nav"])

    def test_held_quote_failure_prevents_cross_symbol_entry_in_same_tick(self):
        self.begin()
        self.now += timedelta(minutes=1)
        self.assertIn("TLT",paper.update(self.key)["account"]["positions"])
        paper.submit_plan(self.key, symbol="GLD",idea_id="second",entry_limit=110.,stop_loss=95.,
                          take_profit=120.,weight_pct=10.,expires_at=self.now+timedelta(hours=2),
                          thesis="Second instrument",evidence=[{"id":"fixture"}])
        def missing(symbol,since,now):
            if symbol == "TLT":
                raise ValueError("missing held quote")
            return self.market(symbol,since,now)
        self.bars.side_effect = missing
        self.now += timedelta(minutes=1)
        with self.assertRaisesRegex(ValueError,"missing held quote"):
            paper.update(self.key)
        row = desk.get(self.key)
        self.assertEqual(row["entry_pause_reason"],"quote_error")
        self.assertNotIn("GLD",row["account"]["positions"])
        self.assertEqual(row["macro_plans"][-1]["status"],"cancelled")
        self.bars.side_effect = self.market
        self.assertFalse(paper.update(self.key)["account"]["positions"])

    def test_cash_drift_freezes_new_risk_and_duplicate_close_cannot_rewrite_report(self):
        paper.update(self.key)
        with desk._conn(True) as db:
            row = desk._read(db,self.key)
            row["account"]["cash"] += 1.
            paper._write(db,row)
        self.now = self.now.replace(hour=21, minute=15)
        row = paper.update(self.key)
        self.assertTrue(row["entry_paused"])
        daily = macro_review.snapshot(self.key)["latest"]
        self.assertEqual(daily["outcome"],"failed")
        self.assertIn("cash_fees_or_pnl",daily["issues"])
        with self.assertRaises(ValueError):
            paper.set_entry_pause(self.key,row["revision"],False,confirmed=True)
        paper.update(self.key)
        self.assertEqual(daily,macro_review.snapshot(self.key)["latest"])
        with desk._conn(True) as db:
            db.execute("UPDATE macro_daily SET outcome='traded'")
        with self.assertRaisesRegex(ValueError,"identity"):
            macro_review.snapshot(self.key)

    def test_expired_weekend_and_short_session_cannot_produce_new_plans(self):
        for at in ("2026-12-12T14:30:00+00:00","2026-12-24T17:59:30+00:00"):
            self.now = datetime.fromisoformat(at)
            with self.assertRaises(ValueError):
                paper.submit_plan(self.key,symbol="GLD",idea_id="closed",entry_limit=100.,stop_loss=95.,
                                  take_profit=110.,weight_pct=10.,expires_at=self.now+timedelta(hours=4),
                                  thesis="Weekend expiry",evidence=[{"id":"sample"}])
        self.assertFalse(desk.get(self.key)["macro_plans"])

    def test_background_only_on_forward_paper_and_revocation_between_stages(self):
        from winter_agents import macro_history_jobs as history
        self.stub(history, "PATH", new=desk._db().with_name("history.sqlite3"))
        at = "2025-01-10T16:00:00-05:00"
        event = dict(id="n-1",quote="Fixture",available_at=at,published_at=at,symbols=[])
        context = dict(as_of=at,evidence=[event],universe=macro_research_model.universe([event],{}),
                       paper_positions=dict(positions={},pending=[],open_theses=[]))
        self.grant.return_value = (history.MODEL,"fixture-only-credential")
        history.approve("history", "a"*64, 2, "daily")
        history.enqueue("history",at,"research",context)
        self.assertFalse(history._process())
        self.assertEqual(history.result("history",at,"research")["state"],"queued")
        self.grant.assert_not_called()
        self.send.assert_not_called()
        self.grant.return_value = None
        self.assertEqual(self.begin()["state"],"waiting_cloud")
        self.send.assert_not_called()
        self.grant.return_value = ("unknown-model","fixture-only-credential")
        self.assertEqual(self.begin()["state"],"waiting_cloud")
        self.send.assert_not_called()
        self.grant.return_value = (history.MODEL,"fixture-only-credential")
        def revoke_after_first_call(payload, credential):
            self.grant.return_value = None
            return self.response(payload, credential)
        self.send.side_effect = revoke_after_first_call
        self.assertEqual(self.begin()["state"],"waiting_cloud")
        self.assertEqual(self.send.call_count,1)
        self.assertFalse(desk.get(self.key)["macro_plans"])
        self.assertFalse(history._process())
        self.assertEqual(self.send.call_count,1)
        self.grant.return_value = (history.MODEL,"fixture-only-credential")
        self.assertEqual(self.begin()["state"],"plan_ready")
        self.assertEqual(self.send.call_count,2)

    def test_entry_control_and_review_panel(self):
        from streamlit.testing.v1 import AppTest
        self.shift(7)
        app = AppTest.from_string(
            "from winter_agents import macro_agent_ui as ui, vibe_paper_desk as desk\n"
            f"row=desk.get('{self.key}')\n"
            "ui._entry_control(row)\nui._daily_review(row['id'])", default_timeout=30)
        app.run()
        self.assertFalse(app.exception)
        app.button(key="macro_pause_entries_"+self.key).click().run()
        self.assertFalse(app.exception)
        self.assertTrue(macro_review.snapshot(self.key)["entry_paused"])
        self.assertTrue(app.button(key="macro_resume_entries_"+self.key).disabled)
        app.checkbox[0].check().run()
        app.button(key="macro_resume_entries_"+self.key).click().run()
        self.assertFalse(app.exception)
        self.assertFalse(macro_review.snapshot(self.key)["entry_paused"])
        self.assertEqual(len(app.dataframe),1)
