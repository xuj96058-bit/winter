"""Synthetic regular-session quotes, native NDXBots instructions and a local-only ledger."""
from datetime import datetime, timedelta
from unittest import TestCase

from winter_agents import ndxbots_local_execution as execution
from winter_agents import vibe_paper_quotes as trading_days


def at(clock):
    return datetime.fromisoformat("2026-12-07T" + clock).replace(tzinfo=trading_days.NY)


def entry(code, side, budget):
    return dict(key=code + ":entry", code=code, action="entry", side=side, quantity=0,
                notional=budget, prev_close=100., atr=10., urgent=False, reason="ordinary_review")


def record(legs, positions=None):
    positions = dict(positions or {})
    plan = dict(version=1, env="SIMULATE", acc_id=123, signal_date="2026-12-04",
                execution_date="2026-12-07", close_minute=960, max_hold=2, cost_bps=10.,
                gross=1., effective_gross=1., reduction_targets={}, positions=positions, legs=legs)
    account = dict(acc_id=123, cash=20000., positions=positions.copy(), marks={s: 100. for s in positions})
    execution.mark_nav(account)
    return dict(id="test-local-account", candidate={"id": "PS-local-ndx"}, account=account,
                journal=[], pending=execution.new_session(plan))


def observe(book, clock, *, prices=None, overrides=None):
    now = at(clock)
    bars = {}
    for leg in book["pending"]["plan"]["legs"]:
        code = leg["code"]
        opening = (prices or {}).get(code, 100.)
        bar_time = at("09:30")
        rows = []
        while bar_time + timedelta(minutes=1) <= now:
            bar = dict(at=bar_time.isoformat(), open=opening, high=opening, low=opening,
                       close=opening, volume=100, prev_close=100.)
            bar.update((overrides or {}).get((code, bar_time.strftime("%H:%M")), {}))
            rows.append(bar)
            bar_time += timedelta(minutes=1)
        bars[code] = rows
    execution.tick(book, bars, now)
    return book["pending"]["orders"]


def approve(ticket, clock):
    ticket.update(status="approved", approved_at=at(clock).isoformat())


class LocalExecution(TestCase):
    def test_two_sides_require_separate_confirmations_then_each_fills_once(self):
        book = record([entry("US.L", 1, 1000.), entry("US.S", -1, 500.)])
        self.assertEqual(observe(book, "09:59"), [])
        tickets = observe(book, "10:00")
        self.assertEqual([(o["code"], o["side"], o["quantity"], o["status"]) for o in tickets],
                         [("US.S", "SELL", 5, "awaiting_confirmation")])
        observe(book, "10:01")
        self.assertEqual(book["journal"], [])
        approve(tickets[0], "10:01:20")
        observe(book, "10:02")
        self.assertEqual(book["account"]["positions"], {})
        observe(book, "10:03")
        self.assertEqual(book["account"]["positions"], {"US.S": -5})
        self.assertAlmostEqual(book["account"]["cash"], 20499.5)
        self.assertEqual([(o["code"], o["status"]) for o in tickets],
                         [("US.S", "filled"), ("US.L", "awaiting_confirmation")])
        approve(tickets[1], "10:03:10")
        observe(book, "10:05")
        observe(book, "10:05")
        self.assertEqual([(j["code"], j["quantity"], j["filled_at"]) for j in book["journal"]],
                         [("US.S", 5, at("10:02").isoformat()), ("US.L", 10, at("10:04").isoformat())])
        self.assertEqual(book["account"]["positions"], {"US.S": -5, "US.L": 10})
        self.assertAlmostEqual(book["account"]["cash"], 19498.5)
        self.assertAlmostEqual(book["account"]["nav"], 19998.5)

    def test_gap_splits_entry_and_atr_limit_enforces_price_and_volume(self):
        book = record([entry("US.L", 1, 1000.)])
        prices = {"US.L": 102.}
        tickets = observe(book, "10:00", prices=prices)
        self.assertEqual((tickets[0]["phase"], tickets[0]["quantity"]), ("initial", 4))
        approve(tickets[0], "10:00:20")
        observe(book, "10:02", prices=prices)
        limit = tickets[1]
        self.assertEqual((limit["phase"], limit["quantity"], limit["limit_price"], limit["status"]),
                         ("atr_limit", 5, 100., "awaiting_confirmation"))
        approve(limit, "10:02:20")
        special = {("US.L", "10:02"): dict(low=99.),
                   ("US.L", "10:03"): dict(low=99., volume=0),
                   ("US.L", "10:05"): dict(open=99., low=98., high=103., close=102.)}
        observe(book, "10:05", prices=prices, overrides=special)
        self.assertEqual(book["account"]["positions"], {"US.L": 4})
        observe(book, "10:06", prices=prices, overrides=special)
        self.assertEqual([(j["quantity"], j["price"]) for j in book["journal"]], [(4, 102.), (5, 99.)])
        self.assertAlmostEqual(book["account"]["cash"], 20000. - 903. * 1.001)
        self.assertAlmostEqual(book["account"]["nav"], book["account"]["cash"] + 9*102.)

    def test_confirmed_cover_closes_short_and_unapproved_cover_expires(self):
        exit_leg = dict(key="US.S:exit", code="US.S", action="exit", side=-1, quantity=3,
                        notional=0., prev_close=100., atr=0., urgent=False, reason="ordinary_review")
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed):
                book = record([exit_leg], {"US.S": -3})
                self.assertEqual(observe(book, "09:44"), [])
                ticket, = observe(book, "09:45")
                self.assertEqual((ticket["side"], ticket["action"], ticket["quantity"]), ("BUY", "exit", 3))
                if confirmed:
                    approve(ticket, "09:45:12")
                    observe(book, "09:47")
                    self.assertEqual(book["account"]["positions"], {})
                    self.assertAlmostEqual(book["account"]["cash"], 20000. - 300.3)
                    self.assertAlmostEqual(book["account"]["nav"], book["account"]["cash"])
                else:
                    observe(book, "16:00")
                    self.assertEqual(book["journal"], [])
                    self.assertEqual(ticket["status"], "expired")
                    self.assertEqual(book["account"]["positions"], {"US.S": -3})
