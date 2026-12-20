"""Synthetic evidence only. No source files, price provider or store are opened."""
from __future__ import annotations

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests.test_alpha_ten_exec import data, frames, PLAN
from winter_agents.alpha_lab.phase10 import ten_execution as ex
from winter_agents.alpha_lab.protocol import digest
from winter_agents.settlement_review import replay


MARKS = ["close", "high", "low", "volume", "_quote"]


def seal(cfg, p, signals, independent=False):
    rows, scores = frames(cfg, p, signals)
    if independent:
        scores.loc[rows.symbol == "AAA", "C"] = np.nan
    books = ex.evaluate(rows, p, scores, (), cfg, PLAN)["variants"]
    archive = {k: json.loads(json.dumps(ex.detail(b), allow_nan=False)) for k, b in books.items()}
    return rows, scores.fold, archive


def example():
    cfg, marked = data()
    original = marked.copy()
    original.loc[50, MARKS] = np.nan  # AAA, day 25. Planned liquidation at open 26.
    signals = {(23, "AAA"): 2., (23, "BBB"): 1., (26, "BBB"): 2., (31, "BBB"): 1.}
    rows, fold, books = seal(cfg, original, signals, independent=True)
    return rows, original, marked, fold, (), cfg, books


class FrozenReplay(unittest.TestCase):
    def test_fix_only_existing_positions_and_never_backfill_new_entries(self):
        rows, p, marked, fold, witness, cfg, books = example()
        samples = [x.copy(deep=True) for x in (rows, p, marked)]
        frozen = deepcopy(books["D"])
        self.assertEqual(len(frozen["decisions"]), 1)
        with patch.object(replay.Market, "offers", side_effect=AssertionError("must not rescore")):
            out = replay.compare(rows, p, marked, fold, witness, cfg, frozen)
        self.assertTrue(out["original_verified"])
        self.assertFalse(out["execution_authorized"])
        self.assertEqual(out["first_patch"], str(p.day[50].date()))
        self.assertEqual(out["patched_rows"], 1)
        self.assertEqual(set(out["cases"]), {"base", "fixed", "double", "thin", "delay", "10x"})
        self.assertLess(out["max_error"], 1e-11)
        for name, case in out["cases"].items():
            a, b = case["before"], case["after"]
            self.assertFalse(a["matched"])
            self.assertIsNone(a["net"])
            self.assertTrue(b["matched"])
            self.assertEqual((a["fills"], b["fills"], b["trades"]), (1, 1, 1))
            self.assertTrue(case["prior_verified"])
            self.assertTrue(case["budget_verified"])
            self.assertEqual(case["new_entries"], 0)
            self.assertEqual(case["first_difference"], out["first_patch"])
            self.assertEqual(case["first_difference_at"], "close")
            expected = None if name == "fixed" else str(p.day[54 if name == "delay" else 52].date())
            self.assertEqual(case["first_execution_difference"], expected)
            self.assertEqual(a["intent_digest"], b["intent_digest"])
            self.assertEqual(b["intent_digest"], frozen["intent_digest"])
            self.assertEqual(a["history_eligible"], b["history_eligible"])
            self.assertNotIn("scenarios", a)
            self.assertNotIn("phase9", b)
        self.assertEqual(frozen, books["D"])
        for sample, current in zip(samples, (rows, p, marked)):
            pd.testing.assert_frame_equal(sample, current)
        json.dumps(out, allow_nan=False)

    def test_other_variant_unaffected_and_unchanged_panel_is_identity(self):
        rows, p, marked, fold, witness, cfg, books = example()
        for restored, key in [(marked, "C"), (p.copy(), "C"), (p.copy(), "D")]:
            out = replay.compare(rows, p, restored, fold, witness, cfg, books[key])
            self.assertEqual(out["variant"], key)
            for case in out["cases"].values():
                self.assertIsNone(case["first_difference"])
                self.assertEqual(case["before"], case["after"])

    def test_no_opening_price_created_by_repair_and_unknown_is_not_performance(self):
        cfg, marked = data()
        marked.loc[52, "open"] = np.nan
        p = marked.copy()
        p.loc[50, MARKS] = np.nan
        rows, fold, books = seal(cfg, p, {(23, "AAA"): 1.})
        b = replay.compare(rows, p, marked, fold, (), cfg, books["D"])["cases"]["base"]
        for row in (b["before"], b["after"]):
            self.assertEqual(row["unresolved"], 1)
            self.assertEqual(row["missing_prices"], 1)
            self.assertFalse(row["matched"])
            self.assertIsNone(row["net"])
            self.assertIsNone(row["drawdown"])
            self.assertIsNone(row["gross"])
        self.assertEqual(b["after"]["stale_marks"], 0)
        self.assertEqual(b["before"]["stale_marks"], 1)

    def test_original_entry_price_gap_is_never_replaced(self):
        cfg, marked = data()
        marked.loc[[48, 50], "open"] = np.nan
        p = marked.copy()
        p.loc[48, MARKS] = np.nan
        rows, fold, books = seal(cfg, p, {(23, "AAA"): 2., (23, "BBB"): 1.})
        out = replay.compare(rows, p, marked, fold, (), cfg, books["D"])
        self.assertEqual(out["cases"]["base"]["after"]["trades"], 0)
        self.assertEqual(out["cases"]["base"]["after"]["rejected"], {"missing_entry": 1})
        self.assertIsNone(out["cases"]["base"]["after"]["net"])
        self.assertIsNone(out["cases"]["base"]["first_difference"])

    def test_repair_cannot_introduce_a_fresh_buy_in_the_delayed_account(self):
        cfg, marked = data()
        p = marked.copy()
        p.loc[48, MARKS] = np.nan
        rows, fold, books = seal(cfg, p, {(23, "AAA"): 1.})
        self.assertEqual(books["D"]["scenarios"]["delay"]["fills"], 0)
        with self.assertRaisesRegex(ValueError, "新增"):
            replay.compare(rows, p, marked, fold, (), cfg, books["D"])

    def test_fractional_share_roundoff_and_actual_partial_sale_both_reproduce(self):
        for loss in (0., 1e-6):
            cfg, p = data(("AAA",), size=65, train_days=30, horizon=10)
            trend = 100 * np.exp(.002 * np.arange(65))
            p["open"] = p["close"] = p["_quote"] = trend
            p["high"] = trend * 1.005
            p["low"] = trend * .995
            p.loc[13:, "volume"] = 5000.
            p.loc[37:, "volume"] -= loss
            rows, fold, books = seal(cfg, p, {(36, "AAA"): 1.})
            out = replay.compare(rows, p, p.copy(), fold, (), cfg, books["D"])
            case = out["cases"]["base"]
            self.assertTrue(case["after"]["matched"])
            self.assertEqual(case["after"]["exit_retries"], int(bool(loss)))
            self.assertEqual(case["before"], case["after"])

    def test_delay_tail_is_unchanged_and_never_counted_as_missing(self):
        cfg, p = data(horizon=1)
        rows, fold, books = seal(cfg, p, {(37, "BBB"): 1.})
        result = replay.compare(rows, p, p, fold, (), cfg, books["C"])
        after = result["cases"]["delay"]["after"]
        self.assertEqual(after["boundary_excluded"], 1)
        self.assertEqual(after["missing_prices"], 0)
        self.assertIsNone(after["net"])


