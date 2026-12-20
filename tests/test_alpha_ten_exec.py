"""No files, data hub or broker. Clock, capital, friction and TCA adversarial fixtures."""
from __future__ import annotations

import csv
from io import StringIO
import json
import math
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents import evidence_forward_cost as forward
from winter_agents.alpha_lab import events, replay
from winter_agents.alpha_lab.phase10 import ten_execution as ex


PLAN = dict(primary="D", control="C")


def data(names=("AAA", "BBB"), size=40, **kwargs):
    cfg = dict(horizon=2, train_days=23, folds=2, top_k=1, cost_bps=20,
               mode="daily", hypothesis="momentum", policy="standard")
    cfg.update(kwargs)
    dates = pd.bdate_range("2022-01-03", periods=size)
    panel = pd.DataFrame([
        dict(day=d, symbol=s, member=True, open=100., close=100., _quote=100.,
             high=102., low=98., volume=1_000_000., f_mom20=.02, f_vol20=.01)
        for d in dates for s in names
    ])
    return cfg, panel


def frames(cfg, panel, signals, arms=("D", "C")):
    frame = events.daily(panel, cfg, ["f_mom20", "f_vol20"])
    days = frame.clock.to_numpy() // 100
    folds = np.zeros(len(frame), int)
    for i, part in enumerate(np.array_split(np.arange(cfg["train_days"], days.max()+1), cfg["folds"]), 1):
        folds[np.isin(days, part)] = i
    scores = pd.DataFrame({"fold": folds})
    for key in arms:
        val = np.full(len(frame), np.nan)
        for (d, symbol), score in signals.items():
            val[(days == d) & (frame.symbol == symbol)] = score
        scores[key] = val
    return frame, scores


def books(cfg, panel, signals, arms=("D", "C"), witness=()):
    frame, scores = frames(cfg, panel, signals, arms)
    return ex.evaluate(frame, panel, scores, witness, cfg, PLAN)["variants"]


def one(cfg, panel, signals):
    return books(cfg, panel, signals)["D"]


