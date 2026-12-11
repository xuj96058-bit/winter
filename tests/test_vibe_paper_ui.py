"""Exercise read-only initial rendering, explicit consent and isolated paper desk navigation."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from winter_agents import vibe_paper_ui as ui


REPORT = dict(id="VF-fixture", start="2026-10-19", end="2026-11-13", factor_id="academic_high52w",
              direction="strongest", strategy=dict(top_k=3,rebalance="weekly"), scenario="base")
CANDIDATE = dict(id="PS-fixture", report_id=REPORT["id"], start=REPORT["start"], end=REPORT["end"],
                 factor_id=REPORT["factor_id"], state="proposed", revision=1, account=None, mode=None,
                 candidate=dict(capital=100000,top_k=3,commission_bps=5,slippage_bps=5),
                 activity=[],review=None,journal=[],pending=None,next_day=None)
REVIEW = dict(status="passed",checks=[dict(code="sample",ok=True,value=4,limit=2,detail="調倉次數 / Rebalances")],
              warnings=["樣本很短。 / Short sample."],
              limits=dict(max_capital_usd=100000.,max_position_pct=40.,max_drawdown_pct=10.,min_rebalances=2))
ACCOUNT = dict(capital=100000.,nav=101000.,cash=70000.,holdings={"XLK":100.},last_day="2026-10-19",cursor=1,
               total_commission=4.,total_slippage=2.,max_drawdown_pct=.3)
DAY = dict(date="2026-10-19",cash=70000.,nav=101000.,fills=[dict(date="2026-10-19",signal_date="2026-10-16",
           symbol="XLK",side="buy",shares=100.,price=299.95,notional=29995.,commission=4.,slippage=2.)])
SCRIPT = """
import streamlit as st
from winter_agents.vibe_paper_ui import show_desk, show_report_handoff
if st.session_state.get('vp_department') == 'report':
    show_report_handoff({'id':'VF-fixture'})
else:
    show_desk(department=st.session_state.get('vp_department','strategy'))
