"""Paper-only desk exchanges. Tests use local synthetic quotes, a fake clock and an empty temp DB."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import a1, vibe_paper_book as book, vibe_paper_desk as desk
from winter_agents import vibe_paper_quotes as quotes, vibe_paper_risk as risk


FRI, MON, TUE = "2026-12-04", "2026-12-07", "2026-12-08"


class DeskPaperOnly(TestCase):
    def setUp(self):
        self.td=TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.report="VF-"+"3"*64
        self.spec=dict(version=risk.VERSION,mode="local_paper_only",report_id=self.report,
                       comparison_id="QC-"+"4"*64,factor_id="alpha101_101",factor_sha256="b"*64,
                       vibe_version="0.1.20",qlib_version="0.9.7",direction="strongest",
                       rule=dict(lookback=20,top_k=3,direction="strongest",rebalance="weekly"),
                       top_k=3,rebalance="weekly",as_of="2026-12-01",universe=list(book.SYMBOLS),
                       capital=100000.,commission_bps=0.,slippage_bps=0.,execution="next_session_open",
                       weighting="equal_weight_fractional",allow_short=False,allow_leverage=False,
                       tie_break="ticker_ascending",dividend_policy="prior_close_receivable_unspent",
                       start="2026-11-16",end="2026-11-23",source_sha256={s:"b"*64 for s in book.SYMBOLS},
                       fields=["close"],warmup=2)
        self.spec["id"]="PS-"+a1._digest(self.spec)
        self.close_overrides={}
        self.time(FRI,22)
        self.mock(a1,"PRIVATE",new=Path(self.td.name))
        self.mock(desk,"_db",return_value=Path(self.td.name)/"desk.sqlite3")
        self.mock(desk,"_now",side_effect=lambda:self.at)
        self.mock(risk,"candidate",return_value=self.spec)
        self.mock(risk,"assess",side_effect=self.review_response)
        self.mock(quotes,"fetch",side_effect=self.snap)
        self.mock(quotes,"panel",wraps=quotes.panel)
        self.rank=self.mock(risk,"rank_forward",side_effect=self.signals)

    def mock(self,item,key,**kwargs):
        p=patch.object(item,key,**kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def time(self,day,hour,minute=0):
        self.at=datetime.fromisoformat(day).replace(hour=hour,minute=minute,tzinfo=timezone.utc)

    def review_response(self,spec,limits=None):
        assert spec==self.spec
        obj=dict(status="passed",candidate_id=spec["id"],mode="local_paper_only",policy=risk.POLICY,
                 limits={**risk.DEFAULT_LIMITS,**(limits or {})},checks=[],warnings=[],sessions=6,
                 signal_sha256="9"*64)
        obj["evidence_sha256"]=a1._digest(obj)
        return obj

    def snap(self,spec,last):
        assert spec==self.spec
        d=date(2026,10,1)
        out={}
        while d.isoformat()<=last:
            if quotes.session(d):
                day=d.isoformat()
                out[day]={}
                for s in book.SYMBOLS:
                    c=self.close_overrides.get((day,s),100.)
                    out[day][s]=dict(open=100.,close=c,low=min(c,100.),high=max(c,100.),
                                     volume=100000.,dividend=0.)
            d+=timedelta(days=1)
        return dict(days=sorted(out),bars=out,splits={})

    def signals(self,spec,panel,day):
        self.assertEqual(list(panel["close"].index.strftime("%Y-%m-%d"))[-1],day)
        ranking=[dict(symbol=s,score=float(i)) for i,s in enumerate(reversed(book.SYMBOLS))]
        ranking.reverse()
        return dict(signal_date=day,ranking=ranking,selected=list(book.SYMBOLS[:3]))

    def open_account(self):
        rec=desk.propose(self.report)
        rec=desk.review(rec["id"],dict(risk.DEFAULT_LIMITS),rec["revision"])
        self.assertEqual(rec["state"],"passed")
        return desk.authorize(rec["id"],"forward_paper",rec["revision"],confirmed=True)

    def update(self,rec):
        return desk.forward_update(rec["id"],rec["revision"])

    def pending(self, *, approve=True):
        rec=self.open_account()
        if not rec.get("pending"):
            rec=self.update(rec)
        self.assertTrue(rec.get("pending"))
        self.assertEqual(rec["account"]["trade_count"],0)
        if approve:
            for order in rec["pending"]["orders"]:
                rec=desk.confirm_order(rec["id"],rec["revision"],order["id"],confirmed=True)
        return rec

    def test_native_ndxbots_assignment_is_idempotent_and_independent_of_vibe(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as workers:
            created = list(workers.map(desk.create_ndxbots_agent, ["趨勢交易員eren"] * 2))
        self.assertEqual(created[0]["id"], created[1]["id"])
        native = desk.get(created[0]["id"])
        self.assertEqual(native["candidate"]["universe_id"], "nasdaq100_sp500")
        self.assertEqual(native["candidate"]["execution"], "next_intraday")
        self.assertEqual(native["candidate"]["execution_timing"], "T+1")
        self.assertEqual(native["state"], "configured")
        self.assertIsNone(native["review"])
        self.assertIsNone(native["account"])
        self.assertIsNone(native["report_id"])
        self.assertEqual(native["journal"], [])
        self.assertEqual(desk.records(), [])
        row, = desk.realtime_records()
        self.assertEqual(row["agent_name"], "趨勢交易員eren")
        self.assertEqual(row["strategy_kind"], "ndxbots")
        key, revision = native["id"], native["revision"]
        for action in (lambda: desk.review(key, {}, revision),
                       lambda: desk.authorize(key, "forward_paper", revision, confirmed=True),
                       lambda: desk.set_risk_supervision(key, revision, False),
                       lambda: desk.forward_update(key, revision),
                       lambda: desk.confirm_order(key, revision, "test", confirmed=True)):
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(desk.get(key), native)
        risk.assess.assert_not_called()
        quotes.fetch.assert_not_called()

        vibe = desk.prepare_realtime(self.report, risk_supervision=False, name="Vibe")
        self.assertEqual([item["id"] for item in desk.records()], [vibe["id"]])
        with self.assertRaises(ValueError):
            desk.name_agent(key, revision, "Vibe")
        named = desk.name_agent(key, revision, "Eren")
        self.assertEqual(desk.create_ndxbots_agent()["revision"], named["revision"])
        self.assertEqual(next(r for r in desk.realtime_records() if r["id"] == key)["agent_name"], "Eren")
        desk.delete_realtime_agent(key, named["revision"])
        self.assertEqual([r["id"] for r in desk.realtime_records()], [vibe["id"]])
        with self.assertRaises(ValueError):
            desk.create_ndxbots_agent("Vibe")
        self.assertEqual([r["id"] for r in desk.realtime_records()], [vibe["id"]])
        recreated = desk.create_ndxbots_agent()
        self.assertNotEqual(recreated["id"], key)
        self.assertEqual(recreated["agent_id"], native["agent_id"])
        self.assertIsNone(recreated["account"])

    def test_no_order_without_individual_preopen_consent(self):
        r = self.pending(approve=False)
        previews = r["pending"]["orders"]
        self.assertEqual(len(previews), 3)
        with self.assertRaises(ValueError):
            desk.confirm_order(r["id"], r["revision"], previews[0]["id"])
        r = desk.confirm_order(r["id"], r["revision"], previews[0]["id"], confirmed=True)
        with self.assertRaises(ValueError):
            desk.confirm_order(r["id"], r["revision"], previews[0]["id"], confirmed=True)
        self.time(MON,22)
        with self.assertRaises(ValueError):
            desk.confirm_order(r["id"], r["revision"], previews[1]["id"], confirmed=True)
        final = self.update(r)
        fills = final["journal"][-1]["fills"]
        self.assertEqual(len(fills), 1)
        self.assertEqual((fills[0]["order_id"], fills[0]["shares"]), (previews[0]["id"], previews[0]["shares"]))
        self.assertEqual([o["outcome"] for o in final["journal"][-1]["order_previews"]],
                         ["filled", "unconfirmed", "unconfirmed"])

    def test_unsupervised_forward_uses_strategy_and_order_consent_without_risk_review(self):
        self.mock(desk, "forward_risk_notice", side_effect=AssertionError("unexpected department lookup"))
        risk.assess.side_effect = AssertionError("unexpected risk review")
        rec = desk.prepare_realtime(self.report, risk_supervision=False)
        key = rec["id"]
        self.assertIsNone(rec["review"])
        self.assertFalse(desk.prepare_realtime(self.report)["risk_supervision"])
        with self.assertRaises(ValueError):
            desk.authorize(key, "historical_replay", rec["revision"], confirmed=True)
        with self.assertRaises(ValueError):
            desk.authorize(key, "forward_paper", rec["revision"])
        rec = desk.authorize(key, "forward_paper", rec["revision"], confirmed=True)
        rec = self.update(rec)
        order, *others = rec["pending"]["orders"]
        rec = desk.confirm_order(key, rec["revision"], order["id"], confirmed=True)
        self.close_overrides[(MON, order["symbol"])] = 20.
        self.time(MON, 22)
        rec = self.update(rec)
        self.assertGreater(rec["account"]["drawdown_pct"], risk.DEFAULT_LIMITS["max_drawdown_pct"])
        self.assertEqual(rec["state"], "active")
        self.assertEqual(rec["account"]["trade_count"], 1)
        self.assertEqual([o["outcome"] for o in rec["journal"][-1]["order_previews"]],
                         ["filled", *["unconfirmed" for _ in others]])
        risk.candidate.return_value = dict(self.spec, factor_id="other")
        with self.assertRaisesRegex(ValueError, "version mismatch"):
            self.update(rec)

    def test_concurrent_supervised_assignment_returns_one_reviewed_account(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        both_reviewing = Barrier(2)
        def review_together(spec, limits):
            both_reviewing.wait(timeout=5)
            return self.review_response(spec, limits)
        risk.assess.side_effect = review_together
        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = pool.map(desk.prepare_realtime, [self.report, self.report])
        self.assertEqual(left, right)
        self.assertEqual(left["state"], "passed")
        self.assertEqual([row["id"] for row in desk.realtime_records()], [left["id"]])

    def test_blocked_account_can_choose_independent_test_and_reenable_review(self):
        blocked = self.review_response(self.spec)
        blocked.update(status="blocked", checks=[{"ok": False}])
        risk.assess.side_effect = lambda *_: blocked
        rec = desk.prepare_realtime(self.report)
        self.assertEqual(rec["state"], "blocked")
        key = rec["id"]
        original = rec["revision"]
        rec = desk.set_risk_supervision(key, original, False)
        self.assertEqual(rec["review"], blocked)
        with self.assertRaisesRegex(ValueError, "Stale revision"):
            desk.set_risk_supervision(key, original, True)
        with self.assertRaisesRegex(ValueError, "Enable risk supervision"):
            desk.review(key, None, rec["revision"])
        with patch.object(desk, "forward_risk_notice", return_value="Long-history veto"):
            rec = desk.authorize(key, "forward_paper", rec["revision"], confirmed=True)
            held = desk.set_risk_supervision(key, rec["revision"], True)
            self.assertTrue(held["risk_supervision"])
            self.assertEqual(held["state"], "paused")
            self.assertIn("failed its risk review", held["supervision_block_reason"])
            self.assertEqual(held["account"], rec["account"])
            independent = desk.set_risk_supervision(key, held["revision"], False)
            rec = desk.resume(key, independent["revision"], confirmed=True)
            risk.assess.side_effect = self.review_response
            held = desk.set_risk_supervision(key, rec["revision"], True)
            self.assertEqual(held["supervision_block_reason"], "Long-history veto")
            with self.assertRaisesRegex(ValueError, "Long-history veto"):
                desk.resume(key, held["revision"], confirmed=True)
        supervised = desk.set_risk_supervision(key, held["revision"], True)
        self.assertTrue(desk.has_recorded_approval(supervised))
        self.assertTrue(supervised["risk_supervision"])
        self.assertFalse(supervised["safety_lock"])
        self.assertEqual(supervised["state"], "paused")
        self.assertEqual(supervised["account"], rec["account"])

    def test_reenabling_checks_current_drawdown_even_with_a_passing_backtest(self):
        rec = self.pending()
        key = rec["id"]
        rec = desk.set_risk_supervision(key, rec["revision"], False)
        for symbol in book.SYMBOLS[:3]:
            self.close_overrides[(MON, symbol)] = 65.
        self.time(MON, 22)
        marked = self.update(rec)
        self.assertEqual(marked["state"], "active")
        self.assertGreater(marked["account"]["drawdown_pct"], 30)
        held = desk.set_risk_supervision(key, marked["revision"], True)
        self.assertTrue(desk.has_recorded_approval(held))
        self.assertEqual(held["state"], "paused")
        self.assertIn("current account drawdown", held["supervision_block_reason"])
        self.assertEqual(held["account"], marked["account"])

    def test_enabling_with_long_veto_cancels_preopen_orders(self):
        rec = self.pending()
        key = rec["id"]
        rec = desk.set_risk_supervision(key, rec["revision"], False)
        self.time(MON, 14, 29)
        with patch.object(desk, "forward_risk_notice", return_value="10 percent long-history veto"):
            held = desk.set_risk_supervision(key, rec["revision"], True)
        self.assertEqual(held["state"], "paused")
        self.assertIsNone(held["pending"])
        self.assertEqual(held["account"]["trade_count"], 0)
        self.assertIn("long-history", held["supervision_block_reason"])

    def test_enabling_after_open_settles_approved_orders_once_and_honours_requested_stop(self):
        rec = self.pending(approve=False)
        key = rec["id"]
        first, *_ = rec["pending"]["orders"]
        rec = desk.confirm_order(key, rec["revision"], first["id"], confirmed=True)
        rec = desk.set_risk_supervision(key, rec["revision"], False)
        self.time(MON, 14, 31)
        with patch.object(desk, "forward_risk_notice", return_value="10 percent long-history veto"):
            winding = desk.set_risk_supervision(key, rec["revision"], True)
        self.assertTrue(winding["risk_supervision"])
        self.assertEqual((winding["state"], winding["end_after_fill"]), ("active", "paused"))
        self.assertEqual(winding["pending"], rec["pending"])
        requested = desk.stop(key, winding["revision"], confirmed=True)
        self.time("2026-12-11", 22)
        rank_count = self.rank.call_count
        stopped = self.update(requested)
        self.assertEqual(self.rank.call_count, rank_count)
        self.assertTrue(stopped["safety_lock"])
        self.assertEqual(stopped["state"], "stopped")
        self.assertIsNone(stopped["pending"])
        self.assertEqual(stopped["account"]["trade_count"], 1)
        self.assertEqual(stopped["journal"][-1]["fills"][0]["order_id"], first["id"])
        with self.assertRaisesRegex(ValueError, "long-history"):
            desk.resume(key, stopped["revision"], confirmed=True)
        independent = desk.set_risk_supervision(key, stopped["revision"], False)
        restarted = desk.resume(key, independent["revision"], confirmed=True)
        self.assertEqual(restarted["account"], stopped["account"])

    def test_disable_policy_recovers_held_forward_account_but_keeps_data_integrity_holds(self):
        rec = self.pending()
        for symbol in book.SYMBOLS[:3]:
            self.close_overrides[(MON, symbol)] = 60.
        self.time(MON, 22)
        halted = self.update(rec)
        self.assertEqual((halted["state"], halted["lock_kind"]), ("paused", "risk_policy"))
        disabled = desk.set_risk_supervision(rec["id"], halted["revision"], False)
        self.assertFalse(disabled["safety_lock"])
        resumed = desk.resume(rec["id"], disabled["revision"], confirmed=True)
        self.assertEqual(resumed["account"], halted["account"])
        self.close_overrides[(MON, book.SYMBOLS[0])] = 61.
        self.time(TUE, 22)
        mismatch = self.update(resumed)
        self.assertEqual((mismatch["state"], mismatch["lock_kind"]), ("paused", "data_integrity"))
        enabled = desk.set_risk_supervision(rec["id"], mismatch["revision"], True)
        disabled = desk.set_risk_supervision(rec["id"], enabled["revision"], False)
        self.assertTrue(disabled["safety_lock"])
        with self.assertRaisesRegex(ValueError, "hold"):
            desk.resume(rec["id"], disabled["revision"], confirmed=True)

    def test_named_agent_is_shared_by_reopened_ledgers_but_never_another_strategy(self):
        original = self.open_account()
        agent = original["agent_id"]
        named = desk.name_agent(original["id"], original["revision"], "Weekly runner")
        with self.assertRaises(ValueError):
            desk.name_agent(original["id"], original["revision"], "Stale change")
        sealed = self.update(named)
        self.assertTrue(all(order["agent_id"] == agent and order["version"] == self.spec["id"]
                            for order in sealed["pending"]["orders"]))
        desk.stop(sealed["id"], sealed["revision"], confirmed=True)
        fresh = desk.propose(self.report)
        self.assertNotEqual(fresh["id"], original["id"])
        self.assertEqual(fresh["agent_id"], agent)
        self.assertEqual([r["agent_name"] for r in desk.records()], ["Weekly runner"] * 2)

        self.report = "VF-" + "8"*64
        self.spec = dict(self.spec, report_id=self.report, id="PS-" + "8"*64)
        risk.candidate.return_value = self.spec
        other = desk.propose(self.report)
        self.assertNotEqual(other["agent_id"], agent)
        with self.assertRaisesRegex(ValueError, "another strategy"):
            desk.name_agent(other["id"], other["revision"], "WEEKLY RUNNER")
        self.assertEqual(desk.get(other["id"])["revision"], other["revision"])

    def test_older_ledger_derives_its_agent_and_cross_strategy_mismatch_is_rejected(self):
        current = self.open_account()
        agent = current.pop("agent_id")
        with desk._conn(True) as db:
            db.execute("UPDATE desks SET body=?, digest=? WHERE id=?", (*desk._pack(current), current["id"]))
        self.assertEqual(desk.records()[0]["agent_id"], agent)
        self.assertEqual(desk.pause(current["id"], current["revision"])["agent_id"], agent)
        corrupt = dict(desk.get(current["id"]), agent_id="EA-other")
        with desk._conn(True) as db:
            db.execute("UPDATE desks SET body=?, digest=? WHERE id=?", (*desk._pack(corrupt), current["id"]))
        with self.assertRaisesRegex(ValueError, "does not match"):
            desk.resume(corrupt["id"], corrupt["revision"], confirmed=True)

    def test_legacy_pending_and_approved_orders_keep_their_original_confirmation_ids(self):
        rec = self.pending(approve=False)
        rec.pop("agent_id")
        orders = rec["pending"]["orders"]
        for order in orders:
            order.pop("agent_id")
            order["id"] = desk._hash({k: v for k, v in order.items() if k not in ("id", "approved_at")})
        orders[0]["approved_at"] = self.at.isoformat()
        with desk._conn(True) as db:
            db.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*desk._pack(rec), rec["id"]))
        rec = desk.confirm_order(rec["id"], rec["revision"], orders[1]["id"], confirmed=True)
        self.time(MON,22)
        settled = self.update(rec)
        journal = settled["journal"][-1]
        self.assertEqual({r["order_id"] for r in journal["fills"]}, {orders[0]["id"], orders[1]["id"]})
        self.assertEqual(journal["order_previews"][2]["outcome"], "unconfirmed")

    def test_order_bound_to_another_account_version_or_agent_cannot_be_confirmed_or_settled(self):
        rec = self.pending(approve=False)
        order = rec["pending"]["orders"][0]
        for field in ("account", "version", "agent_id"):
            with self.subTest(field=field):
                previous = dict(order)
                order[field] = "another"
                order["id"] = desk._hash({k: v for k, v in order.items() if k not in ("id", "approved_at")})
                with desk._conn(True) as db:
                    db.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*desk._pack(rec), rec["id"]))
                with self.assertRaisesRegex(ValueError, "does not match"):
                    desk.confirm_order(rec["id"], rec["revision"], order["id"], confirmed=True)
                order["approved_at"] = self.at.isoformat()
                with desk._conn(True) as db:
                    db.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*desk._pack(rec), rec["id"]))
                with self.assertRaisesRegex(ValueError, "does not match"):
                    self.update(rec)
                self.assertEqual(desk.get(rec["id"])["account"]["trade_count"], 0)
                order.update(previous)

    def test_department_start_pause_resume_and_assignment_use_the_same_ledger(self):
        from streamlit.testing.v1 import AppTest
        self.mock(desk.vibe_reports, "history", return_value=[dict(id=self.report, factor_id=self.spec["factor_id"],
                                                                  start=self.spec["start"], end=self.spec["end"])])
        script = "from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()"
        app = AppTest.from_string(script, default_timeout=30)
        app.session_state["lang"] = "English"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(desk.records(), [])
        self.assertEqual(app.segmented_control(key="sim_venue").options, ["Real-time testing", "Futu"])
        self.assertFalse(app.selectbox)
        self.assertTrue(app.button(key="sim_delete_agent").disabled)
        app.button(key="sim_add_agent").click().run()
        self.assertEqual(app.selectbox(key="sim_assignment_report").value, self.report)
        app.button(key="sim_create_agent").click().run()
        self.assertFalse(app.exception)
        key = desk.records()[0]["id"]
        self.assertEqual(desk.get(key)["state"], "passed")
        [label] = app.selectbox(key="sim_agent").options
        self.assertIn(desk.realtime_records()[0]["agent_name"], label)
        self.assertIn("Not started", label)
        self.assertTrue(any(key in line.value for line in app.text))
        self.assertFalse(app.radio)
        start = "sim_department_vp_authorize"
        self.assertTrue(app.button(key=start).disabled)
        self.assertTrue(app.button(key="vp_pause").disabled)
        next(c for c in app.checkbox if "I authorize this strategy" in c.label).check().run()
        app.button(key=start).click().run()
        self.assertFalse(app.exception)
        opened = desk.get(key)
        self.assertEqual((opened["state"], opened["account"]["trade_count"], opened["pending"]), ("active", 0, None))
        self.assertTrue(app.button(key=start).disabled)
        self.assertFalse(app.button(key="vp_pause").disabled)
        app.button(key="vp_pause").click().run()
        self.assertEqual(desk.get(key)["state"], "paused")
        self.assertTrue(app.button(key="vp_resume").disabled)
        next(c for c in app.checkbox if "I confirm resuming" in c.label).check().run()
        app.button(key="vp_resume").click().run()
        self.assertEqual(desk.get(key)["state"], "active")
        self.assertEqual(desk.get(key)["agent_id"], opened["agent_id"])
        self.assertFalse(app.exception)

    def test_department_switch_updates_both_statuses_and_only_the_selected_native_account(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import ndxbots_paper_desk as native

        configured = desk.create_ndxbots_agent("Trend tester")
        key = configured["id"]
        opened = native.start(key, configured["revision"], confirmed=True)
        other = desk.prepare_realtime(self.report, name="Factor tester", risk_supervision=False)
        worker = dict(online=True, delayed=False, account_id=None, error=None, checked_at=self.at.isoformat())
        self.enterContext(patch("winter_agents.execution_status_ui.worker_status", return_value={"ndxbots": worker}))
        script = "from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()"
        app = AppTest.from_string(script, default_timeout=30)
        app.session_state["lang"] = "English"
        app.session_state["vp_target_candidate"] = key
        app.run()

        def option(name):
            return next(label for label in app.selectbox(key="sim_agent").options if name in label)

        switch = "sim_run_" + key
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="sim_agent").value, opened["agent_id"])
        self.assertTrue(app.toggle(key=switch).value)
        before = option("Trend tester")
        self.assertIn("Waiting for next check", before)
        self.assertTrue(any("Waiting for next check" in row.value for row in app.markdown))
        other_label = option("Factor tester")
        worker["account_id"] = key
        app.run()
        self.assertIn("Updating market data", option("Trend tester"))
        self.assertTrue(any("Updating market data" in row.value for row in app.markdown))
        worker["account_id"] = None
        app.toggle(key=switch).set_value(False).run()
        self.assertFalse(app.exception)
        self.assertEqual(desk.get(key)["state"], "paused")
        self.assertFalse(app.toggle(key=switch).value)
        self.assertEqual(app.selectbox(key="sim_agent").value, opened["agent_id"])
        self.assertNotEqual(before, option("Trend tester"))
        self.assertIn("paused", option("Trend tester").lower())
        self.assertTrue(any("paused" in row.value.lower() for row in app.markdown))
        self.assertEqual(option("Factor tester"), other_label)

        app.toggle(key=switch).set_value(True).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.toggle(key=switch).value)
        self.assertEqual(option("Trend tester"), before)
        self.assertEqual(app.selectbox(key="sim_agent").value, opened["agent_id"])
        current = desk.get(key)
        self.assertEqual(current["state"], "active")
        self.assertEqual(current["account"], opened["account"])
        self.assertEqual(current["journal"], [])
        self.assertEqual(desk.get(other["id"]), other)

    def test_native_switch_requires_confirmation_to_open_first_account(self):
        from streamlit.testing.v1 import AppTest

        configured = desk.create_ndxbots_agent("Trend tester")
        key = configured["id"]
        switch = "sim_run_" + key
        script = "from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()"
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.toggle(key=switch).value)
        app.toggle(key=switch).set_value(True).run()
        self.assertIsNone(desk.get(key)["account"])
        app.button(key="sim_switch_cancel").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(desk.get(key), configured)
        self.assertFalse(app.toggle(key=switch).value)
        app.toggle(key=switch).set_value(True).run()
        app.button(key="sim_switch_start").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.toggle(key=switch).value)
        opened = desk.get(key)
        self.assertEqual(opened["state"], "active")
        self.assertEqual(opened["account"]["positions"], {})
        self.assertEqual(opened["journal"], [])

    def test_department_add_cancel_delete_and_recreate_agent(self):
        from streamlit.testing.v1 import AppTest

        self.mock(desk.vibe_reports, "history", return_value=[dict(id=self.report, factor_id=self.spec["factor_id"],
                                                                  start=self.spec["start"], end=self.spec["end"])])
        app = AppTest.from_string("from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()").run()
        self.assertEqual(app.button(key="sim_add_agent").label, "新增執行 Agent")
        self.assertEqual(app.button(key="sim_delete_agent").label, "刪除執行 Agent")
        self.assertTrue(app.button(key="sim_delete_agent").disabled)
        self.assertFalse(app.selectbox)
        app.button(key="sim_add_agent").click().run()
        app.button(key="sim_cancel_add_agent").click().run()
        self.assertEqual(desk.realtime_records(), [])
        self.assertFalse(app.selectbox)
        app.button(key="sim_add_agent").click().run()
        app.toggle(key="sim_new_risk").set_value(False)
        app.text_input(key="sim_new_agent_name").set_value("獨立測試")
        app.button(key="sim_create_agent").click().run()
        created, = desk.realtime_records()
        self.assertFalse(created["risk_supervision"])
        key = created["id"]
        self.assertTrue(any("獨立測試" in name for name in app.selectbox(key="sim_agent").options))
        self.assertFalse(any(s.key == "sim_assignment_report" for s in app.selectbox))
        app.button(key="sim_delete_agent").click().run()
        self.assertTrue(any(key in entry.value for entry in app.caption))
        app.button(key="sim_cancel_delete_agent").click().run()
        self.assertEqual(desk.realtime_records(), [created])
        app.button(key="sim_delete_agent").click().run()
        desk.name_agent(key, created["revision"], "更新後的名稱")
        app.button(key="sim_confirm_delete_" + key).click().run()
        self.assertTrue(any(key in line.value for line in app.error))
        self.assertEqual(len(desk.realtime_records()), 1)
        app.button(key="sim_confirm_delete_" + key).click().run()
        self.assertEqual(desk.realtime_records(), [])
        self.assertTrue(app.button(key="sim_delete_agent").disabled)
        self.assertFalse(app.selectbox)
        app.button(key="sim_add_agent").click().run()
        self.assertEqual(app.selectbox(key="sim_assignment_report").value, self.report)
        app.text_input(key="sim_new_agent_name").set_value("獨立測試")
        app.button(key="sim_create_agent").click().run()
        replacement, = desk.realtime_records()
        self.assertNotEqual(replacement["id"], key)
        self.assertEqual(replacement["agent_name"], "獨立測試")
        self.assertFalse(app.exception)

    def test_department_empty_strategy_options_open_library_and_factor_research(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import strategy_library

        row = dict(id=self.report, factor_id=self.spec["factor_id"], start=self.spec["start"], end=self.spec["end"])
        self.mock(desk.vibe_reports, "history", return_value=[row])
        strategy_library.set_available("strategy", self.report, False)
        self.mock(desk.vibe_reports, "load", return_value={"factor": {"metrics": {"return_pct": 0, "max_drawdown_pct": 0}}})
        meta = {"id": row["factor_id"]}
        for target, value in [
            ("winter_agents.vibe_decay_watch_ui.watch_tick", None),
            ("dotenv.load_dotenv", False),
            ("early_winter.workbench.settings.connection_values", ("openai", "", "", False, False)),
            ("winter_agents.strategy_department_page._strategy_items", {self.report: ("因子策略", "示例", row)}),
            ("winter_agents.vibe_tools_ui._catalog", [meta]), ("winter_agents.vibe_tools_ui._pick", meta),
            ("winter_agents.vibe_tools_ui._details", True),
            ("winter_agents.vibe_tools_ui._scenario", ({"id":"test", "scenarios":[dict(row, commission_bps=0, slippage_bps=0)]}, 0)),
        ]:
            self.enterContext(patch(target, return_value=value))
        backtest = self.enterContext(patch("winter_agents.vibe_compare.compare", side_effect=AssertionError("Unexpected run")))
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "engine" / "winter_app.py"), default_timeout=45)
        app.query_params["view"] = "department-execution"
        app.run()
        app.button(key="sim_add_agent").click().run()
        self.assertTrue(any("已移除" in entry.value for entry in app.info))
        app.button(key="sim_open_strategy_library").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["workspace"], "策略開發部")
        self.assertEqual(app.segmented_control(key="department-strategy-section").value, "strategies")
        self.assertEqual(app.segmented_control(key="strategydept-scope-strategy").value, "removed")
        self.assertEqual(app.selectbox(key="dept-strategy-id").value, self.report)
        app.sidebar.button(key="workspace-destination-模擬執行部").click().run()
        app.button(key="sim_add_agent").click().run()
        app.button(key="sim_open_factor_research").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["workspace"], "Vibe 因子研究")
        self.assertEqual(app.segmented_control(key="zoo_view").value, "catalog")
        self.assertEqual(app.button(key="zoo_run").label, "執行並保存因子比較")
        self.assertEqual(strategy_library.removed("strategy"), {self.report})
        self.assertEqual(desk.realtime_records(), [])
        backtest.assert_not_called()

    def test_department_risk_switch_controls_only_its_forward_account(self):
        from streamlit.testing.v1 import AppTest

        self.mock(desk, "forward_risk_notice", return_value="測試用風控退回。 / Risk review veto.")
        rec = desk.prepare_realtime(self.report)
        key = rec["id"]
        app = AppTest.from_string("from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()",
                                  default_timeout=45)
        app.session_state["sim_venue"] = "Winter"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.segmented_control(key="sim_venue").options, ["實時測試", "Futu"])
        self.assertTrue(app.button(key="sim_department_vp_authorize").disabled)
        self.assertTrue(any("風控退回" in line.value for line in app.warning))
        next(t for t in app.toggle if t.label == "風控部門監管").set_value(False).run()
        self.assertFalse(app.exception)
        self.assertFalse(desk.get(key)["risk_supervision"])
        self.assertFalse(any("風控退回" in line.value for line in app.warning))
        self.assertFalse(app.radio)
        next(c for c in app.checkbox if "我授權" in c.label).check().run()
        app.button(key="sim_department_vp_authorize").click().run()
        self.assertEqual((desk.get(key)["mode"], desk.get(key)["state"]), ("forward_paper", "active"))
        next(t for t in app.toggle if t.label == "風控部門監管").set_value(True).run()
        self.assertTrue(any("風控退回" in line.value for line in app.warning))
        self.assertTrue(next(t for t in app.toggle if t.label == "風控部門監管").value)
        self.assertTrue(desk.get(key)["risk_supervision"])
        self.assertEqual(desk.get(key)["state"], "paused")
        self.assertFalse(app.exception)

    def test_running_department_view_reads_new_orders_and_isolates_futu(self):
        from streamlit.testing.v1 import AppTest

        rec = self.open_account()
        app = AppTest.from_string("from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()",
                                  default_timeout=45).run()
        self.assertFalse(app.exception)
        self.assertEqual(desk.get(rec["id"])["revision"], rec["revision"])
        self.assertFalse(any((button.key or "").startswith("desk_order_") for button in app.button))
        rec = self.update(rec)
        app.run()
        previews = [button.key for button in app.button if (button.key or "").startswith("desk_order_")]
        self.assertEqual(len(previews), len(rec["pending"]["orders"]))
        self.assertTrue(previews)
        self.assertEqual(desk.get(rec["id"]), rec)
        app.segmented_control(key="sim_venue").set_value("Futu").run()
        self.assertFalse(app.exception)
        self.assertFalse(any(t.label == "風控部門監管" for t in app.toggle))
        self.assertTrue(app.button(key="ndx_paper_query").disabled)
        self.assertEqual(desk.get(rec["id"]), rec)


    def test_review_and_confirmation_precede_authorization_and_stale_revision_fails(self):
        r=desk.propose(self.report)
        key=r["id"]
        with self.assertRaises(ValueError):
            desk.authorize(key,"forward_paper",r["revision"],confirmed=True)
        v=desk.review(key,dict(risk.DEFAULT_LIMITS),r["revision"])
        for mode,rev,ok in (("live",v["revision"],True),("forward_paper",r["revision"],True),
                            ("forward_paper",v["revision"],False)):
            with self.subTest(mode=mode,rev=rev,ok=ok),self.assertRaises(ValueError):
                desk.authorize(key,mode,rev,confirmed=ok)
        self.assertEqual(desk.get(key)["state"],"passed")
        opened=desk.authorize(key,"forward_paper",v["revision"],confirmed=True)
        self.assertEqual(opened["account"]["trade_count"],0)
        with self.assertRaises(ValueError):
            desk.pause(key,v["revision"])
        self.assertEqual(desk.get(key)["state"],"active")

    def test_no_late_signal_or_backdated_fill(self):
        self.time(MON,16)  # Monday has already opened but has not closed.
        r=self.open_account()
        r=self.update(r)
        self.assertFalse(r.get("pending"))
        self.assertEqual(r["account"]["trade_count"],0)
        self.time(TUE,23)
        r=self.update(r)
        self.assertFalse(r.get("pending"))
        self.assertEqual(r["account"]["trade_count"],0)
        self.assertFalse(any(j["fills"] for j in r["journal"]))
        self.rank.assert_not_called()

    def test_week_missed_offline_stays_in_cash(self):
        self.time("2026-12-03",22)
        r=self.open_account()
        self.time(TUE,22)
        r=self.update(r)
        self.assertFalse(r.get("pending"))
        self.assertEqual(r["account"]["last_day"],TUE)
        self.assertEqual(r["account"]["cash"],self.spec["capital"])
        self.assertFalse(any(j["fills"] for j in r["journal"]))

    def test_real_time_account_survives_stop_and_excludes_replay(self):
        # An existing replay must stay usable even when the same report begins forward testing.
        replay = desk.propose(self.report)
        with desk._conn(True) as conn:
            replay.update(mode="historical_replay", state="active")
            conn.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*desk._pack(replay), replay["id"]))
        self.assertEqual(desk.realtime_records(), [])
        real = desk.prepare_realtime(self.report, risk_supervision=False)
        opened = desk.authorize(real["id"], "forward_paper", real["revision"], confirmed=True)
        self.time(MON, 22)
        drawn = self.update(opened)
        stopped = desk.stop(real["id"], drawn["revision"], confirmed=True)
        again = desk.prepare_realtime(self.report, risk_supervision=True)
        self.assertEqual(again, stopped)
        self.assertEqual([r["id"] for r in desk.realtime_records()], [real["id"]])
        self.assertEqual(len(desk.records()), 2)
        self.assertEqual(desk.get(replay["id"])["mode"], "historical_replay")
        resumed = desk.resume(real["id"], again["revision"], confirmed=True)
        self.assertEqual(resumed["account"], drawn["account"])
        self.assertEqual(resumed["journal"], drawn["journal"])

    def test_forward_monitor_retries_quote_errors_then_updates_only_new_sessions(self):
        from winter_agents import forward_monitor
        rec = self.open_account()
        quotes.fetch.side_effect = ValueError("quotes unavailable")
        forward_monitor.run_once()
        self.assertEqual(forward_monitor.status(rec["id"])["error"], "quotes unavailable")
        quotes.fetch.side_effect = self.snap
        forward_monitor.run_once()
        self.assertEqual(quotes.fetch.call_count, 1)
        self.time(FRI, 22, 6)
        forward_monitor.run_once()
        self.assertEqual(quotes.fetch.call_count, 2)
        self.assertIsNone(forward_monitor.status(rec["id"])["error"])
        pending = desk.get(rec["id"])
        self.assertEqual(pending["pending"]["trade_date"], MON)
        forward_monitor.run_once()
        self.assertEqual(quotes.fetch.call_count, 2)
        ticket = pending["pending"]["orders"][0]
        desk.confirm_order(rec["id"], pending["revision"], ticket["id"], confirmed=True)
        self.time(MON, 22)
        forward_monitor.run_once()
        settled = desk.get(rec["id"])
        self.assertEqual(settled["account"]["trade_count"], 1)
        self.assertEqual(settled["journal"][-1]["fills"][0]["order_id"], ticket["id"])
        desk.pause(rec["id"], settled["revision"])
        self.time(TUE, 22)
        forward_monitor.run_once()
        self.assertEqual(desk.get(rec["id"])["account"]["last_day"], MON)

    def test_registry_requires_explicit_membership_for_reviewed_and_unreviewed_proposals(self):
        proposal = desk.propose(self.report)
        self.assertEqual(desk.realtime_records(), [])
        reviewed = desk.review(proposal["id"], None, proposal["revision"])
        self.assertEqual(desk.realtime_records(), [])
        self.assertEqual(desk.get(proposal["id"])["review"], reviewed["review"])
        member = desk.prepare_realtime(self.report)
        self.assertEqual([row["id"] for row in desk.realtime_records()], [member["id"]])
        deleted = desk.delete_realtime_agent(member["id"], member["revision"])
        self.assertTrue(deleted["deleted_at"])
        self.assertFalse(deleted["settlement_pending"])
        self.assertEqual(desk.realtime_records(), [])
        with self.assertRaises(ValueError):
            desk.get(member["id"])
        # A later generic proposal is still just a research handoff.
        desk.prepare_proposal(self.report)
        self.assertEqual(desk.realtime_records(), [])
        fresh = desk.prepare_realtime(self.report, risk_supervision=False)
        self.assertNotEqual(fresh["id"], member["id"])
        self.assertEqual([row["id"] for row in desk.realtime_records()], [fresh["id"]])
        with self.assertRaises(ValueError):
            desk.delete_realtime_agent(member["id"], member["revision"])
        self.assertEqual(desk.get(fresh["id"]), fresh)

    def test_registry_delete_preopen_keeps_audit_and_cancels_agent_updates(self):
        from winter_agents import forward_monitor
        pending = self.pending()
        self.time(MON, 14, 29)
        removed = desk.delete_realtime_agent(pending["id"], pending["revision"])
        self.assertFalse(removed["settlement_pending"])
        archived = desk.get(pending["id"])
        self.assertEqual(archived["state"], "stopped")
        self.assertIsNone(archived["pending"])
        self.assertEqual(archived["account"], pending["account"])
        self.assertTrue(archived["activity"])
        with self.assertRaises(ValueError):
            desk.resume(archived["id"], archived["revision"], confirmed=True)
        self.assertEqual(desk.realtime_records(), [])
        self.time(TUE, 22)
        quotes.fetch.reset_mock()
        forward_monitor.run_once()
        quotes.fetch.assert_not_called()
        self.assertEqual(desk.get(archived["id"]), archived)

    def test_registry_legacy_open_forward_account_survives_without_showing_another_review(self):
        first = self.open_account()
        # Simulate the installation before the explicit account registry existed.
        with desk._conn(True) as conn:
            conn.execute("DROP TABLE IF EXISTS realtime_accounts")
        self.report = "VF-" + "8" * 64
        self.spec = dict(self.spec, report_id=self.report, id="PS-" + "8" * 64)
        risk.candidate.return_value = self.spec
        other = desk.prepare_proposal(self.report)
        self.assertEqual(other["state"], "passed")
        self.assertEqual([row["id"] for row in desk.realtime_records()], [first["id"]])
        self.assertEqual(desk.get(first["id"])["account"], first["account"])

    def test_registry_delete_one_stopped_agent_keeps_the_other_virtual_account(self):
        first = self.open_account()
        named = desk.name_agent(first["id"], first["revision"], "Weekly runner")
        stopped = desk.stop(first["id"], named["revision"], confirmed=True)
        self.report = "VF-" + "4" * 64
        self.spec = dict(self.spec, report_id=self.report, id="PS-" + "4" * 64, capital=35000.)
        risk.candidate.return_value = self.spec
        with self.assertRaisesRegex(ValueError, "another strategy"):
            desk.prepare_realtime(self.report, risk_supervision=False, name="WEEKLY RUNNER")
        self.assertEqual([row["id"] for row in desk.records()], [first["id"]])
        second = self.open_account()
        with self.assertRaises(ValueError):
            desk.delete_realtime_agent(stopped["id"], first["revision"])
        self.assertEqual({row["id"] for row in desk.realtime_records()}, {first["id"], second["id"]})
        deleted = desk.delete_realtime_agent(stopped["id"], stopped["revision"])
        self.assertFalse(deleted["settlement_pending"])
        self.assertEqual([row["id"] for row in desk.realtime_records()], [second["id"]])
        self.assertEqual(desk.get(second["id"]), second)
        self.assertEqual(desk.get(stopped["id"])["account"], stopped["account"])
        desk.name_agent(second["id"], second["revision"], "Weekly runner")
        self.assertEqual(desk.realtime_records()[0]["agent_name"], "Weekly runner")

    def test_registry_delete_after_open_settles_only_existing_confirmed_order_once(self):
        from winter_agents import forward_monitor
        pending = self.pending(approve=False)
        selected = pending["pending"]["orders"][0]
        pending = desk.confirm_order(pending["id"], pending["revision"], selected["id"], confirmed=True)
        self.time(MON, 14, 30)
        removed = desk.delete_realtime_agent(pending["id"], pending["revision"])
        self.assertTrue(removed["settlement_pending"])
        self.assertEqual(desk.realtime_records(), [])
        replacement = desk.prepare_realtime(self.report, risk_supervision=False)
        self.assertNotEqual(replacement["id"], pending["id"])
        for membership_change in (
                lambda row: desk.name_agent(row["id"], row["revision"], "Wrong account"),
                lambda row: desk.set_risk_supervision(row["id"], row["revision"], False)):
            with self.assertRaises(ValueError):
                membership_change(desk.get(pending["id"]))
        self.time(MON, 22)
        forward_monitor.run_once()
        settled = desk.get(pending["id"])
        self.assertEqual(settled["state"], "stopped")
        self.assertEqual(settled["account"]["trade_count"], 1)
        self.assertEqual(settled["journal"][-1]["fills"][0]["order_id"], selected["id"])
        self.assertEqual([o["outcome"] for o in settled["journal"][-1]["order_previews"]],
                         ["filled", "unconfirmed", "unconfirmed"])
        calls = quotes.fetch.call_count
        self.time(TUE, 22)
        forward_monitor.run_once()
        self.assertEqual(quotes.fetch.call_count, calls)
        self.assertEqual(desk.get(pending["id"]), settled)
        self.assertEqual(desk.get(replacement["id"]), replacement)
        self.assertEqual([row["id"] for row in desk.realtime_records()], [replacement["id"]])

    def test_registry_delete_racing_with_quote_fetch_cannot_seal_signal_on_removed_account(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        old = self.open_account()
        fetching, proceed = Event(), Event()
        def concurrent_fetch(spec, session):
            fetching.set()
            self.assertTrue(proceed.wait(timeout=10))
            return self.snap(spec, session)
        quotes.fetch.side_effect = concurrent_fetch
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(desk.forward_update, old["id"], old["revision"])
            try:
                self.assertTrue(fetching.wait(timeout=10))
                desk.delete_realtime_agent(old["id"], old["revision"])
                fresh = desk.prepare_realtime(self.report, risk_supervision=False)
            finally:
                proceed.set()
            with self.assertRaises(ValueError):
                future.result(timeout=10)
        self.assertIsNone(desk.get(old["id"])["pending"])
        self.assertEqual(desk.get(fresh["id"]), fresh)
        self.assertEqual([row["id"] for row in desk.realtime_records()], [fresh["id"]])

    def test_concurrent_assignment_and_legacy_proposals_cannot_duplicate_forward_account(self):
        from concurrent.futures import ThreadPoolExecutor
        def assign(_):
            return desk.prepare_realtime(self.report, risk_supervision=False)["id"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            keys = list(pool.map(assign, range(3)))
        self.assertEqual(len(set(keys)), 1)
        real = desk.get(keys[0])
        opened = desk.authorize(real["id"], "forward_paper", real["revision"], confirmed=True)
        desk.stop(real["id"], opened["revision"], confirmed=True)
        legacy = desk.propose(self.report)
        legacy = desk.review(legacy["id"], dict(risk.DEFAULT_LIMITS), legacy["revision"])
        with self.assertRaisesRegex(ValueError, "existing virtual account"):
            desk.authorize(legacy["id"], "forward_paper", legacy["revision"], confirmed=True)
        self.assertEqual([r["id"] for r in desk.realtime_records()], [real["id"]])

    def test_second_agent_settlement_leaves_first_virtual_balance_and_history_untouched(self):
        first = self.open_account()
        self.report = "VF-" + "7" * 64
        self.spec = dict(self.spec, report_id=self.report, id="PS-" + "7" * 64, capital=50000.)
        risk.candidate.return_value = self.spec
        second = self.pending()
        self.time(MON, 22)
        second = self.update(second)
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["agent_id"], second["agent_id"])
        self.assertEqual(len(desk.realtime_records()), 2)
        self.assertEqual(desk.get(first["id"]), first)
        self.assertEqual(first["account"]["cash"], 100000.)
        self.assertEqual(second["account"]["trade_count"], 3)
        self.assertTrue(second["account"]["holdings"])
        self.assertFalse(first["account"]["holdings"])

    def test_pause_before_open_cancels_signal(self):
        r=self.pending()
        self.time(MON,14,29)
        p=desk.pause(r["id"],r["revision"])
        self.assertEqual(p["state"],"paused")
        self.assertFalse(p.get("pending"))
        self.time(TUE,23)
        resumed=desk.resume(p["id"],p["revision"],confirmed=True)
        r=self.update(resumed)
        self.assertEqual(r["account"]["trade_count"],0)
        self.assertFalse(r.get("pending"))

    def settle_then_end(self,end):
        r=self.pending()
        self.time(MON,14,30)
        p=(desk.pause(r["id"],r["revision"]) if end=="paused" else desk.stop(r["id"],r["revision"],confirmed=True))
        self.assertEqual(p["state"],"active")
        self.assertEqual(p["end_after_fill"],end)
        self.assertTrue(p["pending"])
        self.assertEqual(p["account"]["trade_count"],0)
        self.time(MON,22)
        finals=self.update(p)
        self.assertEqual(finals["state"],end)
        self.assertFalse(finals.get("pending"))
        self.assertEqual(finals["account"]["trade_count"],3)
        fills=[f for j in finals["journal"] for f in j["fills"]]
        self.assertEqual([(f["signal_date"],f["date"]) for f in fills],[(FRI,MON)]*3)
        self.assertEqual(len(finals["account"]["holdings"]),3)

    def test_pause_at_open_settles_precommitted_intent_once(self):
        self.settle_then_end("paused")

    def test_stop_at_open_settles_precommitted_intent_once(self):
        self.settle_then_end("stopped")

    def test_close_drawdown_keeps_open_fills_and_freezes_future_trades(self):
        r=self.pending()
        for s in book.SYMBOLS[:3]:
            self.close_overrides[(MON,s)]=70.
        self.time(TUE,22)
        r=self.update(r)
        self.assertEqual(r["state"],"paused")
        self.assertEqual(r["account"]["last_day"],MON)
        self.assertEqual(r["account"]["trade_count"],3)
        self.assertAlmostEqual(r["account"]["drawdown_pct"],30.,places=7)
        with self.assertRaises(ValueError):
            desk.resume(r["id"],r["revision"],confirmed=True)

    def test_sealed_signal_rejects_revised_history(self):
        r=self.pending()
        self.close_overrides[("2026-12-01",book.SYMBOLS[-1])]=101.
        self.time(MON,22)
        r=self.update(r)
        self.assertEqual(r["state"],"paused")
        self.assertTrue(r["safety_lock"])
        self.assertIsNone(r["pending"])
        self.assertEqual(r["account"]["trade_count"],0)

    def test_slow_ranking_cannot_commit_a_signal_after_open(self):
        r=self.open_account()
        self.time(MON,14,29)
        def slow(*args):
            self.time(MON,14,30)
            return self.signals(*args)
        self.rank.side_effect=slow
        r=self.update(r)
        self.assertIsNone(r["pending"])
        self.time(MON,22)
        r=self.update(r)
        self.assertEqual(r["account"]["trade_count"],0)

    def test_settled_fills_remain_idempotent_across_reopened_database(self):
        r=self.pending()
        self.time(MON,22)
        settled=self.update(r)
        with self.assertRaises(ValueError):
            self.update(r)
        latest=self.update(desk.get(settled["id"]))
        self.assertEqual(latest["account"],settled["account"])
        self.assertEqual(latest["journal"],settled["journal"])
        self.assertEqual(len(latest["journal"]),1)

    def test_missing_market_session_rolls_back_whole_update(self):
        r=self.pending()
        def gap(spec,last):
            snap=self.snap(spec,last)
            snap["bars"].pop(TUE,None)
            snap["days"].remove(TUE)
            return snap
        quotes.fetch.side_effect=gap
        self.time("2026-12-09",22)
        with self.assertRaises(ValueError):
            self.update(r)
        self.assertEqual(desk.get(r["id"]),r)

    def test_known_split_freezes_before_a_fill_without_mutating_shares(self):
        r=self.pending()
        self.time(MON,22)
        snap=self.snap(self.spec,MON)
        snap["splits"][MON]=[book.SYMBOLS[0]]
        quotes.fetch.side_effect=lambda *_:snap
        r=self.update(r)
        self.assertEqual(r["state"],"paused")
        self.assertTrue(r["safety_lock"])
        self.assertEqual((r["account"]["holdings"],r["account"]["trade_count"]),({},0))

    def test_previous_weeks_fill_and_next_weeks_seal_share_one_update(self):
        r=self.pending()
        self.time("2026-12-11",22)
        r=self.update(r)
        self.assertEqual(r["account"]["trade_count"],3)
        self.assertEqual(r["account"]["last_day"],"2026-12-11")
        self.assertEqual((r["pending"]["signal_date"],r["pending"]["trade_date"]),("2026-12-11","2026-12-14"))
        self.assertEqual([f["date"] for j in r["journal"] for f in j["fills"]],[MON]*3)

    def test_historical_opening_drawdown_marks_session_and_blocks_its_rebalance(self):
        spec=self.spec
        start,end=spec["start"],spec["end"]
        snap=self.snap(spec,end)
        days=[d for d in snap["days"] if start<=d<=end]
        prev="2026-11-13"
        choices=[dict(signal_date=prev,trade_date=start,selected=list(book.SYMBOLS[:3])),
                 dict(signal_date=days[-2],trade_date=end,selected=list(book.SYMBOLS[-3:]))]
        for s in book.SYMBOLS[:3]:
            snap["bars"][end][s].update(open=70.,low=70.,close=70.)
        pre=dict(days=days,symbols=list(book.SYMBOLS),previous_day=prev,decisions=choices,
                 data={s:{d:snap["bars"][d][s] for d in days} for s in book.SYMBOLS},
                 report_id=self.report,signal_sha256="9"*64)
        report=dict(id=self.report,factor_id=spec["factor_id"],start=start,end=end,sessions=len(days),
                    strategy=dict(top_k=3),source_sha256=spec["source_sha256"],direction="strongest",
                    protocol=dict(capital=spec["capital"],commission_bps=0.,slippage_bps=0.))
        self.mock(risk,"prepare",return_value=pre)
        self.mock(desk.vibe_reports,"load",return_value=report)
        n=desk.propose(self.report)
        n=desk.review(n["id"],dict(risk.DEFAULT_LIMITS),n["revision"])
        n=desk.authorize(n["id"],"historical_replay",n["revision"],confirmed=True)
        with self.assertRaises(ValueError):
            self.update(n)
        n=desk.advance(n["id"],n["revision"],sessions=5)
        self.assertEqual(n["account"]["last_day"],days[-2])
        n=desk.advance(n["id"],n["revision"])
        self.assertEqual(n["state"],"paused")
        self.assertTrue(n["safety_lock"])
        self.assertEqual(n["account"]["last_day"],end)
        self.assertEqual(n["account"]["trade_count"],3)
        self.assertEqual(n["journal"][-1]["fills"],[])
        self.assertAlmostEqual(n["account"]["drawdown_pct"],30.)
