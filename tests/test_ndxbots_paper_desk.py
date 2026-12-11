"""Real SQLite and native plans on a synthetic clock. No network or funded account."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from winter_agents import forward_monitor, ndxbots_agent_scan as scans, ndxbots_paper_desk as native
from winter_agents import ndxbots_intraday_quotes as quotes, news_signal_auto, vibe_paper_desk as desk, vibe_paper_quotes as calendar

FRI, MON, TUE = "2026-12-04", "2026-12-07", "2026-12-08"


class LocalNativeAccount(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.patch(desk, "_db", return_value=Path(tmp.name) / "local.sqlite3")
        original_lock = news_signal_auto._machine_lock
        self.patch(news_signal_auto, "_machine_lock", side_effect=lambda _:original_lock(Path(tmp.name) / "local"))
        self.at = datetime.fromisoformat("2026-12-06T13:00:00").replace(tzinfo=calendar.NY)
        self.patch(desk, "_now", side_effect=lambda:self.at)
        self.patch(native, "_panel", side_effect=self.panel)
        self.patch(scans, "make_preview", side_effect=self.preview)
        self.patch(quotes, "fetch_bars", side_effect=self.bars)
        self.actions = self.patch(quotes, "fetch_actions", side_effect=lambda codes,a,b:{s:{} for s in codes})
        r = desk.create_ndxbots_agent("test-eren")
        self.key = r["id"]
        self.r = native.start(self.key, r["revision"], confirmed=True)

    def patch(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    @staticmethod
    def panel(day, refresh):
        frame = pd.DataFrame([dict(code="US.A", date=pd.Timestamp(day), raw_close=101.)])
        return frame, {"as_of":day}

    def preview(self, record, panel, market, prior, *, account, previous_state):
        day = market["as_of"]
        if day != FRI:
            self.assertLess(previous_state["signal_date"], day)
        legs = ([dict(key="US.A:entry",code="US.A",action="entry",side=1,quantity=0,notional=1000.,
                      prev_close=100.,atr=2.,urgent=False,reason="review")] if day == FRI else [])
        plan = dict(env="SIMULATE",version=1,acc_id=account["acc_id"],signal_date=day,execution_date=calendar.following(day),
                    close_minute=960, max_hold=2,cost_bps=10.,positions=account["positions"],legs=legs)
        return {"result":{"account_basis":"provided","plan":plan}}

    @staticmethod
    def bars(codes, day, *, now):
        opening = calendar.opens(day)
        count = min(int((now - opening).total_seconds() // 60), 390)
        return {s:[dict(at=(opening+timedelta(minutes=i)).isoformat(),open=100.,high=100.,low=100.,close=100.,
                        volume=100,prev_close=100.,split_ratio=1.) for i in range(count)] for s in codes}

    def clock(self, day, clock):
        self.at = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=calendar.NY)

    def test_weekend_open_is_idempotent_and_has_no_orders(self):
        self.assertEqual(self.r["account"]["cash"], 20000)
        self.assertEqual(native.start(self.key,self.r["revision"],confirmed=True)["revision"], self.r["revision"])
        with self.assertRaises(ValueError):
            native.start(self.key,self.r["revision"])
        r = native.update(self.key)
        self.assertEqual(r["journal"], [])
        self.assertEqual(r["pending"]["orders"], [])
        self.assertEqual(r["next_day"], MON)
        self.assertEqual(r["account"]["marked_at"],r["account"]["opened_at"])
        self.assertEqual(native.update(self.key)["revision"], r["revision"])
        self.assertEqual(scans.latest_scan(self.key)["result"]["plan"]["acc_id"], r["account"]["acc_id"])

    def test_confirmation_concurrency_settlement_holdings_and_next_plan(self):
        native.update(self.key)
        self.clock(MON,"10:00:05")
        r = native.update(self.key)
        [order] = r["pending"]["orders"]
        with self.assertRaises(ValueError):
            native.confirm_order(self.key,r["revision"],order["id"])
        self.clock(MON,"10:01:30")
        native.update(self.key)
        confirmed = native.confirm_order(self.key, r["revision"], order["id"], True)
        with self.assertRaises(ValueError):
            native.confirm_order(self.key, confirmed["revision"], order["id"], True)
        with self.assertRaises(ValueError):
            desk.delete_realtime_agent(self.key,confirmed["revision"])
        self.clock(MON,"10:02:59")
        self.assertEqual(native.update(self.key)["journal"],[])
        self.clock(MON,"10:03:10")
        r = native.update(self.key)
        self.assertEqual(r["account"]["positions"],{"US.A":10})
        self.assertEqual(r["account"]["cash"],18999)
        self.assertEqual(len(native.update(self.key)["journal"]),1)
        self.clock(MON,"16:20")
        r = native.update(self.key)
        self.assertEqual(r["account"]["nav"],20009)
        self.assertEqual(r["next_day"],TUE)
        self.assertEqual(r["pending"]["plan"]["positions"],{"US.A":10})
        with desk._conn() as conn:
            archived = conn.execute("SELECT body,digest FROM plans WHERE id=?",("ndxbots-session:"+self.key+":"+MON,)).fetchone()
        self.assertEqual(desk._unpack(archived)["orders"][0]["status"],"filled")
        self.assertEqual(len(r["journal"]),1)
        with self.assertRaises(ValueError):
            desk.delete_realtime_agent(self.key,r["revision"])

        # Tuesday has an existing holding and zero target changes. The timestamp
        # follows the last observed completed bar even if the quote feed is delayed.
        self.clock(TUE,"11:00:47")
        def delayed(codes, day, *, now):
            rows = self.bars(codes,day,now=now - timedelta(minutes=3))
            for series in rows.values():
                series[-1].update(close=105.,high=105.)
            return rows
        with patch.object(quotes, "fetch_bars", side_effect=delayed):
            r = native.update(self.key)
        self.assertEqual(r["account"]["nav"],20049)
        self.assertEqual(datetime.fromisoformat(r["account"]["marked_at"]).strftime("%H:%M:%S"),"10:57:00")
        self.assertEqual(len(r["journal"]),1)

    def test_dividends_shorts_splits_and_replay(self):
        account = dict(actions_through=FRI, cash=20000., positions={"US.A":-2}, marks={"US.A":100.}, distributions=[])
        events = {"US.A":{MON:{"dividend":0.5,"split_ratio":2.}}}
        native._actions(account,events,MON)
        native._actions(account,events,MON)
        self.assertEqual(account["positions"],{"US.A":-4})
        self.assertEqual(account["cash"],19998)
        self.assertEqual(account["nav"],19798)
        self.assertEqual(len(account["distributions"]),1)
        with self.assertRaisesRegex(ValueError,"碎股"):
            native._actions(account,{"US.A":{TUE:{"split_ratio":0.3}}},TUE)

    def test_pause_expires_unsigned_order_and_resume_reuses_the_account(self):
        native.update(self.key)
        self.clock(MON, "10:00:05")
        active = native.update(self.key)
        [unsigned] = active["pending"]["orders"]
        paused = native.pause(self.key, active["revision"])
        self.assertEqual(desk.get(self.key)["state"], "paused")
        with self.assertRaises(ValueError):
            native.confirm_order(self.key, active["revision"], unsigned["id"], confirmed=True)

        self.clock(MON, "16:20")
        with patch.object(native, "update") as advance:
            forward_monitor.run_once(strategy_kind="ndxbots")
            advance.assert_not_called()
        with self.assertRaises(ValueError):
            native.resume(self.key, paused["revision"])
        resumed = native.resume(self.key, paused["revision"], confirmed=True)
        self.assertEqual(resumed["state"], "active")
        self.assertEqual(resumed["account"]["acc_id"], self.r["account"]["acc_id"])
        self.assertEqual(resumed["account"]["cash"], self.r["account"]["cash"])
        forward_monitor.run_once(strategy_kind="ndxbots")
        self.assertFalse(forward_monitor.status(self.key).get("error"))
        latest = desk.get(self.key)
        self.assertEqual(latest["next_day"], TUE)
        self.assertEqual(latest["journal"], [])
        with self.assertRaises(ValueError):
            native.confirm_order(self.key, latest["revision"], unsigned["id"], confirmed=True)

    def test_pause_settles_only_the_approved_order_before_stopping(self):
        def two_legs(*args, **kwargs):
            scan = self.preview(*args, **kwargs)
            legs = scan["result"]["plan"]["legs"]
            legs.append(dict(legs[0], key="US.B:entry", code="US.B"))
            return scan

        with patch.object(scans, "make_preview", side_effect=two_legs):
            native.update(self.key)
        self.clock(MON, "10:00:05")
        active = native.update(self.key)
        [first] = active["pending"]["orders"]
        approved = native.confirm_order(self.key, active["revision"], first["id"], confirmed=True)
        finishing = native.pause(self.key, approved["revision"])
        self.assertEqual(finishing["end_after_fill"], "paused")

        self.clock(MON, "10:02:10")
        forward_monitor.run_once(strategy_kind="ndxbots")
        self.assertFalse(forward_monitor.status(self.key).get("error"))
        settled = desk.get(self.key)
        self.assertEqual(settled["state"], "paused")
        self.assertEqual([row["order_id"] for row in settled["journal"]], [first["id"]])
        self.assertEqual(settled["account"]["positions"], {first["code"]: first["quantity"]})
        remaining = (settled.get("pending") or {}).get("orders", [])
        self.assertFalse(any(order["code"] == "US.B" for order in remaining))
        self.clock(MON, "16:20")
        forward_monitor.run_once(strategy_kind="ndxbots")
        self.assertEqual(desk.get(self.key)["revision"], settled["revision"])

    def test_resume_before_open_keeps_the_plan_but_after_open_skips_missed_session(self):
        prepared = native.update(self.key)
        paused = native.pause(self.key, prepared["revision"])
        self.clock(MON, "09:20")
        resumed = native.resume(self.key, paused["revision"], confirmed=True)
        self.assertEqual(resumed["pending"]["plan"], prepared["pending"]["plan"])
        self.assertFalse(resumed["pending"].get("closed"))
        self.assertEqual(resumed["next_day"], MON)

        paused = native.pause(self.key, resumed["revision"])
        self.clock(MON, "10:00:05")
        native.resume(self.key, paused["revision"], confirmed=True)
        latest = native.update(self.key)
        self.assertTrue(latest["pending"]["closed"])
        self.assertEqual(latest["next_day"], TUE)
        self.assertEqual(latest["pending"]["orders"], [])
        self.assertEqual(latest["journal"], [])

    def test_pause_during_quote_fetch_prevents_a_stale_order_proposal(self):
        active = native.update(self.key)
        self.clock(MON, "10:00:05")

        def pause_before_returning_bars(*args, **kwargs):
            native.pause(self.key, active["revision"])
            return self.bars(*args, **kwargs)

        with patch.object(quotes, "fetch_bars", side_effect=pause_before_returning_bars):
            with self.assertRaises(desk.StaleRevisionError):
                native.update(self.key)
        paused = desk.get(self.key)
        self.assertEqual(paused["state"], "paused")
        self.assertEqual((paused.get("pending") or {}).get("orders", []), [])
        self.assertEqual(paused["journal"], [])
