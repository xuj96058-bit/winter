"""Isolated macro account and quote clock. No hosted model, market network or live ledger."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import macro_paper as macro, vibe_paper_desk as desk


class MacroPaper(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mock(desk, "_db", return_value=Path(tmp.name) / "accounts.sqlite3")
        self.now = datetime.fromisoformat("2026-12-07T14:25:00+00:00")
        self.mock(desk, "_now", side_effect=lambda: self.now)
        self.bars, self.actions = [], {}
        self.mock(macro, "_market", side_effect=lambda *args: (self.bars, self.actions))
        row = macro.create()
        self.key = row["id"]
        self.start = macro.start(self.key, row["revision"], confirmed=True)["authorized_at"]
        self.terms = dict(idea_id="news-1", symbol="TLT", side="buy", entry_limit=100, stop_loss=95,
                          take_profit=110, weight_pct=40, expires_at=self.now+timedelta(days=2),
                          thesis="A dated macro idea", evidence=[{"id": "ref1", "url": "https://example.org/fed"}],
                          epoch=self.start)

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def plan(self, **kwargs):
        return macro.submit_plan(self.key, **(self.terms | kwargs))

    def tick(self, minute, op=100., hi=103., lo=99., close=101., vol=1000, day="2026-12-07"):
        self.now = datetime.fromisoformat(f"{day}T14:{minute+1:02d}:03+00:00")
        self.bars = [dict(at=f"{day}T14:{minute:02d}:00+00:00", open=op, high=hi, low=lo, close=close, volume=vol)]
        return macro.update(self.key)

    def test_exclusive_account_roster_and_auto_fill_take_profit(self):
        self.assertEqual(macro.create()["id"], self.key)
        [roster] = desk.realtime_records()
        self.assertEqual((roster["strategy_kind"], roster["agent_name"]), ("macro", "宏觀投資交易員"))
        p = self.plan()
        self.assertEqual(p["weight_pct"], macro.MAX_WEIGHT_PCT)
        self.assertEqual(p, self.plan())
        rec = self.tick(30)
        [buy] = rec["journal"]
        self.assertEqual((buy["price"], buy["reason"], buy["side"]), (100., "entry_limit", "buy"))
        self.assertEqual(rec["account"]["positions"]["TLT"], p["quantity"])
        self.assertEqual(macro.update(self.key)["revision"], rec["revision"])
        self.assertEqual(self.plan(), rec["macro_plans"][0])
        rec = self.tick(31, op=111., hi=112., lo=109., close=111.)
        self.assertEqual(rec["account"]["positions"], {})
        [_, sell] = rec["journal"]
        self.assertEqual((sell["price"], sell["reason"]), (111., "take_profit"))
        self.assertAlmostEqual(rec["account"]["cash"] - macro.INITIAL_CASH, sell["realized_pnl"])
        self.assertAlmostEqual(rec["account"]["nav"], rec["account"]["cash"])

    def test_stop_on_gap_adverse_ambiguous_bar_and_limit_entry_time(self):
        self.plan()
        rec = self.tick(30, op=108., hi=111., lo=99., close=102.)
        self.assertEqual(len(rec["journal"]), 1)  # high could precede entry
        rec = self.tick(31, op=100., hi=112., lo=93., close=96.)
        self.assertEqual(rec["journal"][-1]["price"], 95.)
        self.assertEqual(rec["journal"][-1]["reason"], "stop_loss")
        self.plan(idea_id="different")
        self.tick(33)
        rec = self.tick(34, op=80., hi=82., lo=79., close=81.)
        self.assertEqual(rec["journal"][-1]["price"], 80.)

    def test_intra_minute_liquidity_cannot_erase_triggered_protection(self):
        self.plan()
        r = self.tick(30, op=102., hi=105., lo=93., close=94., vol=2)
        self.assertEqual(len(r["journal"]), 1)
        self.assertTrue(r["macro_plans"][0]["stop_triggered"])
        r = self.tick(31, op=94., hi=96., lo=93., close=95., vol=1)
        self.assertEqual(r["account"]["positions"], {"TLT": 1})
        r = self.tick(32, op=98., hi=102., lo=97., close=101.)
        self.assertEqual([f["price"] for f in r["journal"]], [100., 94., 98.])
        self.assertEqual(r["account"]["positions"], {})

    def test_last_regular_minute_can_settle_once_and_after_hours_cannot_open(self):
        self.plan()
        self.now = datetime.fromisoformat("2026-12-07T21:00:07+00:00")
        self.bars = [dict(at="2026-12-07T20:59:00+00:00", open=100., high=102., low=99., close=101., volume=100)]
        rec = macro.update(self.key)
        self.assertEqual(len(rec["journal"]), 1)
        self.plan(idea_id="after-close", symbol="XLV")
        self.now += timedelta(hours=1)
        with patch.object(macro, "_market", side_effect=AssertionError):
            rec = macro.update(self.key)
        self.assertEqual(len(rec["journal"]), 1)
        self.assertEqual(rec["macro_plans"][-1]["status"], "pending")

    def test_precreation_stale_future_bars_expiry_and_no_volume(self):
        self.now = self.now.replace(minute=31, second=15)
        self.plan(expires_at=self.now + timedelta(minutes=5))
        rec = self.tick(31)
        self.assertFalse(rec["journal"])  # started partway through the quote minute
        rec = self.tick(32, vol=0)
        self.assertFalse(rec["journal"])
        self.now = self.now.replace(minute=36, second=1)
        self.bars[0]["at"] = self.now.replace(minute=31, second=0).isoformat()
        self.assertFalse(macro.update(self.key)["journal"])
        self.bars[0]["at"] = self.now.replace(minute=37, second=0).isoformat()
        self.assertFalse(macro.update(self.key)["journal"])
        self.now = self.now.replace(minute=37)
        self.assertEqual(macro.update(self.key)["macro_plans"][0]["status"], "expired")

    def test_pause_and_stale_research_resume(self):
        self.plan()
        self.tick(30)
        r = desk.get(self.key)
        r = macro.pause(self.key, r["revision"])
        self.assertEqual(self.tick(31, op=85., hi=86., lo=84., close=85.)["journal"], r["journal"])
        self.now += timedelta(seconds=5)
        r = macro.resume(self.key, r["revision"], confirmed=True)
        with self.assertRaisesRegex(ValueError, "研究期間"):
            self.plan(idea_id="old-research", symbol="SPY")
        self.assertEqual(macro.update(self.key)["journal"], r["journal"])
        self.assertEqual(self.tick(33, op=96., hi=97., lo=94., close=95.)["journal"][-1]["reason"], "stop_loss")

    def test_explicit_exit_cash_budget_and_sell_requirements(self):
        with self.assertRaises(ValueError):
            self.plan(side="sell")
        self.plan()
        self.tick(30)
        with self.assertRaises(ValueError):
            self.plan(idea_id="duplicate-holding")
        self.plan(idea_id="exit", side="sell", entry_limit=104, stop_loss=None, take_profit=None, weight_pct=None)
        r = self.tick(32, op=104.5, hi=106., lo=102., close=103.)
        self.assertEqual(r["journal"][-1]["reason"], "strategy_exit")
        self.assertEqual(r["macro_plans"][1]["status"], "filled")
        self.assertEqual(r["account"]["positions"], {})

    def test_actions_processed_once_before_next_price(self):
        self.plan()
        r = self.tick(30)
        old = r["account"]
        n = old["positions"]["TLT"]
        self.actions = {"2026-12-08": {"split_ratio": 2., "dividend": 0.4}}
        r = self.tick(30, op=50., hi=51., lo=49.5, close=50.5, day="2026-12-08")
        self.assertEqual(r["account"]["positions"]["TLT"], n*2)
        self.assertAlmostEqual(r["account"]["cash"], old["cash"] + n*2*0.4)
        self.assertEqual(r["macro_plans"][0]["stop_loss"], 47.5)
        self.assertEqual(len(macro.update(self.key)["account"]["distributions"]), 1)

    def test_risk_budget_and_cash_are_applied_to_concurrent_ideas(self):
        plans = [self.plan(idea_id=s, symbol=s, stop_loss=99., weight_pct=90) for s in ("TLT", "SPY", "QQQ", "XLE")]
        self.assertTrue(all(p["quantity"] == 69 for p in plans))
        r = self.tick(30, lo=99.5)
        self.assertGreaterEqual(r["account"]["cash"], 0.)
        self.assertEqual(sum(r["account"]["positions"].values()), 199)

    def test_quote_error_keeps_order_pending(self):
        with patch.object(macro, "_market", side_effect=ValueError("bad feed")):
            self.plan()
            with self.assertRaisesRegex(ValueError, "bad feed"):
                self.tick(30)
            self.assertEqual(desk.get(self.key)["journal"], [])
        self.assertEqual(self.tick(31)["journal"][0]["reason"], "entry_limit")


class MacroResearchReference(TestCase):
    def test_latest_daily_cutoff_and_live_session_freshness(self):
        fri = datetime.fromisoformat("2026-12-04T14:30:00+00:00")
        mon = fri + timedelta(days=3)
        available = [fri - timedelta(days=1), fri]
        daily = {"timestamp": [int(t.timestamp()) for t in available],
                 "indicators": {"quote": [{"high": [100., 103.], "low": [97., 98.], "close": [98., 100.]}]}}
        minute = {"timestamp": [int(mon.timestamp())], "indicators": {"quote": [
            {"open": [109.], "high": [111.], "low": [108.], "close": [110.], "volume": [200]}]}}
        with patch.object(macro, "_macro_chart", side_effect=lambda s, a, b, i: daily if i == "1d" else minute):
            before = macro.reference("TLT", now=mon - timedelta(minutes=1))
            self.assertEqual((before["price_type"], before["price"]), ("regular_daily_close", 100.))
            with self.assertRaises(ValueError):
                macro.reference("TLT", now=mon + timedelta(seconds=30))
            live = macro.reference("TLT", now=mon + timedelta(minutes=1))
            self.assertEqual((live["price_type"], live["price"], live["previous_close"]),
                             ("regular_minute_close", 110., 100.))
            self.assertEqual(macro._timestamp(live["as_of"]), mon + timedelta(minutes=1))
            with self.assertRaisesRegex(ValueError, "盤中"):
                macro.reference("TLT", now=mon + timedelta(minutes=6))
