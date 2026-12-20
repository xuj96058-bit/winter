"""Generated USD examples for the Phase 11 opening auction and journal."""
from copy import deepcopy
from datetime import date, timedelta
import json
import math
import random
import unittest
from unittest.mock import patch

from winter_agents.alpha_lab.phase10.ten_exec_cost import Liquidity
from winter_agents.phase11.clearing import Account


def day(i):
    return (date(2024, 1, 2) + timedelta(days=i)).isoformat()


def quote(mark=100., **changes):
    return dict(open=mark, close=mark, unit_factor=1., dollar_adv=50_000_000.,
                sigma=.01, spread_bps=8., history_day=day(-1)) | changes


def feed(account, idx, symbols=("A",), **overrides):
    return account.advance(day(idx), {s: quote() for s in symbols} | overrides, [])


def holding(weight=.2, **cfg):
    a = Account(**cfg)
    feed(a, 0)
    a.submit(day(0), {"A": weight})
    view = feed(a, 1)
    return a, view


class AuctionTests(unittest.TestCase):
    def test_close_mandates_are_once_only_and_no_implicit_rebalance(self):
        a = Account()
        with self.assertRaises(ValueError):
            a.submit(day(0), {"A": .2})
        first = feed(a, 0)
        self.assertEqual(first["cash"], 100_000.)
        self.assertEqual(first["positions"], {})
        a.submit(day(0), {"A": .25}, reason="entry")
        with self.assertRaises(ValueError):
            a.submit(day(0), {})
        view = feed(a, 1, A=quote(125., close=150.))
        self.assertEqual(view["ages"], {"A": 1})
        self.assertAlmostEqual(view["weights"]["A"], view["positions"]["A"]*150 / view["nav"])
        for i in (2, 3):
            later = feed(a, i, A=quote(200.))
            self.assertEqual(later["positions"], view["positions"])
        self.assertEqual(later["ages"]["A"], 3)
        self.assertFalse(a.report()["summary"]["matched"])
        self.assertIsNone(a.report()["summary"]["net"])
        a.submit(day(3), {}, reason="exit")
        end = feed(a, 4, A=quote(160., close=None))
        report = a.report()
        self.assertTrue(report["summary"]["matched"])
        self.assertEqual([leg["reason"] for leg in report["orders"]], ["entry", "exit"])
        self.assertEqual(report["closed"][0]["holding_days"], 3)
        self.assertAlmostEqual(end["cash"] - a.capital, report["closed"][0]["profit"])
        self.assertEqual(end["positions"], {})
        self.assertAlmostEqual(math.prod(1. + x["net"] for x in report["daily"]) - 1.,
                               report["summary"]["net"])
        self.assertAlmostEqual(report["summary"]["gross"] - report["summary"]["cost"],
                               report["summary"]["net"])

    def test_same_open_sales_cannot_release_their_slots_or_fund_buys(self):
        for limit in (1, 2):
            a, before = holding(.8, max_names=limit)
            a.submit(day(1), {"B": 1.})
            after = feed(a, 2, A=quote(150.), B=quote())
            sale, buy = a.report()["orders"][-2:]
            self.assertEqual((sale["side"], buy["side"]), ("sell", "buy"))
            self.assertLessEqual(buy["notional"] + buy["cost"], before["cash"]+1e-8)
            if limit == 1:
                self.assertIn("no_slot", buy["reasons"])
                self.assertEqual(after["positions"], {})
                feed(a, 3, B=quote())
                self.assertEqual(a.report()["summary"]["fills"], 2)
            else:
                self.assertIn("cash_limited", buy["reasons"])
                self.assertLess(after["weights"]["B"], .25)
            self.assertGreater(after["cash"], 110_000.)

    def test_phase10_quote_cost_parity_and_separate_scenario_liquidity(self):
        rows = {}
        for scenario in ("base", "double", "thin"):
            a = Account(scenario=scenario)
            feed(a, 0)
            a.submit(day(0), {"A": .8})
            feed(a, 1, A=quote(dollar_adv=8_000_000.))
            leg = a.report()["orders"][0]
            rows[scenario] = leg
            reference = Liquidity.settle(a._auction, scenario, 100., 80_000., 0.,
                                         (8_000_000., .01, 8.), 0.)
            for k in ("filled", "cap", "fees", "lagged_sigma", "effective_adv"):
                self.assertEqual(leg[k], reference[k])
        self.assertGreater(rows["double"]["cost"], 1.99 * rows["base"]["cost"])
        self.assertAlmostEqual(rows["thin"]["cap"], 200.)
        self.assertEqual(rows["thin"]["notional"], 20_000.)
        self.assertIn("capacity", rows["thin"]["reasons"])

    def test_capped_sale_retries_old_units_but_unfilled_purchase_expires(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .7})
        feed(a, 1, A=quote(dollar_adv=2_000_000.))
        self.assertEqual(feed(a, 2)["positions"]["A"], 200.)
        self.assertEqual(len(a.report()["orders"]), 1)
        a.submit(day(2), {})
        partial = feed(a, 3, A=quote(dollar_adv=750_000.))
        self.assertEqual(partial["positions"]["A"], 125.)
        final = feed(a, 4)
        self.assertFalse(final["positions"])
        r = a.report()
        self.assertTrue(r["summary"]["matched"])
        self.assertTrue(r["orders"][-1]["retry"])
        self.assertEqual(r["orders"][-1]["signal_day"], day(2))
        self.assertEqual([x["units"] for x in r["closed"]], [75., 125.])
        self.assertAlmostEqual(r["summary"]["turnover"], .4)
        self.assertAlmostEqual(r["summary"]["cost_usd"], -sum(t["profit"] for t in r["closed"]))

    def test_roundoff_dust_does_not_freeze_a_fully_liquidated_lot(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": 1.})
        q = feed(a, 1, A=quote(dollar_adv=500_000.))["positions"]["A"]
        a.submit(day(1), {})
        tiny = math.nextafter(q*10_000, 0.)
        end = feed(a, 2, A=quote(dollar_adv=tiny))
        self.assertFalse(end["positions"])
        self.assertTrue(a.report()["summary"]["matched"])

    def test_missing_auction_and_lookahead_liquidity_never_retry_or_score(self):
        for change in (dict(history_day=day(1)), dict(history_day=day(2)),
                       dict(open=None), dict(sigma=None), dict(dollar_adv=None),
                       dict(spread_bps=None), dict(sigma=float("inf"))):
            with self.subTest(change=change):
                a = Account()
                feed(a, 0)
                a.submit(day(0), {"A": .5})
                bad = feed(a, 1, A=quote(**change))
                later = feed(a, 2)
                self.assertFalse(bad["valid"])
                self.assertFalse(later["valid"])
                self.assertEqual(later["positions"], {})
                self.assertEqual(a.report()["summary"]["first_gap"], day(1))
                self.assertIsNone(a.report()["summary"]["drawdown"])
                self.assertIsNone(a.report()["summary"]["net"])
                self.assertEqual(len(a.report()["orders"]), 1)
                json.dumps(a.report(), allow_nan=False)

    def test_missing_mark_and_missing_exit_preserve_inventory_without_known_return(self):
        a, prev = holding()
        bad = feed(a, 2, A=quote(close=None))
        self.assertFalse(bad["valid"])
        self.assertAlmostEqual(bad["nav"], prev["nav"])
        self.assertEqual(bad["first_gap"], day(2))
        a.submit(day(2), {})
        failed = feed(a, 3, A=quote(open=None, close=110.))
        self.assertEqual(failed["cash"], prev["cash"])
        self.assertEqual(failed["positions"], prev["positions"])
        after = feed(a, 4, A=quote(250.))
        self.assertEqual(after["positions"], prev["positions"])
        self.assertIsNone(after["net"])
        a.submit(day(4), {})
        feed(a, 5)
        self.assertEqual(a.report()["summary"]["unresolved"], 0)
        self.assertFalse(a.report()["summary"]["matched"])

    def test_no_lookahead_same_auction_cash_or_other_name_gap(self):
        def buy(opening, close, factor):
            a = Account()
            feed(a, 0, symbols=("A", "B"))
            a.submit(day(0), {"A": .7, "B": .3})
            feed(a, 1, A=quote(opening, close=close, unit_factor=factor), B=quote())
            return a.report()["orders"]
        base = buy(100., 100., 1.)
        self.assertEqual(base, buy(100., 900., 10.))
        missing = buy(None, 100., 1.)
        self.assertEqual(base[1], missing[1])
        self.assertEqual(missing[1]["budget"], 30_000.)

    def test_reject_invalid_input_and_return_independent_snapshots(self):
        for cfg in (dict(capital=-1), dict(scenario="live"), dict(basis="mixed"), dict(max_names=True)):
            with self.assertRaises(ValueError):
                Account(**cfg)
        a = Account(max_names=1)
        v = feed(a, 0)
        with self.assertRaises(ValueError):
            feed(a, 0)
        for target in ({"A": -.2}, {"A": .1, "B": .2}, {"A": 1.1}, {"A": True}, {"A": math.nan}):
            with self.assertRaises(ValueError):
                a.submit(day(0), target)
        target = {"A": .25}
        a.submit(day(0), target)
        target["A"] = .5
        v["cash"] = 3.
        feed(a, 1)
        one = a.report()
        self.assertEqual(one["daily"][0]["cash"], a.capital)
        self.assertEqual(one["orders"][0]["budget"], 25_000.)
        one["orders"].clear()
        self.assertEqual(len(a.report()["orders"]), 1)

    def test_independent_journal_detects_inconsistent_fill_fee(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .1})
        actual = a._fill
        def tamper(*args, **kwargs):
            row = actual(*args, **kwargs)
            row["fees"]["commission"] += .1
            return row
        with patch.object(a, "_fill", side_effect=tamper), self.assertRaises(ArithmeticError):
            feed(a, 1)

    def test_randomized_rotations_liquidity_and_fifo_reconcile(self):
        for scenario in ("base", "double", "thin"):
            rng = random.Random(2736)
            a = Account(scenario=scenario, max_names=4)
            for i in range(160):
                prices = {s: quote(rng.uniform(60, 140), close=rng.uniform(65, 135),
                                   dollar_adv=rng.uniform(2e5, 5e6), sigma=rng.uniform(.005, .04),
                                   history_day=day(i-1)) for s in "ABCDEFG"}
                original = deepcopy(prices)
                v = a.advance(day(i), prices, [])
                self.assertEqual(original, prices)
                self.assertTrue(v["valid"])
                self.assertGreaterEqual(v["cash"], 0.)
                self.assertLessEqual(len(v["positions"]), 4)
                self.assertAlmostEqual(v["cash"] + v["exposure"] + v["receivable"], v["nav"])
                if not i % 3:
                    a.submit(day(i), {s: rng.uniform(.03, .25) for s in rng.sample(list("ABCDEFG"), 4)})
            feed(a, 160, symbols=tuple("ABCDEFG"))
            a.submit(day(160), {})
            feed(a, 161, symbols=tuple("ABCDEFG"))
            r = a.report()
            self.assertTrue(r["summary"]["matched"])
            self.assertLess(r["summary"]["max_audit_error"], 1.e-6)
            self.assertAlmostEqual(sum(t["profit"] for t in r["closed"]) / a.capital, r["summary"]["net"])
            self.assertAlmostEqual(sum(o["cost"] for o in r["orders"]), r["summary"]["cost_usd"])
            self.assertAlmostEqual(sum(o["notional"] for o in r["orders"]), r["summary"]["turnover_usd"])
            json.dumps(r, allow_nan=False)