class Accounting(unittest.TestCase):
    @staticmethod
    def rising_capacity(*, loss=0.):
        cfg, p = data(("AAA",), size=65, train_days=30, horizon=10)
        trend = 100 * np.exp(.002 * np.arange(65))
        p["open"] = p["close"] = p["_quote"] = trend
        p["high"] = trend * 1.005
        p["low"] = trend * .995
        p.loc[13:, "volume"] = 5000.
        p.loc[37:, "volume"] -= loss
        return one(cfg, p, {(36, "AAA"): 1.})

    def test_one_ulp_capacity_roundoff_is_an_exact_full_liquidation(self):
        b = self.rising_capacity()
        for row in (b, b["scenarios"]["double"], b["scenarios"]["thin"], b["scenarios"]["10x"]):
            with self.subTest(scenario=row["scenario"]):
                self.assertTrue(row["matched"])
                self.assertEqual(row["unresolved"], 0)
                self.assertEqual(row["exit_retries"], 0)
                self.assertFalse(row["rejected"])
                buy, sell = row["orders"]
                self.assertEqual(buy["filled"], -sell["filled"])
                self.assertEqual(sell["requested"], sell["filled"])
                self.assertLessEqual(abs(sell["filled"]), sell["cap"])
                self.assertNotIn("capacity", sell["reasons"])
                item = row["ledger"][0]
                self.assertEqual(item["units"], item["exits"][0]["units"])
                self.assertEqual(item["finish"], 4700)
                self.assertFalse(item["exit_delayed"])
                self.assertEqual(row["daily"][-1]["exposure"], 0.)
                charge = forward._fees(-buy["filled"], sell["opening_price"], forward.settings(),
                                       sell["spread_bps"], sell["lagged_sigma"], sell["effective_adv"],
                                       forward.SCENARIOS[row["scenario"]].get("friction", 1.))
                self.assertEqual(sell["fees"], {k: v / row["capital"]
                                                 for k, v in dict(charge, borrow=0.).items()})
                self.assertAlmostEqual(item["profit"], row["net"])

    def test_actual_small_capacity_loss_is_not_rounded_into_a_full_fill(self):
        b = self.rising_capacity(loss=1e-6)
        self.assertTrue(b["matched"])
        self.assertEqual(b["exit_retries"], 1)
        buy, sell, retry = b["orders"]
        self.assertIn("capacity", sell["reasons"])
        self.assertGreater(buy["filled"], -sell["filled"])
        self.assertEqual(retry["filled"], -(buy["filled"] + sell["filled"]))
        self.assertEqual(b["ledger"][0]["finish"], 4800)
        self.assertTrue(b["ledger"][0]["exit_delayed"])

    def test_units_and_costs_are_forward_engine_charges(self):
        cfg, p = data()
        p["close"] = np.where((p.index // 2) % 2, 101., 100.)
        p.loc[2*26, "open"] = 115.
        with patch.object(forward, "advance", wraps=forward.advance) as reuse:
            b = one(cfg, p, {(23, "AAA"): 1.})
        self.assertGreater(reuse.call_count, 2)
        self.assertTrue(b["matched"])
        buy, sell = b["orders"]
        sigma = np.diff(np.log(p.close.iloc[6:48:2].to_numpy())).std(ddof=1)
        self.assertAlmostEqual(buy["lagged_sigma"], sigma)
        self.assertAlmostEqual(buy["spread_bps"], math.log(102/98) * .05 * 1e4)
        self.assertAlmostEqual(buy["dollar_adv"], 100_000_000)
        self.assertAlmostEqual(buy["effective_adv"], 1_000_000)
        self.assertAlmostEqual(buy["cap"], 10_000)
        self.assertAlmostEqual(buy["fees"]["impact"], buy["notional"] * .5 * sigma
                               * math.sqrt(buy["filled"] / 1_000_000))
        self.assertAlmostEqual(buy["fees"]["commission"], buy["notional"] * .0005)
        self.assertAlmostEqual(sell["fees"]["slippage"], sell["notional"] * .0001)
        self.assertAlmostEqual(b["cost"], sum(b["fees"].values()))
        self.assertAlmostEqual(b["gross"], (115-100) * buy["filled"] / b["capital"])
        self.assertAlmostEqual(b["gross"] - b["cost"], b["net"])
        self.assertAlmostEqual(b["net"], b["attribution"]["AAA"])
        self.assertAlmostEqual(b["turnover"], sum(x["notional"] for x in [buy, sell]))
        self.assertAlmostEqual(b["net"], math.prod(1+x for x in b["daily_returns"])-1.)
        self.assertAlmostEqual(b["net"], math.prod(1+x for x in b["fold_returns"])-1.)
        self.assertLess(b["max_audit_error"], 1e-12)
        for day in b["daily"]:
            self.assertAlmostEqual(day["cash"] + day["exposure"], day["nav"])
            self.assertGreaterEqual(day["cash"], 0.)
        trade = b["ledger"][0]
        self.assertAlmostEqual(trade["proceeds"] - trade["paid"], trade["profit"])
        self.assertAlmostEqual(trade["profit"] + trade["cost"], trade["gross"])
        self.assertAlmostEqual(trade["paid_before_cost"] + trade["buy_cost"], trade["paid"])
        self.assertEqual(trade["finish"], 2600)
        self.assertEqual(trade["clock"], 2380)
        self.assertEqual(b["daily"][0]["step"], 2399)

    def test_reserve_before_sale_blocks_slot_even_with_cash_and_no_score(self):
        cfg, p = data()
        b = one(cfg, p, {(23, "AAA"): 1., (25, "BBB"): 1., (26, "BBB"): 1.})
        self.assertEqual([t["start"] for t in b["ledger"]], [2400, 2700])
        blocked = b["slots"][2580]
        self.assertEqual(blocked["free"], 0)
        self.assertGreater(blocked["cash"], .79)
        self.assertIn("AAA", blocked["occupied"])
        self.assertEqual(blocked["available"], (51,))
        self.assertEqual(blocked["intents"], ())
        self.assertIn(3080, b["slots"])
        self.assertEqual(b["slots"][3080]["intents"], ())
        self.assertEqual(b["peak_positions"], 1)

    def test_simultaneous_open_cannot_finance_another_buy(self):
        cfg, p = data(tuple("ABCDEF"), top_k=6)
        sig = {(23, s): 1. for s in "ABCDE"}
        sig[25, "F"] = 1.
        budgets = []
        for move in (1., 1300.):
            copy = p.copy()
            copy.loc[(copy.index // 6 == 26) & (copy.symbol != "F"), "open"] = move
            b = one(cfg, copy, sig)
            budgets.append(b["decisions"][-1]["budget"])
            self.assertLessEqual(budgets[-1], b["slots"][2580]["cash"])
        self.assertAlmostEqual(*budgets)
        self.assertLessEqual(budgets[0], 1/6 + 1e-14)

    def test_partial_sale_retries_and_closed_profit_reconciles(self):
        cfg, p = data(horizon=1)
        p["volume"] = 20_000.
        # 1% of $2m = $20k. $200 exit doubles notional and forces a second attempt.
        p.loc[[50, 52], "open"] = 200.
        b = one(cfg, p, {(23, "AAA"): 1., (25, "BBB"): 2.})
        self.assertTrue(b["matched"])
        self.assertEqual(b["trades"], 1)
        t = b["ledger"][0]
        self.assertTrue(t["exit_delayed"])
        self.assertEqual(t["scheduled_finish"], 2500)
        self.assertEqual(t["finish"], 2600)
        self.assertEqual([x["step"] for x in t["exits"]], [2500, 2600])
        self.assertAlmostEqual(sum(x["units"] for x in t["exits"]), t["units"])
        self.assertAlmostEqual(sum(x["cost"] for x in t["exits"]) + t["buy_cost"], b["cost"])
        self.assertAlmostEqual(t["gross"], t["paid_before_cost"])
        self.assertEqual(b["exit_retries"], 1)
        self.assertEqual(b["slots"][2580]["free"], 0)

    def test_cooldown_and_tie_break_agree_with_tape(self):
        cfg, p = data(horizon=1, policy="buffer", buffer_bps=10)
        names = ["AAA", "BBB"]
        chosen = min(names, key=lambda s: ex.tie_key(s, 2380))
        b = one(cfg, p, {(23, s): 1. for s in names} | {(25, chosen): 1., (26, chosen): 1.})
        self.assertEqual(b["ledger"][0]["symbol"], chosen)
        self.assertEqual(b["slots"][2580]["blocked"], (chosen,))
        self.assertEqual([r["start"] for r in b["ledger"]], [2400, 2700])


class Timing(unittest.TestCase):
    def test_price_basis_conflicts_never_become_a_windfall_or_a_substitute(self):
        cfg, p = data()
        for field in ("entry", "delayed", "exit"):
            with self.subTest(field=field):
                frame, scores = frames(cfg, p, {(23, "AAA"): 2., (23, "BBB"): 1.})
                frame.loc[46, field] = 2. if field != "exit" else 10_000.
                b = ex.evaluate(frame, p, scores, (), cfg, PLAN)["variants"]["D"]
                report = b["scenarios"]["delay"] if field == "delayed" else b
                self.assertFalse(report["matched"])
                self.assertIsNone(report["net"])
                self.assertEqual(report["rejected"]["price_basis_mismatch"], 1)
                self.assertEqual(report["quality_issues"], 1)
                self.assertEqual([r["symbol"] for r in report["decisions"]], ["AAA"])
                if field == "exit":
                    self.assertEqual(report["unresolved"], 1)
                elif field == "delayed":
                    self.assertTrue(b["matched"])
                    self.assertFalse(report["paired_evaluable"])

    def test_rolling_clock_reopens_after_exactly_twenty_complete_returns(self):
        cfg, p = data(size=50)
        p.loc[2 * 21, "close"] = np.nan
        b = one(cfg, p, {(41, "AAA"): 2., (42, "AAA"): 2.})
        self.assertEqual(b["slots"][4180]["history_excluded"], (82,))
        self.assertEqual(b["slots"][4280]["history_excluded"], ())
        self.assertEqual([r["event"] for r in b["decisions"]], [84])
        self.assertEqual(b["orders"][0]["as_of"], str(p.day.iloc[84].date()))

    def test_signal_history_filter_separate_from_phase9_and_no_future_veto(self):
        cfg, p = data()
        p.loc[2*23, "_quote"] = np.nan
        sig = {(23, "AAA"): 2., (23, "BBB"): 1.}
        p.loc[52, "open"] = 180.
        b = one(cfg, p, sig)
        self.assertEqual(b["slots"][2380]["history_excluded"], (46,))
        self.assertEqual(b["slots"][2380]["available"], (47,))
        self.assertEqual(b["decisions"][0]["symbol"], "BBB")
        self.assertGreater(b["history_excluded"], 0)
        self.assertGreater(b["phase9"]["net"], .14)
        self.assertLess(b["net"], 0.)
        p.loc[49, "open"] = np.nan
        missing = one(cfg, p, sig)
        self.assertEqual(missing["intent_digest"], b["intent_digest"])
        self.assertEqual(missing["slots"][2380]["missing"], (47,))
        self.assertEqual(missing["missing_prices"], 1)
        self.assertFalse(missing["matched"])
        self.assertIsNone(missing["net"])

    def test_future_target_volume_price_and_quality_cannot_change_intended_buy(self):
        cfg, p = data()
        frame, scores = frames(cfg, p, {(23, "AAA"): 1., (23, "BBB"): .5})
        base = ex.evaluate(frame, p, scores, (), cfg, PLAN)["variants"]["D"]
        frame["quality_issue"] = True
        frame["target"] = -99.
        p.loc[48:, ["volume", "_quote", "high", "low", "close"]] = [1., 1., 1000., 1., 50.]
        other = ex.evaluate(frame, p, scores, (), cfg, PLAN)["variants"]["D"]
        self.assertEqual(base["intent_digest"], other["intent_digest"])
        for key in ("filled", "requested", "fees", "lagged_sigma", "spread_bps", "dollar_adv"):
            self.assertEqual(base["orders"][0][key], other["orders"][0][key])
        self.assertFalse(other["matched"])
        self.assertEqual(other["quality_issues"], 1)
        self.assertIsNone(other["net"])

    def test_missing_exit_stale_mark_and_missing_exit_liquidity_are_not_performance(self):
        for idx, key, outcome in ((52, "open", "missing_prices"), (48, "close", "stale_marks"),
                                  (48, "volume", "missing_liquidity")):
            with self.subTest(key=key):
                cfg, p = data()
                p.loc[idx, key] = np.nan
                b = one(cfg, p, {(23, "AAA"): 1.})
                self.assertGreater(b[outcome], 0)
                self.assertFalse(b["matched"])
                self.assertEqual(b["unresolved"], 1)
                self.assertIsNone(b["ledger"][0]["proceeds"])
                self.assertAlmostEqual(b["daily"][-1]["cash"], 1 - b["ledger"][0]["paid"])
                for field in ("gross", "net", "daily_returns", "fold_returns", "drawdown"):
                    self.assertIsNone(b[field])
                self.assertTrue(all(x["net"] is None for x in b["daily"]))
                self.assertEqual(b["attribution"], {})

    def test_end_inventory_and_partial_exit_cannot_report_profit(self):
        cfg, p = data(horizon=1)
        p["volume"] = 20_000.
        p.loc[78, "open"] = 200.
        b = one(cfg, p, {(37, "AAA"): 1.})
        self.assertFalse(b["matched"])
        self.assertEqual(b["trades"], 0)
        self.assertEqual(b["unresolved"], 1)
        self.assertTrue(b["ledger"][0]["exit_delayed"])
        self.assertIsNone(b["net"])

    def test_delay_pairs_only_comparable_intents_without_synthetic_sale(self):
        cfg, p = data()
        p.loc[78, "open"] = 300.
        b = one(cfg, p, {(23, "AAA"): 1., (36, "AAA"): 1.})
        delay = b["scenarios"]["delay"]
        self.assertEqual(delay["comparable_intents"], 1)
        self.assertEqual(delay["boundary_excluded"], 1)
        self.assertFalse(delay["full_coverage"])
        self.assertTrue(delay["paired_evaluable"])
        self.assertEqual(delay["missing_prices"], 0)
        self.assertEqual(delay["comparable_digest"], delay["paired_base"]["intent_digest"])
        self.assertEqual(delay["ledger"][0]["start"], 2500)
        self.assertEqual(delay["ledger"][0]["finish"], 2700)
        self.assertAlmostEqual(delay["net"], delay["paired_base"]["net"])
        self.assertGreater(b["net"], .35)
        tail = one(cfg, p, {(36, "AAA"): 1.})["scenarios"]["delay"]
        self.assertEqual(tail["boundary_excluded"], 1)
        self.assertFalse(tail["paired_evaluable"])
        self.assertIsNone(tail["net"])

    def test_witness_exclusion_missing_price_does_not_promote_runner_up(self):
        cfg, p = data(("AAA", "BBB", "CCC"))
        p.loc[73, "open"] = np.nan
        b = books(cfg, p, {(23, "AAA"): 9., (23, "BBB"): 2., (23, "CCC"): 1.},
                  witness={"AAA"})["D"]
        self.assertEqual(b["slots"][2380]["available"], (70, 71))
        self.assertEqual(b["slots"][2380]["missing"], (70,))
        self.assertEqual(b["trades"], 0)
        self.assertFalse(b["phase9"]["matched"])
        self.assertIsNone(b["phase9"]["net"])
        self.assertFalse(b["matched"])


class Stress(unittest.TestCase):
    def test_frozen_large_book_cannot_borrow_from_simultaneous_partial_sales(self):
        cfg, p = data(("AAA", "BBB", "CCC"), top_k=2, horizon=1)
        # Base fully exits on day 25. Under the tenfold budget both names
        # need two sale attempts, blocking day 26's simultaneous new order.
        p["volume"] = 30_000.
        p.loc[[75, 76, 78, 79], "open"] = 150.
        b = one(cfg, p, {(23, "AAA"): 2., (23, "BBB"): 1., (25, "CCC"): 2.})
        large = b["scenarios"]["10x"]
        self.assertEqual([r["symbol"] for r in b["ledger"]], ["AAA", "BBB", "CCC"])
        self.assertEqual(large["intent_digest"], b["intent_digest"])
        self.assertEqual([r["symbol"] for r in large["ledger"]], ["AAA", "BBB"])
        self.assertEqual(large["rejected"]["occupied"], 1)
        self.assertEqual(large["exit_retries"], 2)
        self.assertTrue(large["matched"])
        self.assertEqual(large["peak_positions"], 2)
        self.assertGreaterEqual(large["min_cash"], 0.)
        self.assertTrue(all(not r["filled"] or abs(r["filled"]) <= r["cap"] for r in large["orders"]))

    def test_tick_propagates_cancellation_and_spec_is_a_fresh_copy(self):
        cfg, p = data()
        frame, scores = frames(cfg, p, {(23, "AAA"): 1.})
        check = ex.spec()
        check["rates"]["commission_bps"] = 98.
        check["scenarios"]["double"]["friction"] = 99.
        self.assertEqual(ex.spec()["rates"]["commission_bps"], 5.)
        self.assertEqual(ex.spec()["scenarios"]["double"]["friction"], 2.)
        def cancel():
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            ex.evaluate(frame, p, scores, (), cfg, PLAN, tick=cancel)

    def test_reproducibility_survives_json_and_all_arms(self):
        cfg, p = data()
        sig = {(23, "AAA"): 1.}
        arms = ("A", "B", "C", "D", "E_0", "E_63", "F", "G", "market", "stock")
        result = books(cfg, p, sig, arms)
        self.assertEqual(set(result), set(arms))
        for k, b in result.items():
            self.assertEqual(b["net"], result["D"]["net"])
            if k in ex.STRESSED:
                self.assertEqual(set(b["scenarios"]), {"fixed", "double", "thin", "delay", "10x"})
                self.assertEqual({s["intent_digest"] for s in b["scenarios"].values()}, {b["intent_digest"]})
            else:
                self.assertNotIn("scenarios", b)
            json.dumps(ex.detail(b), allow_nan=False, sort_keys=True)
            summary = json.dumps(ex.public(b), allow_nan=False, sort_keys=True)
            self.assertNotIn("AAA", summary)
            self.assertNotIn("orders", summary)
            self.assertNotIn("daily_returns", summary)
        f, s = frames(cfg, p, sig, arms)
        reduced = ex.evaluate(f, p, s, (), cfg, PLAN, reduced=True)["variants"]
        self.assertEqual(set(reduced), {"D", "C"})
        self.assertNotIn("scenarios", reduced["D"])
        self.assertEqual(result["D"]["execution_digest"], reduced["D"]["execution_digest"])

    def test_frozen_budgets_capacity_pressure_and_fixed_fee_parity(self):
        cfg, p = data()
        p["volume"] = 30_000.
        sig = {(23, "AAA"): 1.}
        b = one(cfg, p, sig)
        s = b["scenarios"]
        self.assertAlmostEqual(s["fixed"]["net"], b["phase9"]["net"])
        self.assertGreater(s["double"]["cost"], b["cost"] * 1.99)
        self.assertLess(s["double"]["net"], b["net"])
        self.assertEqual(s["10x"]["capital"], 1_000_000.)
        self.assertAlmostEqual(s["10x"]["orders"][0]["notional"], .03)
        self.assertAlmostEqual(s["thin"]["orders"][0]["notional"], .075)
        self.assertEqual(s["thin"]["orders"][0]["effective_adv"], 7500.)
        self.assertGreater(s["thin"]["capacity_hits"], 0)
        self.assertLess(s["thin"]["fill_pct"], b["fill_pct"])
        self.assertEqual(b["decisions"], s["thin"]["decisions"])
        self.assertAlmostEqual(b["phase9"]["net"], -.2 * .002 / 1.001)

    def test_independent_phase9_ties_to_original_tape(self):
        cfg, p = data()
        frame, scores = frames(cfg, p, {(d, "AAA"): 1. for d in range(23, 38)})
        b = ex.evaluate(frame, p, scores, (), cfg, PLAN)["variants"]["D"]
        original = replay.Tape(frame, p, scores.fold, (), cfg).run(scores.D, method="D")[0]
        for field in ("net", "cost", "trades", "trades_sha256", "curve_sha256"):
            self.assertEqual(b["phase9"][field], original[field])

    def test_misalignment_non_daily_and_duplicate_clocks_are_rejected(self):
        cfg, p = data()
        f, s = frames(cfg, p, {})
        with self.assertRaises(ValueError):
            ex.evaluate(f, p, s.iloc[::-1], (), cfg, PLAN)
        with self.assertRaises(ValueError):
            ex.evaluate(f, p, s, (), cfg | {"mode": "breakout"}, PLAN)
        f.loc[46, "clock"] += 1
        with self.assertRaises(ValueError):
            ex.evaluate(f, p, s, (), cfg, PLAN)


class Tca(unittest.TestCase):
    def test_quote_factor_is_attached_only_after_the_final_mark(self):
        from winter_agents.alpha_lab.phase10.ten_exec_book import Account, Market
        cfg, p = data()
        frame, scores = frames(cfg, p, {(23, "AAA"): 1., (28, "BBB"): 2.})
        market = Market(frame, p, scores.fold, (), cfg)
        journal = Account(market, "D", "base")
        observed = []
        def factor(day, code):
            observed.append((day, len(journal.daily)))
            return 50.
        with patch.object(market.liquidity, "quote_factor", side_effect=factor):
            b = journal.run(market.offers(scores.D, "D"), lambda: None)
        self.assertEqual(len(observed), 4)
        self.assertEqual({size for _, size in observed}, {17})
        original = one(cfg, p, {(23, "AAA"): 1., (28, "BBB"): 2.})
        for key in ("ledger", "daily", "intent_digest", "fees", "net"):
            self.assertEqual(b[key], original[key])

    def test_ex_post_split_conversion_and_forward_reconciliation(self):
        cfg, p = data()
        p.loc[p.index < 50, "_quote"] = 200.
        b = one(cfg, p, {(23, "AAA"): 1.})
        # A 2:1 change in raw price has no windfall on the adjusted-price path.
        self.assertAlmostEqual(b["gross"], 0.)
        self.assertAlmostEqual(b["orders"][0]["dollar_adv"], 200_000_000.)
        restored = json.loads(json.dumps(ex.detail(b), allow_nan=False))
        raw = ex.template(restored).decode("utf-8-sig")
        rows = list(csv.reader(StringIO(raw)))
        self.assertEqual(rows[0], ["date", "symbol", "side", "shares", "vwap", "commission", "tax"])
        self.assertEqual(rows[1][3:], [""] * 4)
        rows[1][3:] = ["50", "200.2", "5", "0"]
        rows[2][3:] = ["100", "99.9", "5", "0"]
        out = StringIO(newline="")
        csv.writer(out).writerows(rows)
        from winter_agents import evidence_forward_tca as tca
        with patch.object(tca, "reconcile", wraps=tca.reconcile) as check:
            result = ex.reconcile(restored, out.getvalue().encode())
            self.assertEqual(check.call_count, 1)
        self.assertEqual(result["matched"], 2)
        self.assertEqual(result["evidence"], "self_reported_unverified")
        self.assertFalse(result["plan_modified"])
        self.assertFalse(result["execution_authorized"])
        self.assertAlmostEqual(result["rows"][0]["simulated_shares"], b["ledger"][0]["units"]/2)
        self.assertAlmostEqual(result["rows"][1]["simulated_shares"], b["ledger"][0]["units"])
        self.assertAlmostEqual(result["summary"]["observed_bps"], 15.)
        self.assertEqual(restored["orders"], b["orders"])
        with self.assertRaises(ValueError):
            ex.reconcile(restored, raw.encode())
        with self.assertRaises(ValueError):
            ex.reconcile(restored, b"account,date,symbol\n")
        restored["orders"][0]["opening_price"] = 88.
        with self.assertRaises(ValueError):
            ex.template(restored)

    def test_no_fabricated_quoted_prices_or_unverified_audits(self):
        cfg, p = data()
        p.loc[52, "_quote"] = np.nan
        b = one(cfg, p, {(23, "AAA"): 1.})
        rows = list(csv.reader(StringIO(ex.template(b).decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][2], "buy")
        with self.assertRaises(ValueError):
            ex.template(b["scenarios"]["double"])
        with self.assertRaises(ValueError):
            ex.template(ex.public(b))
