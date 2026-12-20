"""Only offline issuer metadata and synthetic marks enter these tests."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from winter_agents.phase11.clearing import Account
from winter_agents.phase11.clearing_history import calendar, catalog
from tests.test_p11_clearing import quote


def position(symbol, first, second, factor=1.):
    a = Account()
    a.advance(first, {symbol: quote(history_day="2010-01-01")})
    a.submit(first, {symbol: .2})
    old = a.advance(second, {symbol: quote(history_day=first, unit_factor=factor)})
    return a, old


class HistoryTests(unittest.TestCase):
    def test_full_catalog_is_json_portable_point_in_time_and_immutable_by_callers(self):
        rows = catalog()
        original = deepcopy(rows)
        self.assertEqual(json.loads(json.dumps(rows, allow_nan=False)), original)
        self.assertEqual(len(set(x["id"] for x in rows)), len(rows))
        for x in rows:
            with self.subTest(event=x["id"]):
                self.assertTrue(x["reason"] and x["confirmed"])
                self.assertEqual(x["source"], x["references"][0])
                for ref in x["references"]:
                    u = urlparse(ref)
                    self.assertTrue(u.netloc and u.scheme == "https")
                self.assertLessEqual(x["legal_effective"], x["effective"])
                self.assertLessEqual(x["known_on"], x["effective"])
                self.assertLess(date.fromisoformat(x["effective"]).weekday(), 5)
                if x["known_on"] == x["effective"]:
                    self.assertTrue(x["before_open"])
                    self.assertLess(x["published_et"], "09:30:00")
                if "cash" in x:
                    self.assertIsNone(x["available_on"])
                if x["kind"] == "exchange":
                    self.assertEqual(x["successor_basis"], "raw")
                    self.assertEqual(x["fraction"], "keep")
                    self.assertIsNone(x["tradable_on"])
                    self.assertGreater(x["ratio"], 0.)
        rows[0]["references"].clear()
        self.assertEqual(catalog(), original)

    def test_historical_symbols_and_renames_do_not_rewrite_the_universe(self):
        days = ["2017-08-29", "2017-09-01", "2017-09-13", "2025-11-11"]
        self.assertEqual(calendar(["SPLS", "WFM", "DOW", "FI", "FISV", "COF"], days), {})
        old = calendar(["SPLS~201709", "WFM~201708", "DOW~201708"], days)
        self.assertEqual(old["2017-08-29"][0]["cash"], 42.)
        self.assertEqual(old["2017-09-01"][0]["successor"], "DWDP")
        self.assertEqual(old["2017-09-13"][0]["cash"], 10.25)
        note = next(x for x in catalog() if x["symbol"] == "FISV")
        self.assertTrue(note["metadata_only"])
        self.assertEqual((note["old_symbol"], note["new_symbol"]), ("FI", "FISV"))

    def test_neither_unknown_nor_late_disclosure_can_claim_earlier_open(self):
        row = next(x for x in catalog() if x["symbol"] == "DRE")
        for change in (dict(confirmed=False), dict(known_on="2022-10-04"), dict(before_open=False),
                       dict(published_et="09:30:00"), dict(published_et="invalid"), dict(published_et=None)):
            with patch("winter_agents.phase11.clearing_history.catalog", return_value=[row | change]):
                with self.assertRaises(ValueError):
                    calendar(["DRE"], ["2022-10-03"])
        for sessions in (["2017-09-01"] * 2, ["2017-09-01", "2017-08-29"], ["date"]):
            with self.assertRaises(ValueError):
                calendar(["DRE"], sessions)
        self.assertEqual(calendar(["DRE"], ["2022-10-04"]), {})
        for published in ("09:30:00", "09:30:01", "16:00:00", "invalid"):
            a, old = position("DRE", "2022-09-29", "2022-09-30")
            v = a.advance("2022-10-03", {}, [row | dict(published_et=published)])
            self.assertEqual(v["positions"], old["positions"])
            self.assertFalse(v["valid"])
            self.assertEqual(a.report()["events"][0]["reason"], "unconfirmed_action")

    def test_locked_cash_or_exchange_is_a_stop_even_with_confirmed_terms(self):
        for symbol, first, last, day in (("SPLK", "2024-03-14", "2024-03-15", "2024-03-18"),
                                        ("DRE", "2022-09-29", "2022-09-30", "2022-10-03")):
            with self.subTest(symbol=symbol):
                a, old = position(symbol, first, last)
                a.submit(last, {})
                action = calendar([symbol], [day])[day][0]
                action.update(locked=True, available_on=day, tradable_on=day)
                self.assertTrue(action["confirmed"])
                row = a.advance(day, {symbol: quote(100.), "PLD": quote(100.)}, [action])
                self.assertFalse(row["valid"])
                self.assertEqual(row["positions"], old["positions"])
                self.assertEqual(row["cash"], old["cash"])
                self.assertEqual(row["receivable"], 0.)
                event = a.report()["events"][0]
                self.assertEqual(event["reason"], "locked_action")
                self.assertEqual(event["source_reason"], action["reason"])

    def test_verified_primary_prices_ratios_and_effective_opens(self):
        rows = {x["symbol"]: x for x in catalog() if x["kind"] in ("exchange", "cash")}
        for symbol, expected in {"CERN": 95., "CTXS": 104., "ATVI": 95.,
                                 "SPLK": 157., "K": 83.50}.items():
            self.assertEqual(rows[symbol]["cash"], expected)
        for s, (target, rate, day) in {
            "DISCK": ("WBD", 1., "2022-04-11"), "DRE": ("PLD", .475, "2022-10-03"),
            "PBCT": ("MTB", .118, "2022-04-04"), "DFS": ("COF", 1.0192, "2025-05-19"),
        }.items():
            self.assertEqual((rows[s]["successor"], rows[s]["ratio"], rows[s]["effective"]),
                             (target, rate, day))

    def test_strict_cash_is_a_locked_right_and_conditional_does_not_shorten_lag(self):
        days = ["2023-10-13", "2023-10-16", "2023-10-17", "2023-10-18", "2023-10-19", "2023-10-20"]
        short = calendar(["ATVI"], days[:-1], conditional=True)
        self.assertIsNone(short[days[0]][0]["available_on"])
        for conditional in (False, True):
            a, old = position("ATVI", "2023-10-11", "2023-10-12", factor=2.)
            events = calendar(["ATVI"], days, conditional=conditional)
            rights = old["positions"]["ATVI"] * 95. / 2.
            for i, day in enumerate(days):
                row = a.advance(day, {}, events.get(day, ()))
                self.assertFalse(row["positions"])
                released = rights if i == 5 and conditional else 0.
                self.assertAlmostEqual(row["cash"], old["cash"] + released)
                self.assertAlmostEqual(row["receivable"], rights - released)
                self.assertEqual(row["valid"], conditional)
            self.assertEqual(a.report()["summary"]["matched"], conditional)
            self.assertEqual(a.report()["summary"]["first_gap"], None if conditional else days[0])

    def test_halted_predecessor_only_uses_documented_last_factor_never_repairs_missing_nav(self):
        days = ["2022-09-30", "2022-10-03", "2022-10-04", "2022-10-05", "2022-10-06",
                "2022-10-07", "2022-10-10"]
        for held_through in ("2022-09-29", "2022-09-28"):
            a, old = position("CTXS", "2022-09-27", held_through, 2.)
            events = calendar(["CTXS"], days, conditional=True)
            self.assertEqual(events[days[0]][0]["kind"], "halt")
            self.assertNotIn("cash", events[days[0]][0])
            self.assertEqual(events[days[1]][0]["published_et"], "09:30:00")
            halt = a.advance(days[0], {}, events[days[0]])
            self.assertFalse(halt["valid"])
            self.assertEqual(halt["receivable"], 0.)
            for day in days[1:]:
                last = a.advance(day, {}, events.get(day, ()))
            cash = old["positions"]["CTXS"] * 52. if held_through == "2022-09-29" else 0.
            self.assertAlmostEqual(last["cash"], old["cash"] + cash)
            self.assertEqual(bool(last["positions"]), not bool(cash))
            summary = a.report()["summary"]
            self.assertFalse(summary["matched"])
            self.assertIsNone(summary["net"])
            self.assertEqual(summary["first_gap"], days[0])

    def test_delivery_is_separate_from_exchange_entitlement_and_old_order(self):
        days = ["2022-04-11", "2022-04-12", "2022-04-13"]
        a, old = position("DISCK", "2022-04-07", "2022-04-08", factor=2.)
        events = calendar(["DISCK"], days, conditional=True)
        self.assertEqual(events[days[0]][0]["tradable_on"], days[2])
        self.assertIsNone(calendar(["DISCK"], days[:2], conditional=True)[days[0]][0]["tradable_on"])
        a.submit("2022-04-08", {})
        units = old["positions"]["DISCK"] / 2.
        for i, day in enumerate(days):
            view = a.advance(day, {"WBD": quote(201., history_day="2022-04-08")}, events.get(day, ()))
            self.assertAlmostEqual(view["positions"].get("WBD", 0.), units if i != 2 else 0.)
        report = a.report()
        self.assertTrue(report["summary"]["matched"])
        self.assertEqual(report["closed"][0]["origin"], "DISCK")
        self.assertEqual(len([r for r in report["orders"] if r["filled"] and r["side"] == "sell"]), 1)

    def test_mixed_exchange_has_two_independent_release_clocks(self):
        days = ["2015-06-30", "2015-07-01", "2015-07-02", "2015-07-06", "2015-07-07", "2015-07-08"]
        a, old = position("TEG~201506", "2015-06-26", "2015-06-29")
        events = calendar(["TEG~201506"], days, conditional=True)
        terms = events[days[0]][0]
        self.assertEqual((terms["tradable_on"], terms["available_on"]), (days[2], days[5]))
        a.submit("2015-06-29", {})
        for i, day in enumerate(days):
            v = a.advance(day, {"WEC": quote(73., history_day="2015-06-29")}, events.get(day, ()))
            self.assertAlmostEqual(v["receivable"], old["positions"]["TEG~201506"] * 18.58 if i < 5 else 0.)
            self.assertEqual(bool(v["positions"]), i < 2)
            self.assertEqual(a.report()["summary"]["matched"], i == 5)

    def test_unpriced_contingent_rights_never_become_spendable(self):
        for strict in (True, False):
            a, old = position("WBA", "2025-08-26", "2025-08-27")
            a.submit("2025-08-27", {})
            events = calendar(["WBA"], ["2025-08-28"], conditional=not strict)
            v = a.advance("2025-08-28", {"WBA": quote(11.45)}, events["2025-08-28"])
            self.assertFalse(v["valid"])
            self.assertEqual(v["cash"], old["cash"])
            self.assertEqual(v["positions"], old["positions"])
            self.assertEqual(v["receivable"], 0.)
            event = a.report()["events"][-1]
            self.assertTrue(event["locked"])
            self.assertIn("DAP", event["reason"])
            self.assertTrue(event["references"])

    def test_every_registered_entitlement_balances_with_synthetic_cash_and_inventory(self):
        # Generated sessions deliberately do not model exchange holidays. This
        # validates the supplied-session clock, not an external market calendar.
        for terms in catalog():
            if terms["kind"] in ("halt", "rename"):
                continue
            symbol = terms["symbol"]
            opening = date.fromisoformat(terms["effective"])
            old_day = date.fromisoformat(terms["last_trade"]) if terms.get("last_trade") else opening - timedelta(days=1)
            days = [(opening + timedelta(days=j)).isoformat() for j in range(7)]
            for conditional in (False, True):
                with self.subTest(event=terms["id"], conditional=conditional):
                    a, old = position(symbol, (old_day - timedelta(days=1)).isoformat(),
                                      old_day.isoformat(), 2.)
                    a.submit(old_day.isoformat(), {})
                    events = calendar([symbol], days, conditional=conditional)
                    self.assertIn(days[0], events)
                    for i, day in enumerate(days):
                        q = ({terms["successor"]: quote(100., history_day=old_day.isoformat())}
                             if "successor" in terms else {})
                        view = a.advance(day, q, events.get(day, ()))
                        if i == 0 and "successor" in terms:
                            expected = old["positions"][symbol] / 2. * terms["ratio"]
                            self.assertAlmostEqual(view["positions"][terms["successor"]], expected)
                        if i == 0 and "cash" in terms:
                            self.assertAlmostEqual(view["receivable"], old["positions"][symbol] / 2. * terms["cash"])
                    result = a.report()
                    summary = result["summary"]
                    self.assertEqual(summary["matched"], conditional and not terms["locked"])
                    self.assertLess(summary["max_audit_error"], 1e-7)
                    if summary["matched"]:
                        self.assertAlmostEqual(summary["net"] * a.capital, sum(x["profit"] for x in result["closed"]))
                    else:
                        self.assertIsNone(summary["net"])
                    json.dumps(result, allow_nan=False)
