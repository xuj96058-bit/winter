"""Synthetic-only attribution checks on actual Phase 10 execution books."""
from __future__ import annotations

from contextlib import nullcontext
import json
import math
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents import qlib_portfolio_data
from winter_agents.alpha_lab import events
from winter_agents.alpha_lab.phase10 import ten_attribution as audit
from winter_agents.alpha_lab.phase10 import ten_exec_book as journal
from winter_agents.alpha_lab.phase10 import ten_qlib


WIDTH, SESSIONS, FIRST = 9, 52, 23


def fixture(*, missing=None, history=None, abstain=False, witness_shock=False):
    """Predictable cross-section. Last security is an excluded witness."""
    day = pd.bdate_range("2019-01-09", periods=SESSIONS)
    d = np.repeat(np.arange(SESSIONS), WIDTH)
    i = np.tile(np.arange(WIDTH), SESSIONS)
    base = 100 * np.exp((i - 3) * .002 * d)
    if witness_shock:
        base[i == WIDTH-1] += 99999.
    panel = pd.DataFrame(dict(day=day[d], symbol=[f"FAKE{j}" for j in i], member=True,
                              open=base, close=base, high=base * 1.01, low=base * .99,
                              _quote=base, volume=2.e6, f_mom20=(i-1) * .01, f_vol20=.02))
    if missing is not None:
        panel.loc[missing[0] * WIDTH + missing[1], "open"] = np.nan
    if history is not None:
        panel.loc[history[0] * WIDTH + history[1], "_quote"] = np.nan
    cfg = dict(mode="daily", policy="standard", train_days=FIRST, folds=2, top_k=2,
               hypothesis="momentum", horizon=10, cost_bps=20.)
    frame = events.daily(panel, cfg, ["f_mom20"])
    pred = pd.DataFrame(dict(fold=0, A=frame.formula, B=(8-i) * .01, C=(8-i) * .01,
                             D=(i-3) * .01, F=i * .01))
    for number, block in enumerate(np.array_split(np.arange(FIRST, SESSIONS), cfg["folds"]), 1):
        pred.loc[np.isin(d, block), "fold"] = number
    pred.loc[frame.formula <= 0, ["C", "D", "F"]] = np.nan
    if abstain:
        pred["D"] = -pred.D.abs()
    witness = {"FAKE8"}
    market = journal.Market(frame, panel, pred.fold, witness, cfg)
    books = {arm: journal.Account(market, arm, "base").run(
        market.offers(pred[arm], arm), lambda: None) for arm in audit.ARMS}
    return frame, panel, pred, witness, cfg, {"primary": "D", "control": "C"}, books


def measure(inputs, *, native=False):
    offline = patch.object(ten_qlib, "run_worker", side_effect=ValueError("private diagnostics"))
    with nullcontext() if native else offline:
        output = audit.summarize(*inputs)
    text = json.dumps(output, allow_nan=False)
    if "FAKE" in text or "private diagnostics" in text:
        raise AssertionError("instrument or private exception in diagnostics")
    return output