"""


class PaperDeskUITests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.service.forward_risk_notice.return_value = ""
        self.rec = deepcopy(CANDIDATE)
        self.records = []
        self.service.records.side_effect = lambda *, include_deleted=False: [
            row for row in self.records if include_deleted or not row.get("deleted_at")]
        self.service.get.side_effect = lambda _: deepcopy(self.rec)
        self.enterContext(patch.object(ui, "_service", return_value=self.service))
        self.enterContext(patch.object(ui.vibe_reports, "history", return_value=[REPORT]))
        self.enterContext(patch.object(ui.vibe_reports, "load", return_value=REPORT))
        self.eligibility = self.enterContext(patch("winter_agents.vibe_paper_risk.candidate", return_value={"report_id": REPORT["id"]}))

    def app(self, department, lang="English"):
        app = AppTest.from_string(SCRIPT, default_timeout=30)
        app.session_state["vp_department"] = department
        app.session_state["lang"] = lang
        return self.run_app(app)

    def run_app(self, app):
        app.run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        return app

    def change(self, state, **data):
        self.rec.update(state=state, revision=self.rec["revision"]+1, **data)
        self.records[:] = [self.rec]
        return deepcopy(self.rec)

    def test_ineligible_report_cannot_be_submitted(self):
        self.eligibility.side_effect = ValueError("此報告不符合送審資格。 / Ineligible report.")
        app = self.app("strategy")
        self.assertFalse(any(b.key == "vp_propose" for b in app.button))
        self.assertTrue(any("ineligible" in i.value.lower() for i in app.info))
        self.service.propose.assert_not_called()

    def test_saved_report_to_authorization_and_replay(self):
        app = self.app("report")
        app.button(key="vp_handoff_VF-fixture").click().run()
        self.assertEqual(app.session_state["workspace"], "模擬策略提案")
        self.assertEqual(app.selectbox(key="vp_source").value, REPORT["id"])
        self.service.propose.assert_not_called()
        self.service.propose.side_effect = lambda _: self.change("proposed")
        app.button(key="vp_propose").click().run()
        self.service.propose.assert_called_once_with(REPORT["id"])
        app.button(key="vp_nav_risk").click().run()
        self.assertEqual(app.session_state["workspace"], "策略審批")
        self.service.review.assert_not_called()
        self.service.review.side_effect = lambda *_: self.change("passed",review=deepcopy(REVIEW))
        app.button(key="vp_risk_review").click().run()
        self.service.review.assert_called_once_with(self.rec["id"],REVIEW["limits"],2)
        self.assertTrue(any("Short sample" in c.value for c in app.caption))
        checks = app.dataframe[0].value
        self.assertEqual(checks.iloc[0]["Observed"], "4.00")
        app.button(key="vp_nav_execution").click().run()
        self.assertEqual(app.session_state["workspace"], "策略執行")
        self.assertTrue(app.button(key="vp_authorize").disabled)
        mode = "vp_desk_mode_PS-fixture"
        self.assertEqual(app.radio(key=mode).value,"forward_paper")
        app.checkbox(key="vp_confirm_PS-fixture_forward_paper_3").check().run()
        self.assertFalse(app.button(key="vp_authorize").disabled)
        app.radio(key=mode).set_value("historical_replay").run()
        self.assertTrue(app.button(key="vp_authorize").disabled)
        self.service.authorize.assert_not_called()
        self.service.authorize.side_effect = lambda *a, **kw: self.change("active",account=deepcopy(ACCOUNT),mode=a[1],
                                                                       journal=[DAY],next_day="2026-10-20")
        app.checkbox(key="vp_confirm_PS-fixture_historical_replay_3").check().run()
        app.button(key="vp_authorize").click().run()
        self.service.authorize.assert_called_once_with(self.rec["id"],"historical_replay",3,confirmed=True)
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[2].value,"+1.00%")
        self.assertTrue(any("Next replay session 2026-10-20" in c.value for c in app.caption))
        self.assertTrue(any("Fill price" in table.value.columns for table in app.dataframe))
        self.service.forward_update.assert_not_called()
        self.service.advance.assert_not_called()
        self.service.advance.side_effect = lambda *a, **kw: self.change("active")
        app.button(key="vp_advance_one").click().run()
        self.service.advance.assert_called_once_with(self.rec["id"],4,sessions=1)
        self.assertFalse(app.exception)

    def test_blocked_cannot_start_and_retains_evidence(self):
        review=deepcopy(REVIEW)
        review["status"]="blocked"
        review["checks"][0].update(ok=False,value=1)
        self.change("blocked",review=review)
        app=self.app("execution", lang="繁體中文")
        self.assertEqual([b.key for b in app.button], ["vp_nav_risk"])
        self.assertEqual(app.dataframe[0].value.iloc[0]["結果"], "未通過")
        self.service.authorize.assert_not_called()
        self.service.forward_update.assert_not_called()
        self.service.advance.assert_not_called()

    def test_forward_requires_manual_update_pause_resume_and_stop(self):
        self.change("active",account=deepcopy(ACCOUNT),mode="forward_paper",journal=[DAY],
                    pending=dict(signal_date="2026-12-01",trade_date="2026-12-02",selected=["XLK"]))
        app=self.app("execution")
        self.assertTrue(any("Selected ETFs XLK" in m.value for m in app.markdown))
        self.assertNotIn("vp_advance_one", [b.key for b in app.button])
        self.service.forward_update.assert_not_called()
        self.service.forward_update.side_effect=lambda *_: self.change("active",message="等候。 / Waiting for today's close.")
        app.button(key="vp_forward").click().run()
        self.service.forward_update.assert_called_once_with(self.rec["id"],2)
        self.assertTrue(any("Waiting for today's close." in i.value for i in app.info))
        self.assertTrue(app.button(key="vp_stop").disabled)
        self.service.pause.side_effect=lambda *_: self.change("paused")
        app.button(key="vp_pause").click().run()
        self.assertTrue(app.button(key="vp_resume").disabled)
        self.assertNotIn("vp_forward",[b.key for b in app.button])
        self.assertTrue(app.button(key="vp_stop").disabled)
        self.service.resume.side_effect=lambda *a,**kw: self.change("active")
        app.checkbox(key="vp_resume_PS-fixture__4").check().run()
        app.button(key="vp_resume").click().run()
        self.service.resume.assert_called_once_with(self.rec["id"],4,confirmed=True)
        self.service.stop.side_effect=lambda *a,**kw: self.change("stopped")
        app.checkbox(key="vp_stop_PS-fixture__5").check().run()
        app.button(key="vp_stop").click().run()
        self.service.stop.assert_called_once_with(self.rec["id"],5,confirmed=True)
        self.assertFalse(app.button)
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[0].value,"101,000.00")

    def test_buffered_stop_allows_only_settlement(self):
        self.change("active",account=deepcopy(ACCOUNT),mode="forward_paper",end_after_fill="stopped")
        app=self.app("execution")
        self.assertTrue(any("No new signals" in w.value for w in app.warning))
        self.assertEqual([b.key for b in app.button],["vp_forward"])

    def test_deleted_agent_has_a_read_only_ledger_and_old_chat_card_is_inactive(self):
        self.change("active", mode="forward_paper", account=deepcopy(ACCOUNT), journal=[DAY],
                    deleted_at="2026-12-06T10:00:00Z", settlement_pending=True)
        ledger = AppTest.from_string("from winter_agents.vibe_paper_ui import show_desk\n"
                                     "show_desk(department='execution', section='ledger')")
        ledger.session_state["lang"] = "English"
        self.run_app(ledger)
        self.assertIn("Execution agent deleted", ledger.selectbox[0].options[0])
        self.assertTrue(any("awaiting settlement" in entry.value for entry in ledger.info))
        self.assertEqual(ledger.metric[0].value, "101,000.00")
        self.assertFalse(ledger.button)

        self.service.get.reset_mock()
        chat = AppTest.from_string("from winter_agents.vibe_paper_ui import show_chat_handoffs\n"
                                   "show_chat_handoffs(dict(paper_action='controls', candidate_id='PS-fixture'), 1)")
        chat.session_state["lang"] = "English"
        self.run_app(chat)
        self.assertTrue(any("has been removed" in entry.value for entry in chat.info))
        self.assertFalse(chat.button)
        self.service.get.assert_not_called()

    def test_standalone_demo_renders_costs_basket_and_no_account_controls(self):
        first = dict(DAY,selected=["XLK","XLE","XLU"],signal_date="2026-10-16")
        fixture = dict(CANDIDATE, mode="historical_replay",state="completed",account=ACCOUNT,
                       journal=[first, dict(first,date="2026-10-20",fills=[],selected=[])])
        with patch.object(ui,"_demo_record",return_value=fixture):
            app=AppTest.from_string("from winter_agents.vibe_paper_ui import show_demo\nshow_demo()")
            app.session_state["lang"]="English"
            self.run_app(app)
            self.assertTrue(any("does not open your account" in c.value for c in app.info))
            self.assertTrue(any("First ETFs XLK, XLE, XLU" in c.value for c in app.caption))
            self.assertTrue(any("Total commission USD 4.00" in c.value for c in app.caption))
            self.assertTrue(any("2 sessions and 1 simulated fill." in m.value for m in app.markdown))
            self.assertFalse(app.button or app.checkbox)
            self.service.authorize.assert_not_called()

    def test_direct_entry_avoids_commander_and_legacy_broker(self):
        import sys
        from winter_agents import chat_ui
        legacy = Mock()
        legacy.show_paper_executor.side_effect = AssertionError("No broker here")
        with patch.object(chat_ui,"_api",side_effect=AssertionError("No Commander reads on this route")), \
             patch.dict(sys.modules, {"winter_agents.paper_ui": legacy}):
            for page in ["模擬策略提案","策略執行"]:
                app=AppTest.from_string("import streamlit as st\nfrom winter_agents.department_ui import show_department\n"
                    "show_department(st.session_state['page'])")
                app.session_state["page"]=page
                self.run_app(app)
                expected = "待本人授權" if page == "策略執行" else "模擬交易"
                self.assertTrue(any(expected in x.value for x in app.subheader))
                self.assertFalse(app.error)
                self.service.authorize.assert_not_called()
                self.service.forward_update.assert_not_called()

    def test_department_queues_open_only_matching_versions_and_return_to_evidence(self):
        from winter_agents import a1, vibe_paper_desk
        records = {}
        for state in ("proposed", "blocked", "passed", "active"):
            row = dict(deepcopy(CANDIDATE), id=state, state=state, review=dict(REVIEW, candidate_id="PS-passed") if state == "passed" else None)
            row["candidate"]["id"] = "PS-" + state
            if row["review"]:
                row["review"]["evidence_sha256"] = a1._digest(row["review"])
            row["authorization_ready"] = vibe_paper_desk.has_recorded_approval(row)
            records[state] = row
        unverified = deepcopy(records["passed"])
        unverified.update(id="stale", candidate={"id":"other"})
        unverified["authorization_ready"] = vibe_paper_desk.has_recorded_approval(unverified)
        self.assertFalse(unverified["authorization_ready"])
        records["stale"] = unverified
        records["independent"] = dict(deepcopy(CANDIDATE), id="independent", risk_supervision=False, has_review=False)
        records["old-review"] = dict(deepcopy(CANDIDATE), id="old-review", risk_supervision=False,
                                     state="blocked", review=dict(REVIEW, status="blocked"), has_review=True)
        self.records[:] = list(records.values())
        self.service.get.side_effect = lambda key: deepcopy(records[key])
        app = AppTest.from_string("from winter_agents.vibe_paper_ui import show_desk\nshow_desk('execution', section='authorization')")
        self.run_app(app)
        self.assertEqual(app.selectbox(key="vp_candidate_execution").value, "passed")
        self.assertEqual(len(app.selectbox(key="vp_candidate_execution").options), 1)
        self.assertTrue(app.button(key="vp_authorize").disabled)
        self.assertTrue(any("PS-passed" in c.value and REPORT["id"] in c.value for c in app.caption))
        self.service.authorize.assert_not_called()
        app = AppTest.from_string("from winter_agents.vibe_paper_ui import show_desk\nshow_desk('risk', section='review')")
        self.run_app(app)
        self.assertEqual(app.selectbox(key="vp_candidate_risk").value, "proposed")
        self.assertEqual(len(app.selectbox(key="vp_candidate_risk").options), 1)
        app.button(key="vp_open_evidence").click().run()
        self.assertEqual(app.session_state["review_report_id"], REPORT["id"])
        self.assertEqual(app.session_state["workspace"], "研究報告與組合風險")
        self.assertEqual(app.session_state["vp_return_to_risk"], "proposed")
        self.service.review.assert_not_called()
        app.segmented_control(key="vp_review_group").set_value("reviewed").run()
        app.selectbox(key="vp_candidate_risk").set_value("old-review").run()
        self.assertFalse(any(button.key == "vp_risk_review" for button in app.button))
        self.assertTrue(app.button(key="vp_nav_realtime"))

    def test_fill_versions_require_recorded_identity(self):
        from winter_agents import paper_ui
        rec = dict(CANDIDATE, candidate={"id": "PS-exact", "report_id": REPORT["id"]},
                   account={"strategy_id": REPORT["id"], "plan_sha256": "signed"})
        self.assertEqual(ui._fill_version(rec, {"strategy_id": "PS-exact"}, {}), "PS-exact")
        self.assertEqual(ui._fill_version(rec, {"strategy_id": REPORT["id"], "plan_sha256": "signed"}, {}), "PS-exact")
        self.assertNotEqual(ui._fill_version(rec, {}, {}), "PS-exact")
        self.assertNotEqual(ui._fill_version(rec, {"strategy_id": "other"}, {}), "PS-exact")
        self.assertNotEqual(ui._fill_version(rec, {"strategy_id": REPORT["id"], "plan_sha256": "unrelated"}, {}), "PS-exact")
        self.assertNotEqual(ui._fill_version(rec, {"strategy_id": "PS-exact"}, {"version_id":"unrelated"}), "PS-exact")
        cycles = [{"strategy_id":"s", "order_id":i} for i in ("201", "202", "203")]
        base = dict(account=55, host="127.0.0.1", port=11111)
        plans = [dict(base, order_id="201", version_id="v1"), dict(base, account=56, order_id="202", version_id="v2"),
                 dict(base, order_id="203", version_id="v3"), dict(base, order_id="203", version_id="v4")]
        with patch.object(paper_ui.chat_ui, "_api", side_effect=[{"paper_cycles":cycles}, plans]):
            self.assertEqual(paper_ui.saved_order_versions(55, "127.0.0.1", 11111, ["201","202","203","204"]),
                             {"201":"v1"})

