"""Exercise both maintenance clocks on disposable queues, with no external calls."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from winter_agents import evidence_ops as ops


class Workers(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("socket.socket.connect",side_effect=AssertionError("external action")))

    def job(self,name):
        return next(x for x in ops.snapshot(self.root)["jobs"] if x["name"]==name)

    def test_partial_is_not_success_and_only_clean_poll_recovers(self):
        ops.enable(self.root,["targets"])
        job="targets"
        when=1000
        def complete(value):
            owner=ops.claim(self.root,job,when)
            self.assertIsNotNone(owner)
            self.assertTrue(ops.finish(self.root,job,owner,when,value))
            return ops.snapshot(self.root)["events"][0]["state"]
        self.assertEqual(complete({"waiting":1,"failed":0,"reasons":[]}),"ok")
        for result in [
            {"waiting":1,"reasons":["quant:panel_not_current"],"failed":0},
            {"partial":1},{"failed":1},{"held":1},{"unavailable":1},{"errors":["missing input"]},
            {"error":"source"},{"overdue":1},{"processed":1,"missed":1},{"version_errors":2},
            {"gaps":1},{"problem":"invalid data"},{"processed":1,"reasons":["full:news_unavailable"]},
        ]:
            with self.subTest(result=result):
                when+=900
                self.assertEqual(complete(result),"partial")
                row=self.job(job)
                self.assertEqual(row["last_ok"],1000)
                self.assertEqual(row["due"],when+900)
                self.assertTrue(row["enabled"])
                self.assertEqual(json.loads(row["result"]),dict(result,incomplete=True))
                self.assertNotIn("incomplete",result)
        when+=900
        self.assertEqual(complete({"processed":1,"failed":0,"missed":0,"reasons":[]}),"ok")
        self.assertEqual(self.job(job)["last_ok"],when)

    def test_health_and_inbox_keep_routine_waiting_distinct_from_gaps(self):
        ops.settings(self.root,["inbox","health","filings"])
        normal={"health":{"pending":3,"version_errors":0,"missed":0,"overdue":0,"gaps":0},
                "inbox":{"waiting":1,"processed":0,"errors":[],"overdue":0},
                "filings":{"attempted":0,"partial":0,"unavailable":0,"failed":0}}
        bad={"health":{"pending":1,"version_errors":1},"inbox":{"waiting":1,"overdue":2},
             "filings":{"attempted":1,"partial":1,"failed":0}}
        for data,when in ((normal,1000),(bad,30000)):
            with patch.object(ops,"_run",side_effect=lambda root,name:data[name]),patch.object(ops.time,"time",return_value=when):
                ops.tick(self.root)
            self.assertEqual(ops.snapshot(self.root)["heartbeat"],when)
            for name in data:
                self.assertEqual(self.job(name)["last_ok"],1000)
                state=next(r["state"] for r in ops.snapshot(self.root)["events"] if r["name"]==name)
                self.assertEqual(state,"ok" if when==1000 else "partial")

    def test_default_manual_tick_processes_both_once(self):
        ops.settings(self.root,["targets","public_news","health"])
        calls=[]
        with patch.object(ops,"_run",side_effect=lambda root,n:calls.append(n) or {}):
            ops.tick(self.root)
            ops.tick(self.root)
        self.assertEqual(calls[0],"targets")
        self.assertCountEqual(calls,["health","targets","public_news"])
        self.assertTrue(ops.snapshot(self.root)["heartbeat"])

    def test_only_maintenance_updates_heartbeat_and_obeys_old_leases(self):
        ops.settings(self.root,["targets","health"])
        old=ops.claim(self.root,"targets",100)
        calls=[]
        with patch.object(ops,"_run",side_effect=lambda root,n:calls.append(n) or {}):
            with patch.object(ops.time,"time",return_value=400):
                ops.tick(self.root,lane="targets")
                self.assertIsNone(ops.snapshot(self.root)["heartbeat"])
                self.assertEqual(calls,[])
                ops.tick(self.root,lane="maintenance")
                self.assertEqual(calls,["health"])
            with patch.object(ops.time,"time",return_value=1001):
                ops.tick(self.root,lane="targets")
        self.assertEqual(calls,["health","targets"])
        self.assertEqual(ops.snapshot(self.root)["heartbeat"],400)
        self.assertFalse(ops.finish(self.root,"targets",old,1002,{}))
        self.assertEqual(self.job("targets")["last_ok"],1001)
        self.assertTrue(any(r["state"]=="recovered" for r in ops.snapshot(self.root)["events"]))

    def test_background_workers_run_concurrently_and_manual_poll_cannot_double_claim(self):
        ops.settings(self.root,["public_news","targets"])
        entered={n:threading.Event() for n in ("public_news","targets")}
        release=threading.Event()
        calls=[]
        workers=set()
        def blocked(root,name):
            workers.add(threading.current_thread())
            calls.append(name)
            entered[name].set()
            if not release.wait(10):
                raise RuntimeError("worker timeout")
            return {"processed":1}
        with patch.object(ops,"_run",side_effect=blocked),patch.object(ops,"POLL_SECONDS",.02):
            stop=ops.start(self.root)
            try:
                for flag in entered.values():
                    self.assertTrue(flag.wait(5))
                self.assertEqual(len(workers),2)
                self.assertTrue(ops.snapshot(self.root)["heartbeat"])
                ops.tick(self.root)
                self.assertCountEqual(calls,list(entered))
            finally:
                stop.set()
                release.set()
                for t in list(workers):
                    t.join(5)
                    self.assertFalse(t.is_alive())
        for name in entered:
            self.assertGreater(self.job(name)["last_ok"],0)
            self.assertEqual(self.job(name)["lease"],0)

    def test_no_queue_no_side_effects_and_rate_limit_keeps_full_backoff(self):
        for lane in ("targets","maintenance","all"):
            ops.tick(self.root,lane=lane)
        self.assertFalse(ops.home(self.root).exists())
        with self.assertRaises(ValueError):
            ops.tick(self.root,lane="unknown")
        ops.settings(self.root,["targets"])
        owner=ops.claim(self.root,"targets",100)
        ops.finish(self.root,"targets",owner,101,{"failed":1},error="rate_limit")
        self.assertEqual(self.job("targets")["due"],86501)
        self.assertIsNone(self.job("targets")["last_ok"])
        self.assertEqual(ops.snapshot(self.root)["events"][0]["state"],"retry")
