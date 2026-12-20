"""Cross-process admission, agenda isolation, live resource backpressure and new source versions."""
from concurrent.futures import ThreadPoolExecutor
import json
from contextlib import closing
import sqlite3
import time
from unittest.mock import patch

from tests.test_continuous_research import Fixture
from winter_agents import research_budget as ledger
from winter_agents.strategy_rsi import journal, research
from winter_agents.continuous import data, funding, insights, planner, review, store


class ResilienceTests(Fixture):
    def test_race_for_shared_room_defers_before_dispatch_and_unclaims_only_unsent_stage(self):
        _,w=self.writer()
        before=funding.summary()
        reserve=ledger.reserve_paid_call(self.ledger,job_id="other",stage="other",requested_usd=4.95,job_limit_usd=5.)
        self.assertTrue(reserve)
        with patch.object(funding,"summary",return_value=before):
            with self.assertRaises(funding.Wait) as caught:
                w._reserve("crsi_wait",.2)
        self.assertEqual(caught.exception.kind,"budget")
        self.assertLessEqual(caught.exception.wake,store.now()+300)
        ledger.settle_paid_call(self.ledger,reserve["reservation_id"],actual_usd=0.,released=True)
        token=w._reserve("crsi_wait",.2)
        self.assertTrue(token)
        self.assertAlmostEqual(funding.summary()["reserved"],.2)
        self.send.assert_not_called()

    def test_expired_uncertain_still_charged_but_preflight_holds_release(self):
        _,w=self.writer()
        w._reserve("crsi_inflight",.3)
        ledger.reserve_paid_call(self.ledger,job_id=w._job,stage="crsi_held",requested_usd=.5,job_limit_usd=2.)
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.execute("UPDATE daily_budget_ledger SET lease_until='2020-01-01T00:00:01+00:00'")
        fees=funding.summary()
        self.assertEqual(fees["reserved"],0)
        self.assertAlmostEqual(fees["daily"],.3)
        self.assertAlmostEqual(fees["uncertain"],.3)
        self.assertAlmostEqual(fees["available"],1.7)
        self.send.assert_not_called()

    def test_manual_study_queues_interruptibly_while_slot_is_owned(self):
        rid=self.task()
        with ThreadPoolExecutor(1) as executor:
            with journal.research_slot() as obtained:
                self.assertTrue(obtained)
                future=executor.submit(research.run,rid)
                until=time.monotonic()+6
                while time.monotonic()<until and journal.load(rid)["phase"]!="等候研究名額":
                    time.sleep(.02)
                self.assertEqual(journal.load(rid)["phase"],"等候研究名額")
                self.assertEqual(self.get.call_count,0)
                journal.request(rid,"cancel")
                self.assertEqual(future.result(timeout=4)["state"],"cancelled")
        self.send.assert_not_called()
        with journal.research_slot() as acquired:
            self.assertTrue(acquired)

    def test_mid_job_resource_wait_preserves_first_trial(self):
        rid=self.new()
        def pressure(_,phase):
            if phase=="已評估第 1 版":
                store.beat(dict(ok=False,issues=["memory"]))
        self.run_job(pressure)
        s=store.status()
        self.assertEqual(s["phase"],"resources")
        self.assertEqual(s["intent"],"run")
        self.assertGreater(s["wake"],store.now())
        first=journal.load(rid)
        self.assertEqual(len(first["attempts"]),1)
        with store.connect(True) as db:
            db.execute("UPDATE cr_control SET wake=0")
        self.run_job()
        done=journal.load(rid)
        self.assertEqual(done["state"],"completed")
        self.assertEqual(first["attempts"][0],done["attempts"][0])
        self.assertNotIn("wait",done)
        self.send.assert_not_called()

    def test_retired_result_bit_cannot_change_frontier(self):
        rid=self.new()
        self.run_job()
        def proposals(flag):
            with store.connect(True) as db:
                db.execute("SAVEPOINT scenario")
                db.execute("UPDATE cr_topics SET status=? WHERE run=?",(flag,rid))
                db.execute("DELETE FROM cr_topics WHERE run IS NULL")
                planner.propose(db,12,"unit")
                output=[tuple(r) for r in db.execute(
                    "SELECT key,score,plan FROM cr_topics WHERE status='queued' ORDER BY key")]
                db.execute("ROLLBACK TO scenario")
                return output
        rejected=proposals("retired")
        self.assertTrue(rejected)
        self.assertEqual(rejected,proposals("completed"))

    def test_adverse_pattern_only_transfers_direction_not_fitted_cutoff(self):
        item=dict(index=1,train=dict(trades=132,return_pct=-1.,cost_pct=.2,positive_blocks=1),
                  diagnosis=dict(issues=[dict(code="negative")],adverse_pattern=dict(
                      condition=["gap",">",31373.26813],count=32,total=132,blocks=3,tested=24,
                      flagged_bps=-23.,other_bps=2.)))
        lesson=review.lessons([item])
        self.assertNotIn("31373",json.dumps(lesson))
        with store.connect(True) as db:
            db.execute("INSERT INTO cr_reviews VALUES ('origin',1,'{}',?,0)",(store.encode(lesson),))
            planner.propose(db,18,"snapshot")
        probes=[r["plan"] for r in insights.topics() if r["plan"]["origin"]=="開發期虧損分組"]
        self.assertTrue(probes)
        self.assertEqual(probes[0]["anchor"],"gap")
        self.assertEqual(probes[0]["family"],"contrast")
        self.assertIn("24",probes[0]["why"])
        self.assertEqual(planner.key(probes[0]),planner.key({**probes[0],"direction":"low","context":"trend"}))

    def test_revision_of_source_and_mission_reopens_unclaimed_topics_only(self):
        with store.connect(True) as db:
            planner.propose(db,0,"A")
            self.assertTrue(planner.choose(db))
            db.execute("UPDATE cr_topics SET status='shelved'")
        store.configure({**store.DEFAULTS,"network":True})
        with store.connect(True) as db:
            planner.propose(db,12,"A")
            self.assertTrue(planner.choose(db))
        store.configure({**store.DEFAULTS,"goal":"日線突破配合量能收縮"})
        with store.connect(True) as db:
            planner.propose(db,12,"B")
            self.assertTrue(planner.choose(db))
        self.send.assert_not_called()

    def test_limits_allocated_before_test(self):
        cfg={**store.DEFAULTS,"cloud":True,"rounds":12}
        self.assertEqual(planner.allocation({"score":99},cfg,1.20),(12,1.20))
        self.assertEqual(planner.allocation({"score":72},cfg,1.20),(10,1.00))
        self.assertEqual(planner.allocation({"score":40},cfg,1.20),(8,.80))
        self.assertEqual(planner.allocation({"score":60},store.DEFAULTS),(8,0.))

    def test_invalidated_source_wont_block_next_window_forever(self):
        syms=list("ABCDEFGH")
        bad=[("2016-01-04","2018-07-03",syms)]*6
        last=("2022-03-07","2024-09-06",syms)
        def code(source,s,a,b):
            return a+"-"+s
        seen=set("2016-01-04-"+x for x in "FGH")
        def screen(source,syms,a,b,budget,heartbeat,**kwargs):
            self.assertEqual(a,last[0])
            return {},{}
        with patch.object(data,"pools",return_value=bad+[last]),patch.object(data,"_rejected",return_value=seen), \
             patch.object(data,"_screen",side_effect=screen),patch.object(data,"_stock_key",side_effect=code):
            result,_=data.find(dict(plan={"need":"quality"},key="a"),store.DEFAULTS)
        self.assertEqual(result["eligible"],8)
        self.assertEqual(result["selection"],"membership_coverage_hash_v2")

    def test_broken_schema_initialization_recovers_safely(self):
        self.assertFalse(store.active())
        store.status()
        with store.connect(True) as db:
            db.execute("DROP TABLE cr_trials")
        self.assertEqual(insights.panel()[1]["attempts"],0)
        self.assertFalse(store.active())
        self.send.assert_not_called()