class Integration(unittest.TestCase):
    def test_signal_books_reconcile_and_independent_qlib(self):
        try:
            qlib_portfolio_data.worker_python()
        except RuntimeError:
            self.skipTest("optional isolated pyqlib runtime unavailable")
        inputs = fixture()
        result = measure(inputs, native=True)
        qlib = result["qlib"]
        self.assertEqual("verified", qlib["status"], qlib)
        self.assertEqual("0.9.7", qlib["version"])
        self.assertTrue(qlib["isolated"] and qlib["anonymous"])
        count = SESSIONS - FIRST - inputs[4]["horizon"] - 1
        self.assertEqual(qlib["checks"], count * len(audit.ARMS))
        self.assertEqual(qlib["spreads"], qlib["checks"])
        self.assertEqual(qlib["spread_matches"], qlib["checks"])
        self.assertEqual(qlib["quintile_matches"], qlib["checks"])
        self.assertTrue(qlib["ic_verified"] and qlib["spread_verified"] and qlib["quintiles_verified"])
        self.assertFalse(qlib["missing_ic"] or qlib["missing_spreads"] or qlib["missing_quintiles"])
        self.assertIn("CSRankNorm", qlib["group_engine"])
        self.assertEqual(30, result["trials"])
        self.assertEqual(result["trials"], sum(result["trial_detail"].values()))
        self.assertLess(qlib["max_error"], 1e-10)
        for arm in audit.ARMS:
            self.assertEqual(count, qlib["methods"][arm]["rank_ic"])
            for gross, net in zip(qlib["methods"][arm]["quintile_means"], result["signals"][arm]["groups"]):
                self.assertAlmostEqual(events.net(1., 1. + gross, 20.), net["mean_net"])
        self.assertFalse(result["promotion_allowed"])

    def test_separate_cross_sections_and_actual_exposure(self):
        inputs = fixture()
        result = measure(inputs)
        self.assertEqual("unavailable", result["qlib"]["status"])
        self.assertFalse(result["qlib"]["verified"])
        self.assertFalse(result["scope"]["witness_included"])
        self.assertEqual(11 * 8, result["scope"]["outside_horizon"])
        d, c, b = (result["signals"][key] for key in "DCB")
        self.assertEqual(6, d["daily"][0]["candidates"])
        self.assertEqual(8, b["daily"][0]["candidates"])
        self.assertAlmostEqual(1., d["overall"]["rank_ic"])
        self.assertAlmostEqual(-1., c["overall"]["rank_ic"])
        self.assertAlmostEqual(1., d["overall"]["winner_recall"])
        self.assertAlmostEqual(0., c["overall"]["winner_recall"])
        self.assertGreater(d["groups"][0]["mean_net"], d["groups"][-1]["mean_net"])
        self.assertGreater(len(d["monthly"]), 1)
        self.assertEqual(5, len(d["monthly"][0]["groups"]))
        self.assertEqual(FIRST * 100 + 80, d["daily"][0]["signal_step"])
        self.assertEqual(inputs[1].day.iloc[(FIRST + 1)*WIDTH].date().isoformat(), d["daily"][0]["entry_day"])
        self.assertEqual(inputs[1].day.iloc[(FIRST + 11)*WIDTH].date().isoformat(),
                         d["daily"][0]["scheduled_exit_day"])
        self.assertEqual({1, 2}, {r["fold"] for r in d["daily"]})
        self.assertEqual(2, d["daily"][0]["common_slots"])
        self.assertEqual(0, d["daily"][1]["common_slots"])
        self.assertEqual(0, d["daily"][1]["available"])
        self.assertEqual(0, b["overall"]["common_slots"])
        self.assertEqual(2, d["daily"][0]["fills"])
        self.assertNotEqual(d["daily"][0]["realized_net"], d["daily"][0]["filled_signal_net"])
        for arm, out in result["attribution"].items():
            book = inputs[-1][arm]
            self.assertTrue(out["matched"] and out["complete"])
            self.assertTrue(out["cash_days"])
            self.assertAlmostEqual(out["cash"] + out["exposure"], 1.)
            self.assertEqual(SESSIONS - FIRST, out["days"])
            self.assertEqual(book["trades"], out["trades"])
            self.assertEqual(book["fills"], result["signals"][arm]["overall"]["fills"])
            for k in ("gross", "cost", "net"):
                self.assertAlmostEqual(book[k], out[k])
                self.assertAlmostEqual(book[k], sum(row[k] for row in out["monthly"]))
            self.assertAlmostEqual(book["net"], math.prod(1 + row["nav_return"]
                                                         for row in out["monthly"]) - 1)
            self.assertAlmostEqual(out["net"], out["market"] + out["timing"] + out["holding"]
                                   + out["selection"] + out["unverified_gross"] - out["cost"])
            self.assertAlmostEqual(out["selection"], out["screen"] + out["within"])
        pair = result["paired"]["D_C"]
        self.assertGreater(pair["common_signal_days"], 0)
        self.assertGreater(pair["common_selection"], 0.)
        self.assertAlmostEqual(pair["rank_ic_delta"], 2.)
        self.assertAlmostEqual(pair["common_rank_ic_delta"], 2.)
        self.assertAlmostEqual(pair["net"], inputs[-1]["D"]["net"] - inputs[-1]["C"]["net"])
        self.assertIsNone(result["paired"]["C_B"]["rank_ic_delta"])
        self.assertNotEqual(0., result["paired"]["C_B"]["screen"])
        self.assertEqual(result, measure(fixture(witness_shock=True)))

    def test_missing_entry_cannot_promote_runner_up_or_validate_performance(self):
        complete = measure(fixture())
        inputs = fixture(missing=(FIRST + 1, 7))
        result = measure(inputs)
        first = result["signals"]["D"]["daily"][0]
        before = complete["signals"]["D"]["daily"][0]
        for key in ("candidates", "common_candidates", "common_slots", "top_n", "intents", "available"):
            self.assertEqual(before[key], first[key])
        self.assertIsNone(first["top_net"])
        self.assertEqual(1, first["top_labels"])
        self.assertIsNone(first["group_net"][0])
        self.assertIsNone(first["common_top_net"])
        self.assertEqual(1, first["fills"])
        self.assertEqual(5, first["pairs"])
        self.assertFalse(first["complete"])
        self.assertIsNone(first["winners_hit"])
        self.assertIsNone(first["realized_net"])
        self.assertIsNone(result["attribution"]["D"]["net"])
        self.assertFalse(result["attribution"]["D"]["matched"])
        self.assertIsNone(result["paired"]["D_C"]["net"])
        self.assertTrue(result["attribution"]["C"]["matched"])
        self.assertFalse(result["attribution"]["C"]["complete"])
        self.assertGreater(result["attribution"]["C"]["unverified_sales"], 0)
        self.assertEqual(1, result["scope"]["incomplete_market_days"])

    def test_dropped_history_abstention_and_cash_days_are_visible(self):
        out = measure(fixture(history=(FIRST - 3, 6), abstain=True))
        first = out["signals"]["D"]["daily"][0]
        self.assertEqual(6, first["candidates"])
        self.assertEqual(1, first["history_excluded"])
        self.assertEqual(5, first["available"])
        self.assertEqual(5, first["common_candidates"])
        self.assertEqual(2, first["common_slots"])
        self.assertIsNotNone(first["common_top_net"])
        self.assertIsNone(first["common_buy_net"])
        self.assertEqual(0, first["intents"])
        self.assertEqual(0, first["fills"])
        self.assertEqual(SESSIONS - FIRST, out["attribution"]["D"]["cash_days"])
        self.assertEqual(1., out["attribution"]["D"]["cash"])
        self.assertEqual(0., out["attribution"]["D"]["net"])
        self.assertIsNone(out["paired"]["D_C"]["common_selection"])

    def test_predecision_capacity_and_actual_auction_prices_independently_checked(self):
        data = fixture()
        books = data[-1]
        trade = books["D"]["ledger"][0]
        slot = books["D"]["slots"][FIRST * 100 + 80]
        for item, key, value, error in (
                (slot, "cash", .8, ValueError),
                (slot, "free", 1, ValueError),
                (slot, "available", slot["available"][1:], ValueError),
                (slot, "missing", slot["filled"], ValueError),
                (slot, "eligible", tuple(float(x) for x in slot["eligible"]), ValueError),
                (trade, "entry", trade["entry"] + .05, ArithmeticError),
                (trade["exits"][0], "price", trade["entry"], ArithmeticError),
                (trade["exits"][0], "step", trade["finish"] + 100, ArithmeticError)):
            old = item[key]
            item[key] = value
            with self.assertRaises(error, msg=key):
                measure(data)
            item[key] = old
        scores = data[2]
        scores.loc[scores.fold > 0, "fold"] = 1
        with self.assertRaises(ValueError):
            measure(data)

    def test_tied_orders_align_with_book_and_missing_future_is_never_an_eligibility_rule(self):
        data = fixture(missing=(FIRST + 11, 0))
        frame, panel, scores, witness, cfg, _, books = data
        scores.loc[scores.D.notna(), "D"] = .5
        market = journal.Market(frame, panel, scores.fold, witness, cfg)
        books["D"] = journal.Account(market, "D", "base").run(market.offers(scores.D, "D"), lambda: None)
        out = measure(data)
        first = out["signals"]["D"]["daily"][0]
        self.assertIsNone(first["rank_ic"])
        self.assertEqual(2, first["fills"])
        self.assertEqual(6, first["common_candidates"])
        self.assertEqual(8, out["signals"]["B"]["daily"][0]["candidates"])
        self.assertEqual(7, out["signals"]["B"]["daily"][0]["labels"])
        self.assertTrue(out["attribution"]["D"]["matched"])
        self.assertFalse(out["attribution"]["D"]["complete"])
        self.assertGreater(out["attribution"]["D"]["unverified_sales"], 0)

    def test_corrupt_clocks_witness_slots_scores_and_ledger_fail_closed(self):
        frame, panel, scores, witness, cfg, plan, books = data = fixture()
        i = FIRST * WIDTH + 7
        expiry = frame.at[i, "label_end"]
        frame.at[i, "label_end"] = frame.at[i, "day"]
        with self.assertRaises(ValueError):
            measure(data)
        frame.at[i, "label_end"] = expiry
        for table, column in ((frame, "clock"), (frame, "entry_step"), (frame, "exit_step"),
                              (frame, "target"), (scores, "fold"), (scores, "C"), (panel, "open")):
            index = i if column != "open" else i + WIDTH
            original = table.at[index, column]
            table.at[index, column] += 1
            with self.assertRaises(ValueError, msg=column):
                measure(data)
            table.at[index, column] = original
        slot = books["D"]["slots"][FIRST * 100 + 80]
        old = slot["available"]
        for bad in (old + (i + 1,), old + (old[0],), old + (i + WIDTH,), old[:-1]):
            slot["available"] = bad
            with self.assertRaises(ValueError):
                measure(data)
        slot["available"] = old
        books["D"]["ledger"][0]["paid"] += .01
        with self.assertRaises(ArithmeticError):
            measure(data)