class Integrity(unittest.TestCase):
    def test_opening_signal_and_nonmissing_prices_cannot_be_replaced(self):
        rows, p, marked, fold, witness, cfg, books = example()
        for name, value in (("open", 1.), ("member", False), ("f_mom20", -3.),
                            ("high", 110.), ("_quote", 90.)):
            altered = marked.copy()
            altered.loc[48, name] = value
            with self.subTest(field=name), self.assertRaises(ValueError):
                replay.compare(rows, p, altered, fold, witness, cfg, books["D"])
        for value in (-1., 0., 300., np.inf):
            altered = marked.copy()
            altered.loc[50, "close"] = value
            with self.assertRaises(ValueError):
                replay.compare(rows, p, altered, fold, witness, cfg, books["D"])

    def test_reject_tampered_details_even_with_recomputed_internal_digests(self):
        *args, books = example()
        for name, field, item, value in [
            ("base", "orders", "budget", .15), ("double", "orders", "symbol", "BBB"),
            ("thin", "orders", "cost", 1.), ("10x", "daily", "cash", .1),
            ("fixed", "ledger", "paid", .15), ("delay", "decisions", "clock", 2000),
        ]:
            altered = deepcopy(books["D"])
            b = altered if name == "base" else altered["scenarios"][name]
            b[field][0][item] = value
            for signature, col in replay._COMMITMENTS.items():
                b[signature] = digest(b[col])
            with self.subTest(case=name, field=field), self.assertRaises(ValueError):
                replay.compare(*args, altered)
        changed = deepcopy(books["D"])
        changed["slots"]["2380"]["free"] += 1
        with self.assertRaises(ValueError):
            replay.compare(*args, changed)
        changed = deepcopy(books["D"])
        changed["scenarios"]["delay"]["missing_liquidity"] += 1
        with self.assertRaises(ValueError):
            replay.compare(*args, changed)

    def test_reject_missing_scenario_new_arm_or_changed_witness(self):
        rows, p, marked, fold, _, cfg, books = example()
        for exclude, edits in [((), dict(variant="E_0")), ((), dict(scenarios={})), (("AAA",), {})]:
            with self.assertRaises(ValueError):
                replay.compare(rows, p, marked, fold, exclude, cfg, books["D"] | edits)

    def test_detect_pre_patch_divergence_even_when_after_book_is_finally_verified(self):
        *args, books = example()
        actual = replay.Account.run
        for phase in ("before", "same_open"):
            def tamper(account, ranked, tick):
                out = actual(account, ranked, tick)
                if np.isfinite(account.market.tape.close[25, 0]):
                    if phase == "before":
                        out["daily"][0]["cash"] -= .01
                    elif account.scenario == "delay":
                        out["orders"][0]["cost"] += .00001
                return out
            with self.subTest(phase=phase), patch.object(replay.Account, "run", tamper):
                with self.assertRaises(ValueError):
                    replay.compare(*args, books["D"])
