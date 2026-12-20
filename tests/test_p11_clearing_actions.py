"""Synthetic entitlement receipts. No account, market or network access."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import unittest

from winter_agents.phase11.clearing import Account
from tests.test_p11_clearing import day, feed, holding, quote


def notice(kind, effective=2, **fields):
    return dict(symbol="A", kind=kind, effective=day(effective), id=f"synthetic-{kind}-{effective}",
                known_on=day(effective-1), confirmed=True, source="synthetic evidence") | fields


def receipt(a, i, *notices, **prices):
    return a.advance(day(i), prices, notices)


class CorporateActions(unittest.TestCase):
    def test_adjusted_basis_never_duplicates_dividends_or_splits(self):
        a, before = holding()
        now = receipt(a, 2, notice("split", ratio=2.),
                      notice("dividend", cash=5., available_on=day(2)), A=quote())
        self.assertEqual(now["positions"], before["positions"])
        self.assertEqual(now["nav"], before["nav"])
        self.assertEqual(now["cash"], before["cash"])
        self.assertEqual([x["status"] for x in a.report()["events"]], ["included_in_adjusted_price"]*2)
        a.submit(day(2), {})
        feed(a, 3)
        s = a.report()["summary"]
        self.assertTrue(s["matched"])
        self.assertAlmostEqual(s["gross"], 0.)

    def test_raw_split_and_dividend_are_applied_to_prior_holders_only(self):
        a, before = holding(basis="raw")
        units = before["positions"]["A"]
        newer = receipt(a, 2, notice("split", ratio=2.),
                        notice("dividend", cash=2., available_on=day(4)), A=quote(49.))
        self.assertAlmostEqual(newer["positions"]["A"], 2*units)
        self.assertAlmostEqual(newer["receivable"], 2*units)
        self.assertAlmostEqual(newer["cash"], before["cash"])
        self.assertAlmostEqual(newer["nav"], before["nav"])
        a.submit(day(2), {})
        sold = feed(a, 3, A=quote(49.))
        self.assertFalse(a.report()["summary"]["matched"])
        self.assertEqual(sold["positions"], {})
        paid = feed(a, 4, symbols=())
        self.assertAlmostEqual(paid["cash"] - sold["cash"], 2 * units)
        self.assertAlmostEqual(paid["nav"], sold["nav"])
        self.assertAlmostEqual(a.report()["closed"][0]["income"], 2*units)
        self.assertTrue(a.report()["summary"]["matched"])
        entrant = Account(basis="raw")
        feed(entrant, 0)
        entrant.submit(day(0), {"A": .25})
        entry = receipt(entrant, 1, notice("dividend", 1, cash=2., available_on=day(1)), A=quote())
        self.assertEqual(entry["accrued"], 0.)

    def test_pending_exit_is_rescaled_for_a_reverse_split(self):
        a, before = holding(basis="raw")
        a.submit(day(1), {})
        final = receipt(a, 2, notice("split", ratio=.2), A=quote(500.))
        self.assertFalse(final["positions"])
        self.assertAlmostEqual(a.report()["closed"][0]["units"], before["positions"]["A"] * .2)
        self.assertAlmostEqual(a.report()["summary"]["gross"], 0.)

    def test_cash_purchase_values_legal_units_using_prior_factor_no_early_use(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .75})
        old = feed(a, 1, A=quote(unit_factor=2.))
        units = old["positions"]["A"] / 2.
        e = notice("cash", cash=230., available_on=day(4))
        announced = receipt(a, 2, e, A=quote(1000., unit_factor=7.))
        self.assertFalse(announced["positions"])
        self.assertEqual(announced["cash"], old["cash"])
        self.assertAlmostEqual(announced["receivable"], units*230.)
        self.assertAlmostEqual(announced["nav"], old["cash"] + units*230.)
        self.assertFalse(a.report()["summary"]["matched"])
        self.assertEqual(a.report()["summary"]["pending_rights"], 1)
        feed(a, 3, symbols=("B",))
        a.submit(day(3), {"B": 1.})
        released = feed(a, 4, symbols=("B",))
        self.assertAlmostEqual(released["released"], units*230.)
        self.assertAlmostEqual(released["receivable"], 0.)
        self.assertLessEqual(a.report()["orders"][-1]["budget"], old["cash"])
        self.assertGreaterEqual(released["cash"], units*230.-1e-8)
        a.submit(day(4), {})
        feed(a, 5, symbols=("B",))
        r = a.report()
        self.assertTrue(r["summary"]["matched"])
        self.assertAlmostEqual(r["summary"]["gross"], units*30. / a.capital)
        self.assertEqual(len([x for x in r["events"] if x["kind"] == "release"]), 1)

    def test_confirmed_cash_with_unknown_release_is_an_unspendable_claim(self):
        a, before = holding()
        row = receipt(a, 2, notice("cash", cash=130., available_on=None))
        self.assertEqual(row["cash"], before["cash"])
        self.assertAlmostEqual(row["receivable"], 130.*before["positions"]["A"])
        self.assertFalse(row["valid"])
        self.assertEqual(row["first_gap"], day(2))
        feed(a, 3, symbols=())
        r = a.report()
        self.assertEqual(r["summary"]["unresolved"], 1)
        self.assertIsNone(r["summary"]["net"])
        self.assertEqual(len(r["receivables"]), 1)

    def test_cancel_predecessor_buy_and_never_invent_successor_position(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .5})
        row = receipt(a, 1, notice("exchange", 1, successor="B", ratio=2.,
                                  tradable_on=day(1)), B=quote())
        self.assertFalse(row["positions"])
        self.assertEqual(row["cash"], a.capital)
        self.assertEqual(a.report()["orders"][0]["reasons"], ["retired"])
        self.assertEqual(a.report()["orders"][0]["symbol"], "A")
        self.assertEqual(a.report()["summary"]["fills"], 0)

    def test_successor_credit_delivery_liquidation_and_fractional_cash_are_distinct(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .6})
        old = feed(a, 1, A=quote(unit_factor=2.))
        entitlement = old["positions"]["A"] / 2. * .317
        shares = math.floor(entitlement)
        amount = old["positions"]["A"]/2.*15. + (entitlement-shares)*123.
        paid = a.report()["orders"][0]
        a.submit(day(1), {})
        action = notice("exchange", successor="B", ratio=.317, cash=15., fraction="cash",
                        fraction_price=123., tradable_on=day(4), available_on=day(5))
        effective = receipt(a, 2, action, B=quote(125., unit_factor=12.))
        self.assertAlmostEqual(effective["positions"]["B"], shares)
        self.assertAlmostEqual(effective["receivable"], amount)
        self.assertEqual(effective["cash"], old["cash"])
        self.assertEqual(effective["ages"]["B"], 2)
        self.assertAlmostEqual(effective["nav"], old["cash"] + amount + shares*125.)
        self.assertTrue(effective["valid"])
        self.assertAlmostEqual(feed(a, 3, symbols=("B",))["positions"]["B"], shares)
        sold = feed(a, 4, B=quote(130.), symbols=("B",))
        self.assertFalse(sold["positions"])
        self.assertAlmostEqual(sold["receivable"], amount)
        self.assertFalse(a.report()["summary"]["matched"])
        end = feed(a, 5, symbols=())
        self.assertAlmostEqual(end["cash"] - sold["cash"], amount)
        r = a.report()
        self.assertTrue(r["summary"]["matched"])
        trade = r["closed"][0]
        self.assertEqual(trade["origin"], "A")
        self.assertEqual(trade["symbol"], "B")
        self.assertEqual(trade["holding_days"], 3)
        self.assertEqual(trade["exit_day"], day(4))
        self.assertAlmostEqual(trade["paid"], paid["notional"] + paid["cost"])
        self.assertAlmostEqual(trade["income"], amount)
        self.assertAlmostEqual(trade["profit"], end["cash"] - a.capital)
        self.assertEqual([leg["day"] for leg in r["orders"] if leg["filled"]], [day(1), day(4)])
        self.assertLess(r["summary"]["max_audit_error"], 1e-6)
        json.dumps(r, allow_nan=False)

    def test_unknown_delivery_is_never_assumed_available(self):
        a, old = holding()
        row = receipt(a, 2, notice("exchange", successor="B", ratio=.5), B=quote(220.))
        self.assertFalse(row["valid"])
        self.assertAlmostEqual(row["exposure"], old["positions"]["A"]*110.)
        a.submit(day(2), {})
        later = feed(a, 3, B=quote(225.), symbols=("B",))
        self.assertIn("B", later["positions"])
        self.assertEqual(later["cash"], old["cash"])
        self.assertIsNone(a.report()["summary"]["net"])
        self.assertEqual(a.report()["summary"]["first_gap"], day(2))

    def test_existing_successor_lots_can_trade_while_new_lots_remain_locked(self):
        a = Account(basis="raw")
        feed(a, 0, symbols=("A", "B"))
        a.submit(day(0), {"A": .3, "B": .2})
        old = feed(a, 1, symbols=("A", "B"))
        a.submit(day(1), {})
        conversion = notice("exchange", successor="B", ratio=.5, tradable_on=day(4))
        now = receipt(a, 2, conversion, B=quote(151.))
        self.assertAlmostEqual(now["positions"]["B"], old["positions"]["A"]*.5)
        self.assertAlmostEqual(a.report()["closed"][0]["units"], old["positions"]["B"])
        feed(a, 3, symbols=("B",))
        feed(a, 4, symbols=("B",))
        r = a.report()
        self.assertTrue(r["summary"]["matched"])
        self.assertEqual([x["origin"] for x in r["closed"]], ["B", "A"])

    def test_exchange_into_adjusted_successor_and_same_day_factor_is_not_observable(self):
        a = Account()
        feed(a, 0)
        a.submit(day(0), {"A": .4})
        old = feed(a, 1, A=quote(unit_factor=2.), B=quote(unit_factor=3.))
        now = receipt(a, 2, notice("exchange", successor="B", successor_basis="adjusted",
                                  ratio=.5, tradable_on=day(2)), B=quote(unit_factor=9.))
        self.assertAlmostEqual(now["positions"]["B"], old["positions"]["A"]/2. * .5 * 3.)
        a.submit(day(2), {})
        feed(a, 3, symbols=("B",))
        self.assertTrue(a.report()["summary"]["matched"])

    def test_known_day_late_unknown_factor_missing_receipt_and_quarantine(self):
        actions = [
            notice("cash", cash=100., source=""),
            notice("cash", cash=100., confirmed=False),
            notice("cash", cash=100., known_on=day(2)),
            notice("cash", cash=100., known_on=day(3), before_open=True),
            notice("cash", cash=100., old_factor=4.),
            notice("cash", cash=None),
            notice("exchange", successor="B", ratio=.2, successor_basis="adjusted"),
            notice("exchange", successor="B", ratio=.2, fraction="cash"),
        ]
        for item in actions:
            with self.subTest(item=item):
                a, old = holding()
                a.submit(day(1), {})
                row = receipt(a, 2, item, A=quote(250.), B=quote(300.))
                self.assertFalse(row["valid"])
                self.assertEqual(row["positions"], old["positions"])
                self.assertEqual(row["cash"], old["cash"])
                self.assertEqual(row["receivable"], 0.)
                self.assertEqual(row["nav"], old["nav"])
                self.assertIsNone(a.report()["summary"]["net"])
                self.assertEqual(a.report()["events"][0]["status"], "frozen")

    def test_halt_resume_and_suspended_exit_is_not_backfilled(self):
        a, old = holding()
        a.submit(day(1), {})
        halt = receipt(a, 2, notice("halt"), A=quote(98.))
        self.assertEqual(halt["cash"], old["cash"])
        self.assertEqual(a.report()["orders"][-1]["reasons"], ["halt"])
        resume = receipt(a, 3, notice("resume", 3), A=quote(120.))
        self.assertEqual(resume["positions"], old["positions"])
        a.submit(day(3), {})
        feed(a, 4)
        self.assertTrue(a.report()["summary"]["matched"])

    def test_unresolved_delisting_not_zeroed_later_cash_does_not_repair_history(self):
        a, old = holding()
        event = receipt(a, 2, notice("delist"))
        self.assertEqual(event["positions"], old["positions"])
        self.assertFalse(event["valid"])
        self.assertEqual(event["cash"], old["cash"])
        settled = receipt(a, 3, notice("liquidation", 3, cash=30., available_on=day(3),
                                      old_factor=1.))
        self.assertFalse(settled["positions"])
        self.assertFalse(settled["valid"])
        self.assertGreater(settled["cash"], old["cash"])
        self.assertIsNone(a.report()["summary"]["net"])

    def test_zero_liquidation_is_explicit_not_an_implicit_recovery(self):
        a, old = holding()
        row = receipt(a, 2, notice("liquidation", cash=0., known_on=day(2), before_open=True))
        self.assertEqual(row["positions"], {})
        self.assertEqual(row["cash"], old["cash"])
        self.assertTrue(a.report()["summary"]["matched"])
        self.assertAlmostEqual(a.report()["summary"]["net"], old["cash"]/a.capital - 1.)

    def test_duplicate_and_wrong_day_actions_cannot_double_count(self):
        a, _ = holding(basis="raw")
        e = notice("dividend", cash=1., available_on=day(2))
        original = deepcopy(e)
        with self.assertRaises(ValueError):
            receipt(a, 2, e, e, A=quote())
        with self.assertRaises(ValueError):
            receipt(a, 2, e | {"effective": day(3)}, A=quote())
        receipt(a, 2, e, A=quote())
        self.assertEqual(e, original)
        with self.assertRaises(ValueError):
            receipt(a, 3, e | {"effective": day(3)}, A=quote())
        self.assertEqual(len([x for x in a.report()["events"] if x["kind"] == "release"]), 1)
