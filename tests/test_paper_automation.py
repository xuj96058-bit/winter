"""Offline integration of unattended research, the job journal and news paper execution."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from winter_agents import automation_book as book, automation_match as matcher
from winter_agents import automation_service as service, automation_signals as signals
from winter_agents import news_signal_replay as ledger, news_signal_auto as auto, news_signal_market as market
from winter_agents import background_mandate as consent, macro_research

if __package__:
    from . import test_news_signal_auto as fixtures
else:
    import test_news_signal_auto as fixtures


class PaperBridge(TestCase):
    def setUp(self):
        self.real_refresh = market.refresh_market
        self.real_calendar = market.proposal_session
        self.base = fixtures.AutoRunTests()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.enterContext(patch.object(ledger,"DB_PATH",self.base.path))
        self.enterContext(patch.object(book,"path",return_value=self.base.path.with_name("paper.db")))
        self.enterContext(patch.object(book,"now",side_effect=lambda:self.base.at))
        self.calendar = self.enterContext(patch.object(market,"proposal_session",
                                            return_value={"valid_before_expiry":True}))
        self.opening = self.base.at.replace(hour=14,minute=30)
        auto.set_enabled(True)

    def prepare(self):
        from types import SimpleNamespace
        from winter_agents import news_model_context
        book.configure_news(True,confirmed=True)
        # Exercise the original managed limits with an explicitly scoped provider.
        # The fixture already supplies a constrained risk verdict and synthetic route.
        provider = SimpleNamespace(MODEL_NAME="fixture", MODEL_SHA=None,
            route=lambda items: dict(self.base.model(items),provider_receipt={"fixture":True}))
        with news_model_context.using(provider):
            cycle = auto.tick()["last_cycle"]
        self.assertEqual(cycle["counts"]["intents"],1)
        return cycle["run_id"]

    def test_offline_fixed_ceiling_cannot_be_raised_to_fit_one_share(self):
        book.configure_news(True,confirmed=True)
        cycle = auto.tick()["last_cycle"]
        record, = ledger.get_run(cycle["run_id"])["records"]
        self.assertGreater(record["risk"]["entry_price"],book.current_news()["capital"] * .05)
        self.assertIsNone(record["intent"])
        self.assertEqual(record["risk"]["reason"],"zero_risk_capacity")
        self.assertIn("single_position",record["risk"]["limit_reasons"])

    def advance(self, minute, price):
        start = self.opening+minute*timedelta(minutes=1)
        self.base.at = start+timedelta(seconds=62)
        def quote(symbol, through, at):
            return [dict(at=book.iso(start),open=price,low=price,high=price,close=price,volume=1000)],{}
        self.assertEqual(matcher.advance(None,book.NEWS,market=quote),[])

    def restart_research(self):
        auto.set_enabled(False)
        self.base.at += timedelta(minutes=1)
        auto.set_enabled(True)

    def test_authorized_receipt_fills_once_then_protection_survives_revocation(self):
        self.prepare()
        signals.collect_news()
        signals.collect_news()
        order, = book.current_news()["pending"].values()
        self.assertEqual(order["symbol"],"COST")
        self.advance(0,order["entry_price"])
        self.advance(0,order["entry_price"])
        self.assertGreater(book.current_news()["positions"]["COST"],0)
        book.configure_news(False)
        self.assertIsNone(book.current_news())
        self.advance(1,order["stop_loss"]-1)
        with book.connection() as db:
            summary = book.reconcile(db,book.read(db,book.NEWS))
            self.assertEqual((summary["fills"],summary["positions"]),(2,{}))
            self.assertGreater(summary["fees"],0)
            self.assertLess(summary["cash"],20000)

    def test_interrupted_generation_never_activates(self):
        self.prepare()
        self.restart_research()
        signals.collect_news()
        self.assertFalse(book.current_news()["pending"])
        self.assertEqual(book.snapshot()["events"][0]["kind"],"stale_news_decision")

    def test_restarted_generation_cancels_already_queued_order(self):
        self.prepare()
        signals.collect_news()
        order, = book.current_news()["pending"].values()
        self.restart_research()
        self.advance(0,order["entry_price"])
        self.assertFalse(book.current_news()["pending"])
        self.assertFalse(book.current_news()["positions"])
        self.assertEqual(book.snapshot()["events"][0]["kind"],"revoked")

    def test_without_permission_no_historical_backfill(self):
        self.assertEqual(auto.tick()["last_cycle"]["counts"]["intents"],1)
        signals.collect_news()
        self.assertFalse(book.path().exists())
        book.configure_news(True,confirmed=True)
        signals.collect_news()
        self.assertFalse(book.current_news()["pending"])
        self.assertEqual(len(book.snapshot()["events"]),1)

    def test_unverified_calendar_rejected_once(self):
        self.prepare()
        self.calendar.return_value = None
        signals.collect_news()
        signals.collect_news()
        self.assertEqual([e["kind"] for e in book.snapshot()["events"]],["no_executable_session","opened"])

    def test_modified_snapshot_fails_closed(self):
        self.prepare()
        from contextlib import closing
        with closing(ledger._connect(self.base.path)) as db, db:
            db.execute("UPDATE replay_runs SET snapshot=json_set(snapshot,'$.capital',1000000)")
        with self.assertRaisesRegex(ValueError,"invalid_news_receipt"):
            signals.collect_news()
        self.assertFalse(book.current_news()["pending"])

    def observed_snapshot(self, at):
        if __package__:
            from .test_news_signal_market import DailyEquityMarketTests
        else:
            from test_news_signal_market import DailyEquityMarketTests
        fixture = DailyEquityMarketTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.calendar.side_effect = self.real_calendar
        auto.set_enabled(False)
        self.base.at = at
        self.opening = at.replace(hour=14,minute=30)
        self.base.event.update(published_at=(at-timedelta(hours=4)).isoformat(),
                               available_at=(at-timedelta(hours=1)).isoformat(),period="2026-11")
        self.real_refresh(now=at-timedelta(minutes=1))
        auto.set_enabled(True)
        book.configure_news(True,confirmed=True)
        return ledger.get_run(auto.tick()["last_cycle"]["run_id"])["records"][0]

    def test_verified_market_calendar_end_to_end(self):
        row = self.observed_snapshot(datetime(2026,12,4,13,tzinfo=timezone.utc))
        self.assertEqual(row["price_source"]["archive"],"daily_equity_snapshot")
        self.assertFalse(row["price_source"]["historical_reconstruction"])
        self.assertIsNotNone(row["intent"],row["risk"]["reason"])
        signals.collect_news()
        order, = book.current_news()["pending"].values()
        self.advance(0,order["entry_price"])
        self.assertGreater(book.current_news()["positions"]["COST"],0)

    def test_verified_weekend_expiry_has_no_order(self):
        row = self.observed_snapshot(datetime(2026,12,5,10,tzinfo=timezone.utc))
        self.assertEqual(row["risk"]["reason"],"no_executable_session")
        self.assertIsNone(row["intent"])
        signals.collect_news()
        self.assertFalse(book.current_news()["pending"])

    def test_news_registry_outage_still_allows_stop(self):
        self.prepare()
        signals.collect_news()
        order, = book.current_news()["pending"].values()
        self.advance(0,order["entry_price"])
        with book.connection(write=True) as db:
            b = book.read(db,book.NEWS)
            b["pending"]["second"] = dict(order,id="second")
            book.save(db,b)
        with patch.object(auto,"status",side_effect=OSError("offline")):
            self.advance(1,order["stop_loss"]-1)
        self.assertFalse(book.current_news()["positions"])
        self.assertFalse(book.current_news()["pending"])


class ControlPlane(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(book,"path",return_value=self.root/"book.sqlite3"))
        self.file = self.root/"consent.dat"
        self.enterContext(patch.object(consent,"_file",return_value=self.file))
        self.base = datetime(2026,11,6,tzinfo=timezone.utc)
        self.enterContext(patch.object(consent,"_now",side_effect=lambda:self.base))
        self.cap = self.enterContext(patch.object(consent.research_budget,"task_limit",return_value=1.))
        self.key = "synthetic-credential-for-test"
        self.model = sorted(macro_research.SUPPORTED_MODELS)[0]

    def test_respects_explicit_consent_and_limits(self):
        for hours,confirmed in ((24,False),(0,True),(721,True),(True,True)):
            with self.assertRaises(ValueError):
                consent.grant(self.model,self.key,hours,confirmed=confirmed)
        self.assertFalse(self.file.exists())

    @skipUnless(os.name=="nt","Windows user-scoped background consent")
    def test_expired_tab_real_envelope_paper_plan_only_once(self):
        if __package__:
            from .test_macro_unattended import MacroUnattended
        else:
            from test_macro_unattended import MacroUnattended
        macro = MacroUnattended()
        self.addCleanup(macro.doCleanups)
        original = consent.connection
        macro.setUp()
        macro.grant.side_effect = original
        self.base = macro.now
        self.enterContext(patch.object(macro_research,"monotonic",return_value=0.))
        consent.grant("gpt-6.2-sol",self.key,12,confirmed=True)
        macro_research.set_connection("tab","openai","gpt-6.2-sol","ephemeral-tab-only")
        with patch.object(macro_research,"monotonic",return_value=241.):
            self.base += timedelta(seconds=241)
            self.assertIsNone(macro_research._connection())
            self.assertEqual(macro.begin()["state"],"plan_ready")
            macro.begin()
            self.assertEqual(macro.send.call_count,2)
            self.assertTrue(all(c.args[1]==self.key for c in macro.send.call_args_list))
            consent.revoke()
            self.assertIsNone(macro_research._connection(allow_background=True))

    def test_health_keeps_unresolved_close_and_interrupted_job(self):
        from winter_agents import ops_supervisor_health
        issues = []
        with book.connection(write=True) as db:
            b = book.create(db,"test","version",20000.,self.base)
            b.update(halt="drawdown_limit",last_review="2026-11-06")
            book.log(db,b,"day:2026-11-06","missing_close",self.base)
            book.save(db,b)
            service._store(db,{"state":"interrupted","remaining":0})
            ops_supervisor_health._automation(db,self.base,lambda name,*args:issues.append(name))
        self.assertTrue({"quant_needs_review","paper_halted","paper_unverified_close"} <= set(issues))

    @skipUnless(os.name=="nt","Uses current Windows user's DPAPI")
    def test_real_envelope_expiry_tampering_and_revocation(self):
        self.enterContext(patch.object(macro_research,"_connections",{}))
        self.assertEqual(consent.grant(self.model,self.key,4,confirmed=True)["state"],"authorized")
        self.assertNotIn(self.key.encode(),self.file.read_bytes())
        self.assertNotIn(self.key,str(consent.status()))
        self.assertIsNone(macro_research._connection())
        self.assertEqual(macro_research._connection(allow_background=True),(self.model,self.key))
        self.cap.return_value = 2.
        self.assertEqual(consent.status()["state"],"budget_changed")
        self.assertIsNone(consent.connection())
        self.cap.return_value = 1.
        self.base += timedelta(hours=4)
        self.assertEqual(consent.status()["state"],"expired")
        self.assertIsNone(consent.connection())
        self.file.write_bytes(self.file.read_bytes()[:40])
        self.assertIsNone(consent.connection())
        consent.revoke()
        self.assertEqual(consent.status()["state"],"off")

    @skipUnless(os.name=="nt","Windows DPAPI")
    def test_until_revoked_is_explicit_encrypted_and_scoped(self):
        self.enterContext(patch.object(macro_research,"_connections",{}))
        for duration in (None,"",0,False,"permanent"):
            with self.assertRaises(ValueError):
                consent.grant(self.model,self.key,duration,confirmed=True)
        with self.assertRaises(ValueError):
            consent.grant(self.model,self.key,consent.UNTIL_REVOKED)
        old=consent.grant(self.model,self.key,2,confirmed=True)
        self.assertFalse(old["permanent"])
        for expected, approved in ((old,False),(dict(old,model="another"),True)):
            with self.assertRaises(ValueError):
                consent.extend_until_revoked(confirmed=approved,expected=expected)
        self.assertEqual(consent.status(),old)
        updated=consent.extend_until_revoked(confirmed=True,expected=old)
        self.assertEqual(updated,dict(old,permanent=True,until=None))
        self.assertNotIn(self.key,str(updated))
        self.assertNotIn(self.key.encode(),self.file.read_bytes())
        self.base+=timedelta(days=3650)
        self.assertEqual(consent.status(),updated)
        self.assertIsNone(macro_research._connection())
        self.assertEqual(macro_research._connection(allow_background=True),(self.model,self.key))
        with patch.object(consent.research_budget,"DAILY_LIMIT_USD",5.01):
            self.assertEqual(consent.status()["state"],"budget_changed")
            self.assertIsNone(consent.connection())
        with patch.object(consent,"_identity",return_value="different installation"):
            self.assertIsNone(consent.connection())
        self.cap.return_value=1.1
        self.assertIsNone(consent.connection())
        self.cap.return_value=1.
        consent.revoke()
        self.assertIsNone(macro_research._connection(allow_background=True))
        with self.assertRaises(ValueError):
            consent.extend_until_revoked(confirmed=True,expected=updated)

    @skipUnless(os.name=="nt","Windows DPAPI")
    def test_expired_or_malformed_limited_consent_never_becomes_permanent(self):
        import json
        previous=consent.grant(self.model,self.key,1,confirmed=True)
        self.base+=timedelta(hours=2)
        self.assertEqual(consent.status()["state"],"expired")
        with self.assertRaises(ValueError):
            consent.extend_until_revoked(confirmed=True,expected=previous)
        doc=json.loads(consent._crypt(self.file.read_bytes(),False))
        doc["until"]=None
        self.file.write_bytes(consent._crypt(json.dumps(doc).encode(),True))
        self.assertEqual(consent.status()["state"],"unavailable")
        self.assertIsNone(consent.connection())

    @skipUnless(os.name=="nt","Windows DPAPI")
    def test_permanent_macro_calls_obey_shared_daily_budget_and_midnight(self):
        from early_winter.workbench import chat
        from winter_agents import macro_research_model
        b=consent.research_budget
        path=self.root/"budget.sqlite3"
        self.enterContext(patch.dict(os.environ,WINTER_BUDGET_DB=str(path)))
        self.enterContext(patch.object(b,"_utc_now",side_effect=lambda now=None: now or self.base))
        self.base=self.base.replace(hour=15,minute=58)
        view=consent.grant(self.model,self.key,consent.UNTIL_REVOKED,confirmed=True)
        for i,amount in enumerate((3.,2.)):
            res=b.reserve_paid_call(path,job_id=str(i),stage="other",requested_usd=amount,job_limit_usd=3.)
            b.mark_call_in_flight(path,res["reservation_id"])
            b.settle_paid_call(path,res["reservation_id"],actual_usd=amount)
        payload=dict(model=self.model,input="example",max_output_tokens=100,
                     tool_choice={"name":"submit_macro_research"})
        with patch.object(chat,"_send_json",side_effect=TimeoutError("no network")) as transport:
            with self.assertRaises(chat.ChatError) as problem:
                macro_research_model.send(payload,self.key)
            self.assertTrue(problem.exception.budget_blocked)
            transport.assert_not_called()
            self.base+=timedelta(minutes=3)
            self.assertEqual(consent.status(),view)
            with self.assertRaises(TimeoutError):
                macro_research_model.send(payload,self.key)
            transport.assert_called_once()

    @skipUnless(os.name=="nt","Windows DPAPI")
    def test_admin_offers_conversion_and_revocation_without_tab_key(self):
        from streamlit.testing.v1 import AppTest
        self.enterContext(patch("early_winter.workbench.settings.connection_values",
                                 return_value=("openai","","",False,False)))
        old=consent.grant(self.model,self.key,1,confirmed=True)
        page=AppTest.from_string("from winter_agents.automation_ui import _cloud\n_cloud()").run()
        self.assertEqual(consent.status(),old)
        page.button(key="auto-cloud-permanent").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertTrue(consent.status()["permanent"])
        page.button(key="auto-cloud-off").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertEqual(consent.status()["state"],"off")

    def test_research_budgeted_local_rounds_and_interruption(self):
        with patch("winter_agents.quant_desk.cycle",return_value={"complete":False}) as cycle:
            for mode,n in (("cloud",1),("rules",21),("local",-1)):
                self.assertRaises(ValueError,service.schedule_quant,mode,n)
            service._quant()
            cycle.assert_not_called()
            service.schedule_quant("rules",2)
            self.assertRaises(ValueError,service.schedule_quant,"rules",1)
            service._quant()
            self.assertEqual(book.snapshot()["jobs"]["quant"]["remaining"],1)
            with book.connection(write=True) as db:
                job = service._job(db)
                job["lease"] = book.iso(book.now()-timedelta(seconds=1))
                service._store(db,job)
            self.assertEqual(service._quant(),["interrupted"])
            self.assertEqual(book.snapshot()["jobs"]["quant"]["remaining"],0)
            cycle.assert_called_once_with(mode="rules")

    def test_five_admin_views_are_read_only_on_open(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import automation_ui as ui
        self.enterContext(patch.object(ui,"storage_root",return_value=self.root))
        self.enterContext(patch.object(ui.research_budget,"_file",return_value=self.root/"budget.sqlite3"))
        self.enterContext(patch("early_winter.workbench.settings.connection_values",
                                return_value=("openai","","",False,False)))
        self.enterContext(patch.object(ui.desk,"realtime_records",return_value=[]))
        app=AppTest.from_string("from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()",default_timeout=30)
        app.session_state["sim_unattended_control"]=True
        app.run()
        self.assertFalse(app.exception or app.error)
        for section in ("cloud","agents","strategy","ledger","status"):
            app.segmented_control(key="auto-section").set_value(section).run()
            self.assertFalse(app.exception or app.error,(section,app.exception,app.error))
        self.assertFalse(self.file.exists())
        self.assertFalse(book.path().exists())
