"""Synthetic clock only. Neither a power change nor a live account connection."""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch, call

from winter_agents import macro_coverage as coverage, macro_session_watch as watch
from winter_agents import macro_review as review, vibe_paper_desk as desk

class Coverage(TestCase):
    def setUp(self):
        self.db=self.enterContext(closing(sqlite3.connect(":memory:")))
        self.day="2026-12-14"
        self.start, self.end, self.n=coverage._span(self.day)
        self.key="test"
        self.record=dict(id=self.key,authorized_at=self.start.isoformat(),
                         account=dict(positions={},last_bars={}))

    def observed(self,minute,seconds=0,errors=()):
        review.observe(self.db,self.record,self.start+timedelta(minutes=minute,seconds=seconds),[],errors)

    def report(self):
        monitor=coverage.measure(self.db,self.key,self.day)
        f,l,n=self.db.execute("SELECT first_at,last_at,checks FROM macro_polls").fetchone()
        return dict(account_id=self.key,session=self.day,outcome='held',polls=n,first_poll=f,last_poll=l,
                    reconciled=True,closed_at=(self.end+timedelta(minutes=15)).isoformat(),
                    monitor=monitor,nav=20000.0)

    def test_fully_observed_does_not_require_owning_stock(self):
        for i in range(391):
            self.observed(i,30)
            self.observed(i,30)
        row=self.report()
        self.assertEqual(row['monitor']['observed'],390)
        self.assertEqual(row['monitor']['tick_minutes'],0)
        self.assertEqual(row['polls'],391)
        self.assertTrue(coverage.describe(row)['forward_eligible'])
        for more in [dict(nav=float('nan')),dict(stale_marks=['X']),dict(incidents=[dict(reason='x')]),
                     dict(outcome='degraded'),dict(reconciled=False),dict(polls=400),dict(issues=['y'])]:
            self.assertFalse(coverage.describe(row|more)['forward_eligible'])

    def test_one_minute_lost_and_no_filling_during_recovery(self):
        for i in range(391):
            if i!=314:
                self.observed(i,15)
        self.observed(314,30)
        self.observed(395)
        row=self.report()
        self.assertEqual(row["monitor"]["gaps"],[dict(start="14:44",end="14:45",minutes=1)])
        self.assertFalse(coverage.describe(row)["forward_eligible"])
        self.assertEqual(row["polls"],390)

    def test_shortened_session_and_summer_clock(self):
        self.day="2026-12-24"
        self.start,self.end,self.n=coverage._span(self.day)
        self.assertEqual(self.n,210)
        for i in range(210):
            self.observed(i)
        self.assertFalse(coverage.describe(self.report())['forward_eligible'])
        self.observed(213)
        self.assertTrue(coverage.describe(self.report())['forward_eligible'])
        summer=coverage._span("2026-07-07")[0]
        self.assertEqual(summer.astimezone(timezone.utc).hour,13)
        self.assertEqual(self.start.astimezone(timezone.utc).hour,14)

    def test_errors_legacy_and_repeated_polls(self):
        self.observed(0,12,{"TST": "no quote"})
        self.observed(0,25)
        self.observed(73,37)
        row=self.report()
        info=coverage.describe(row)
        self.assertEqual((info["checks"],info["minutes"],info["tail_min_ceil"]),(3,2,317))
        self.assertEqual(row["monitor"]["error_minutes"],1)
        self.assertEqual(len(row["monitor"]["gaps"]),2)
        legacy=coverage.describe(row|dict(monitor=None))
        self.assertIsNone(legacy["minutes"])
        self.assertIsNone(legacy["missing"])
        self.assertFalse(legacy["forward_eligible"])

    def test_transaction_rollback_and_digest_mismatch(self):
        self.db.execute("BEGIN")
        self.observed(5)
        self.db.rollback()
        self.assertIsNone(coverage.measure(self.db,self.key,self.day))
        self.observed(7)
        row=self.report()
        self.db.execute("INSERT INTO macro_daily VALUES(?,?,?,?,?,?)",
              (self.key,self.day,'held',row['closed_at'],*desk._pack(row)))
        self.assertTrue(coverage.history(self.db,self.key)[0]['exact'])
        self.db.execute("UPDATE macro_monitor_minutes SET polls=2")
        with self.assertRaises(ValueError):
            coverage.history(self.db,self.key)
        self.db.execute("UPDATE macro_daily SET digest='invalid'")
        with self.assertRaises(ValueError):
            coverage.history(self.db,self.key)

    def test_gap_alerts_are_session_bounded(self):
        def alerts(moment):
            return [x[0] for x in coverage.warnings(self.db,self.key,moment,set(),self.record)]
        self.assertFalse(alerts(self.start-timedelta(minutes=2)))
        self.assertFalse(alerts(self.start+timedelta(minutes=4)))
        self.assertEqual(alerts(self.start+timedelta(minutes=5)),['macro_poll_stalled'])
        self.assertEqual(alerts(self.end+timedelta(minutes=20)),['macro_receipt_missing','macro_seal_missing'])
        self.assertFalse(alerts(self.start+timedelta(days=5,hours=1)))
        with self.assertRaises(ValueError):
            coverage._at(datetime(2026,12,17))
        with self.assertRaises(ValueError):
            coverage._span("2026-12-25")

    def test_incomplete_upgrade_day_never_passes(self):
        review._schema(self.db)
        stamp=self.start.astimezone(timezone.utc).isoformat()
        self.db.execute("INSERT INTO macro_polls VALUES(?,?,?,?,1)",(self.key,self.day,stamp,stamp))
        for i in range(391):
            self.observed(i,30)
        row=self.report()
        self.assertTrue(row['monitor']['complete'])
        self.assertFalse(coverage.describe(row)['forward_eligible'])


class SessionWatch(TestCase):
    def setUp(self):
        self.power=self.enterContext(patch.object(watch,"hold"))
        self.ac=self.enterContext(patch.object(watch,"ac",return_value=True))
        self.active=self.enterContext(patch.object(watch,"accounts",return_value=[[]]))
        self.clock=coverage._span("2026-12-24")[1]+timedelta(minutes=19)
        self.wait=lambda n:setattr(self,"clock",self.clock+timedelta(seconds=n))

    def watch(self,enabled=True):
        return watch.watch(enabled,clock=lambda:self.clock,sleep=self.wait,output=lambda text:None)

    def test_never_running_on_default_or_weekend(self):
        self.assertEqual(self.watch(False),"status")
        self.clock+=timedelta(days=2)
        self.assertEqual(self.watch(),"outside")
        self.power.assert_not_called()

    def test_no_ac_or_account(self):
        self.ac.return_value=False
        self.assertEqual(self.watch(),"battery")
        self.active.return_value=[]
        self.assertEqual(self.watch(),"inactive")
        self.power.assert_not_called()

    def test_ac_ends_after_close(self):
        self.assertEqual(self.watch(),"closed")
        self.assertEqual(self.power.call_args_list,[call(True),call(False)])
        self.assertEqual(self.clock.strftime("%H:%M"),"13:20")

    def test_disconnect_and_exception_release_guard(self):
        self.ac.side_effect=[True,True,False]
        self.assertEqual(self.watch(),"power_or_time")
        self.assertEqual(self.power.call_args_list,[call(True),call(False)])
        self.power.reset_mock()
        self.clock-=timedelta(minutes=1)
        self.ac.side_effect=None
        self.active.side_effect=[[[]],OSError("fixture")]
        with self.assertRaises(OSError):
            self.watch()
        self.assertEqual(self.power.call_args_list,[call(True),call(False)])
