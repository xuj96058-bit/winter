"""Adversarial tests for cross-sections, delayed liquidation and worker checks."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

import numpy as np

from winter_agents import qlib_portfolio_data, ten_qlib_worker
from winter_agents.alpha_lab.phase10 import ten_attr_books as accounting
from winter_agents.alpha_lab.phase10 import ten_attr_signal as signal
from winter_agents.alpha_lab.phase10 import ten_qlib


def split(delayed_quote=90.):
    """Buy on day 1. Liquidate half on day 2 and half on day 3."""
    days = ["2020-01-29", "2020-01-30", "2020-01-31", "2020-02-03"]
    opening = np.array([[99., 99.], [100., 100.], [110., 100.], [130., delayed_quote]])
    active = np.zeros_like(opening, bool)
    active[0] = True
    passed = active.copy()
    passed[0, 1] = False
    gross = np.full_like(opening, np.nan)
    gross[0] = [.10, 0.]
    market = accounting.Market(opening, active, passed, gross, 1)
    sale1 = dict(step=200, units=1., price=110., proceeds=.1095, cost=.0005)
    sale2 = dict(step=300, units=1., price=130., proceeds=.1295, cost=.0005)
    trade = dict(event=0, symbol="FAKE", matched=True, clock=80, start=100, scheduled_finish=200,
                 entry=100., finish=300, paid_before_cost=.2, buy_cost=.001, paid=.201,
                 gross=.04, cost=.002, proceeds=.239, profit=.038, units=2., exits=[sale1, sale2])
    book = dict(matched=True, ledger=[trade], daily=[], trades=1, net=.038, gross=.04, cost=.002)
    prior = 1.
    for d, (cash, value) in enumerate(((1., 0.), (.799, .2), (.9085, .11), (1.038, 0.))):
        nav = cash + value
        book["daily"].append(dict(day=days[d], step=d*100+99, cash=cash, exposure=value, nav=nav,
                                  net=nav / prior - 1.))
        prior = nav
    return book, market, days, 0


class Attribution(unittest.TestCase):
    def test_partial_delayed_exit_with_cross_month_nav(self):
        out = accounting.summarize("D", *split())
        self.assertTrue(out["complete"])
        self.assertAlmostEqual(.01, out["market"])
        self.assertAlmostEqual(.005, out["holding"])
        self.assertAlmostEqual(.025, out["selection"])
        self.assertAlmostEqual(0., out["within"])
        self.assertAlmostEqual(.025, out["screen"])
        self.assertAlmostEqual(.038, out["net"])
        self.assertEqual(1, out["delayed_sales"])
        self.assertAlmostEqual(.038, out["monthly"][0]["net"])
        self.assertAlmostEqual(0., out["monthly"][1]["net"])
        self.assertAlmostEqual(.0185, out["monthly"][0]["nav_return"])
        self.assertAlmostEqual(1.038 / 1.0185 - 1, out["monthly"][1]["nav_return"])
        broad = accounting.summarize("B", *split())
        self.assertEqual(0., broad["screen"])
        self.assertAlmostEqual(.025, broad["within"])
        pair = accounting.paired(out, broad)
        self.assertAlmostEqual(.2, pair["common_notional"])
        self.assertAlmostEqual(.0, pair["common_selection"])
        self.assertEqual(1, pair["common_signal_days"])

    def test_incomplete_delayed_market_basket_never_rebalances(self):
        out = accounting.summarize("C", *split(np.nan))
        self.assertFalse(out["complete"])
        self.assertTrue(out["matched"])
        self.assertAlmostEqual(.038, out["net"])
        self.assertEqual(1, out["unverified_sales"])
        self.assertEqual(1, out["unverified_days"])
        self.assertAlmostEqual(.1, out["verified_notional"])
        self.assertAlmostEqual(.03, out["unverified_gross"])
        self.assertAlmostEqual(.005, out["market"])
        self.assertAlmostEqual(.005, out["selection"])
        pair = accounting.paired(out, accounting.summarize("B", *split(np.nan)))
        self.assertFalse(pair["complete"])
        self.assertEqual(0, pair["common_signal_days"])
        self.assertIsNone(pair["common_selection"])

    def test_temporal_and_cash_corruption(self):
        for key, value in (("clock", 480), ("finish", 299), ("start", 101), ("scheduled_finish", 300)):
            args = split()
            args[0]["ledger"][0][key] = value
            with self.assertRaises(ValueError):
                accounting.summarize("D", *args)
        args = split()
        args[0]["ledger"][0]["exits"][0]["step"] = 100
        with self.assertRaises(ValueError):
            accounting.summarize("D", *args)
        args = split()
        args[0]["daily"][2]["cash"] = 0.
        with self.assertRaises(ArithmeticError):
            accounting.summarize("D", *args)
        args = split()
        days = args[0]["daily"]
        days[1]["net"], days[2]["net"] = days[2]["net"], days[1]["net"]
        with self.assertRaises(ArithmeticError):
            accounting.summarize("D", *args)
        args = split()
        args[0]["ledger"][0]["exits"][1]["units"] = .5
        with self.assertRaises(ArithmeticError):
            accounting.summarize("D", *args)


class Signals(unittest.TestCase):
    def observe(self, score, labels):
        x, y = np.array(score, float), np.array(labels, float)
        pool = np.arange(len(x))
        worker = Mock()
        out = signal.observe("C", "2019-01-02", pool, x, pool, y, y, 2, pool, pool, 2,
                             pool[:0], pool[:0], None, worker)
        return out, worker.add.call_args.args

    def test_tied_realizations_receive_fractional_winner_credit(self):
        out, _ = self.observe([5, 4, 3, 2, 1], [.05, .04, .04, .04, .01])
        self.assertEqual(2, out["winners"])
        self.assertAlmostEqual(1 + 1/3, out["winners_hit"])
        self.assertAlmostEqual(.04, out["spread"])
        self.assertAlmostEqual(np.sqrt(.8), out["rank_ic"])

    def test_equal_scores_undefined_rank_and_tied_tail_skips_group_check(self):
        out, args = self.observe([5, 5, 3, 2, 1], [.05, .04, .03, .02, .01])
        self.assertIsNotNone(out["rank_ic"])
        self.assertIsNone(args[-2])
        out, _ = self.observe([1, 1], [.02, .01])
        self.assertIsNone(out["rank_ic"])
        self.assertIsNone(out["ic"])
        self.assertIsNone(out["winners_hit"])
        self.assertEqual([], out["group_net"])

    def test_missing_outcome_cannot_select_different_quintile(self):
        out, args = self.observe([1, 2, 3, 4, 5, 6], [0., .01, .02, .03, .04, np.nan])
        self.assertIsNone(out["group_net"][0])
        self.assertEqual(.0, out["group_net"][-1])
        self.assertIsNone(out["top_net"])
        self.assertIsNone(out["common_top_net"])
        self.assertIsNone(out["winners_hit"])
        self.assertEqual(5, out["pairs"])
        self.assertEqual(6, out["common_candidates"])
        self.assertIsNone(args[-2])

    def test_incomplete_common_scores_keep_the_frozen_opportunity_count(self):
        out, _ = self.observe([1, 2, 3, 4, 5, np.nan], [0., .01, .02, .03, .04, .05])
        self.assertEqual(6, out["common_candidates"])
        self.assertEqual(2, out["common_slots"])
        self.assertEqual(5, out["common_pairs"])
        self.assertIsNone(out["common_top_net"])
        self.assertIsNone(out["common_buy_net"])

    def test_middle_tie_excludes_five_group_check_but_not_tail_spread(self):
        out, _ = self.observe([10, 9, 8, 7, 7, 5, 4, 3, 2, 1], np.arange(10.) / 100)
        self.assertTrue(out["clear_tails"])
        self.assertFalse(out["clear_groups"])
        out, _ = self.observe([10, 10, 8, 7, 6, 5, 4, 3, 2, 1], np.arange(10.) / 100)
        self.assertTrue(out["clear_tails"] and out["clear_groups"])


class Worker(unittest.TestCase):
    GROUPS = [.04, .03, .02, .01, 0.]

    @staticmethod
    def batch(tails=("C", "D"), five=()):
        check = ten_qlib.Crosscheck(("C", "D"), lambda: None)
        pred = np.arange(5.)
        for arm in ("C", "D"):
            pair = (.04, .02) if arm in tails else (None, None)
            check.add(arm, pred, pred / 100., 1., 1., *pair, quintiles=Worker.GROUPS if arm in five else None)
        return check

    @staticmethod
    def reply(check, values):
        return dict(schema=2, version="0.9.7", observations=10, result=values,
                    request_sha256=ten_qlib.digest(dict(schema=2, groups=check.groups)))

    def test_each_primary_arm_requires_ic_and_native_spread(self):
        with_tails = [1., 1., .04, .02, None]
        no_tails = [1., 1., None, None, None]
        for arms in ((), ("C",), ("D",), ("C", "D")):
            check = self.batch(arms)
            payload = self.reply(check, [with_tails if arm in arms else no_tails for arm in ("C", "D")])
            with patch.object(ten_qlib, "run_worker", return_value=payload):
                result = check.finish()
            self.assertTrue(result["ic_verified"])
            self.assertEqual(len(arms) == 2, result["verified"])
            self.assertEqual(len(arms) == 2, result["spread_verified"])
            self.assertEqual([k for k in ("C", "D") if k not in arms], result["missing_spreads"])
            self.assertIsNone(result["quintiles_verified"])
            self.assertIsNone(result["methods"]["D"]["quintile_means"])
            if len(arms) < 2:
                self.assertEqual("insufficient", result["status"])

    def test_native_qlib_five_groups_remainders_missing_labels_and_ties(self):
        try:
            qlib_portfolio_data.worker_python()
        except RuntimeError:
            self.skipTest("optional isolated pyqlib runtime unavailable")
        cross = ten_qlib.Crosscheck(("C", "D"), lambda: None)
        rng = np.random.default_rng(1048)
        for arm in ("C", "D"):
            for j in range(15):
                n = j + 4 if j < 11 else 10
                scores = np.arange(n, 0, -1, dtype=float)
                if j == 11:
                    scores[4] = scores[3]  # straddles the second cut, but neither extreme
                if j == 12:
                    scores[2] = scores[1]  # straddles the first cut
                if j == 13:
                    scores[1] = scores[0]  # tied within the first bin
                y = rng.uniform(-.04, .04, n)
                if j == 14:
                    y[4] = np.nan
                ids = np.arange(n)
                score = rng.permutation(scores)
                signal.observe(arm, f"2019-02-{j+1:02}", ids, score, ids, y, y, 2, ids, ids,
                               2, ids[:0], ids[:0], None, cross)
        record = cross.finish()
        self.assertTrue(record["verified"], record)
        self.assertTrue(record["quintiles_verified"])
        self.assertEqual(30, record["checks"])
        self.assertEqual(24, record["spread_matches"])
        self.assertEqual(22, record["quintile_matches"])
        for arm in ("C", "D"):
            self.assertEqual(11, record["methods"][arm]["quintiles"])
            self.assertEqual(5, len(record["methods"][arm]["quintile_means"]))

    def test_quintile_mismatch_fails_even_when_both_tails_and_ic_agree(self):
        correct = [1., 1., .04, .02, self.GROUPS]
        for bad in (None, [0.], [.04, .03, .022, .01, 0.], [.04, .03, np.nan, .01, 0.]):
            check = self.batch(five=("C", "D"))
            reply = self.reply(check, [correct, [1., 1., .04, .02, bad]])
            with patch.object(ten_qlib, "run_worker", return_value=reply):
                record = check.finish()
            self.assertFalse(record["verified"])
            self.assertEqual("mismatch", record["status"])
            self.assertTrue(record["ic_verified"] and record["spread_verified"])
            self.assertFalse(record["quintiles_verified"])
            self.assertIsNone(record["methods"]["D"]["quintile_means"])
            json.dumps(record, allow_nan=False)

    def test_error_digest_version_and_non_finite_cannot_pass(self):
        check = self.batch()
        good = self.reply(check, [[1., 1., .04, .02, None]] * 2)
        for item in (None, {}, dict(good, version="x"), dict(good, observations=5),
                     dict(good, request_sha256="0" * 64), dict(good, result=[[0.] * 4]),
                     dict(good, result=[[1., 0., .04, .02, None]] * 2),
                     dict(good, result=[[1., np.nan, .04, .02, None]] * 2),
                     dict(good, result=[[True, 1., .04, .02, None]] * 2)):
            with patch.object(ten_qlib, "run_worker", return_value=item):
                record = self.batch().finish()
            self.assertFalse(record["verified"])
            self.assertIn(record["status"], ("invalid_response", "mismatch"))
            json.dumps(record, allow_nan=False)

    def test_bounded_payloads_do_not_split_cross_sections_or_contain_names(self):
        checks = []

        def worker(script, payload, *, isolated):
            self.assertTrue(isolated)
            self.assertTrue(script.is_file())
            self.assertEqual({"schema", "groups"}, set(payload))
            self.assertEqual(1, len(payload["groups"]))
            self.assertEqual(5, len(payload["groups"][0][0]))
            checks.append(payload)
            return dict(schema=2, version="0.9.7", observations=5, result=[[1., 1., .04, .02, None]],
                        request_sha256=ten_qlib.digest(payload))

        with patch.object(ten_qlib, "MAX_ROWS", 7), patch.object(ten_qlib, "run_worker", worker):
            record = self.batch().finish()
        self.assertEqual(2, record["batches"])
        self.assertEqual(2, len(checks))
        self.assertEqual(10, record["observations"])
        self.assertEqual(2, record["checks"])

    def test_worker_rejects_unexpected_fields_invalid_values_and_underfilled_groups(self):
        for payload in (dict(schema=2, groups=[], user="no"),
                        dict(schema=2, groups=[]), dict(schema=2, groups=[[[1, 2], [0., .5], True, False]]),
                        dict(schema=2, groups=[[[1, 2], [0., -1.], False, False]]),
                        dict(schema=2, groups=[[[1, np.inf], [0., 1.], False, False]]),
                        dict(schema=2, groups=[[[1, "A"], [0., .5], False, False]]),
                        dict(schema=2, groups=[[[4, 4, 3, 2, 1], [0.] * 5, True, False]]),
                        dict(schema=2, groups=[[[5, 4, 4, 2, 1], [0.] * 5, True, True]]),
                        dict(schema=2, groups=[[[5, 4, 3, 2, 1], [0.] * 5, False, True]])):
            with self.assertRaises(ValueError):
                ten_qlib_worker.evaluate(payload)

    def test_worker_python_guard_is_checked_without_opening_a_connection(self):
        for event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"):
            with self.assertRaises(PermissionError):
                ten_qlib_worker._offline(event, ())
