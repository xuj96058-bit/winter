"""Adversarial event clocks and independent cash examples. Synthetic data only."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.alpha_lab import events, hub, replay


# July 3 has 42 full five-minute bars. July 4 is an exchange holiday.
DAYS = pd.DatetimeIndex(["2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27",
                         "2024-06-28", "2024-07-01", "2024-07-02", "2024-07-03",
                         "2024-07-05", "2024-07-08", "2024-07-09", "2024-07-10",
                         "2024-07-11", "2024-07-12"])
HALF = 7
FEATURES = ["f_mom20", "f_vol20", "f_amihud_z", "f_dfa"]


def cfg(**kwargs):
    return dict(dict(horizon=2, mode="daily", train_days=2, folds=2, cost_bps=0,
                     top_k=1, hypothesis="momentum"), **kwargs)


def daily(names=("A",)):
    return pd.DataFrame([dict(day=d, symbol=s, member=True, volume=100., open=100., close=100.,
                              f_mom20=i + .5, f_vol20=i + .1, f_amihud_z=.25, f_dfa=.5)
                         for i, d in enumerate(DAYS) for s in names])


def folds(frame, settings):
    ids = np.zeros(len(DAYS), dtype=int)
    for i, part in enumerate(np.array_split(np.arange(settings["train_days"], len(DAYS)), settings["folds"]), 1):
        ids[part] = i
    return ids[DAYS.get_indexer(frame.day)]


def tape(panel, settings, witness=()):
    e = events.daily(panel, settings, FEATURES)
    return replay.Tape(e, panel, folds(e, settings), witness, settings)


def bars(d=HALF, symbol="A"):
    # Independent expected grid in summer EDT, including early closes.
    first = (DAYS[d].tz_localize("UTC") + pd.Timedelta(hours=13, minutes=30)).value // 1_000_000
    return pd.DataFrame([dict(symbol=symbol, day=DAYS[d], open=100. + .025 * j, close=100.03 + .025 * j,
                              high=100.08 + .025 * j, low=99.95 + .025 * j, volume=1e3 + 3 * j,
                              end_ms=first + 300_000 * (j + 1)) for j in range(42 if d == HALF else 78)])


def intraday(panel, source):
    with patch.object(hub, "bars", return_value=source):
        return events.breakout(None, panel, cfg(mode="breakout"), FEATURES)


class CandidateClocks(unittest.TestCase):
    def test_daily_clock_and_fee_target_ignore_future_membership(self):
        p = daily(("A", "B"))
        p.loc[5, "f_mom20"] = -.7
        p.loc[6, "open"] = 25.
        p.loc[7, "open"] = 80.
        p.loc[12, "open"] = 40.
        p.loc[13, "open"] = 70.
        p.loc[6:14, "member"] = False
        d = events.daily(p, cfg(horizon=3, cost_bps=20), FEATURES)
        self.assertTrue(d.loc[4:5].eligible.all())
        self.assertTrue(d.loc[6:14].target.isna().all())
        self.assertTrue((d.loc[4:5, "label_end"] == DAYS[6]).all())
        self.assertLess(d.loc[5, "formula"], 0)
        self.assertAlmostEqual(d.loc[4, "target"], 40 * .999 / (25 * 1.001) - 1)
        self.assertAlmostEqual(d.loc[5, "target"], 70 * .999 / (80 * 1.001) - 1)
        self.assertTrue(d.loc[20:, "target"].isna().all())
        self.assertTrue(d.loc[20:, "eligible"].all())
        self.assertTrue((d.loc[4:5, "entry_step"] > d.loc[4:5, "clock"]).all())

    def test_modified_future_keeps_each_prior_day_and_raw_formula_omissions(self):
        p = daily(("A", "B"))
        p.loc[[4, 9], "f_dfa"] = np.nan
        conf = cfg(hypothesis="discovery")
        d = events.daily(p, conf, FEATURES)
        self.assertTrue(d.loc[[4, 9]].eligible.all())
        self.assertTrue(d.loc[[4, 9]].formula.isna().all())
        self.assertTrue(d.loc[[4, 9]].target.notna().all())
        observable = ["day", "symbol", "eligible", "formula", "clock", *FEATURES]
        for i, date in enumerate(DAYS[:-1]):
            changed = p.copy()
            mask = changed.day > date
            changed.loc[mask, ["open", "close", "volume", *FEATURES]] = 99999. + i
            changed.loc[mask, "member"] = False
            other = events.daily(changed, conf, FEATURES)
            pd.testing.assert_frame_equal(d.loc[~mask, observable], other.loc[~mask, observable])

    def test_panel_cannot_mix_symbols_or_duplicate_an_observation(self):
        p = daily(("A", "B"))
        for q in (p.drop(index=8), pd.concat([p, p.tail(1)]), p.sort_values("symbol")):
            with self.assertRaises(ValueError):
                events.daily(q, cfg(), FEATURES)

    def test_breakout_uses_previous_session_and_no_later_bars(self):
        p = daily()
        short = bars()
        b = intraday(p, short)
        self.assertTrue(b.day.drop_duplicates().reset_index(drop=True).eq(pd.Series(DAYS)).all())
        e = b.loc[b.eligible]
        self.assertEqual(len(e), 4)
        self.assertTrue((e.f_mom20 == p.loc[HALF-1, "f_mom20"]).all())
        self.assertTrue((e.formula == p.loc[HALF-1, "f_mom20"]).all())
        first = e.iloc[0]
        self.assertAlmostEqual(first.f_session_fraction, 18 / 42)
        self.assertEqual(first.entry, short.loc[18, "open"])
        self.assertEqual(first.exit, short.loc[41, "open"])
        self.assertEqual(int(first.exit_step - first.entry_step), 23)
        self.assertTrue((e.label_end == DAYS[HALF]).all())
        p.loc[HALF:, ["close", "volume", *FEATURES]] = np.nan
        p.loc[HALF:, "member"] = False
        short.loc[18:, ["open", "close", "low", "high", "volume"]] *= .5
        new = intraday(p, short)
        late = new.loc[new.eligible].iloc[0]
        keys = ["eligible", "formula", "clock", "f_break", "f_ema_distance", "f_session_ret",
                "f_bar_range", "f_bar_volume", *FEATURES]
        pd.testing.assert_series_equal(first[keys], late[keys])
        self.assertNotEqual(first.entry, late.entry)

    def test_breakout_ema_exit_at_next_open_and_full_day_cutoff(self):
        p = daily()
        half = bars()
        half.loc[23, ["open", "high", "low", "close"]] = [100., 101., 69., 70.]
        half.loc[24, ["open", "low"]] = [72., 71.]
        full = bars(HALF+1)
        ev = intraday(p, pd.concat([half, full]))
        got = ev.loc[ev.eligible].iloc[0]
        self.assertEqual(got.exit, 72.)
        self.assertEqual(got.exit_step - got.entry_step, 6)
        last = ev.loc[ev.eligible].iloc[-1]
        self.assertEqual(last.exit, full.loc[77, "open"])
        self.assertEqual(last.entry, full.loc[72, "open"])

    def test_breakout_missing_midtrade_keeps_decision_but_cannot_close(self):
        p = daily()
        s = cfg(mode="breakout")
        full = intraday(p, bars())
        broken = intraday(p, bars().drop(index=19))
        before = full.loc[full.eligible].iloc[0]
        after = broken.loc[broken.eligible].iloc[0]
        self.assertEqual(after.entry, before.entry)
        self.assertTrue(np.isnan(after.exit) and np.isnan(after.target))
        self.assertEqual(after.entry_step, before.entry_step)
        engine = replay.Tape(broken, p, folds(broken, s), [], s)
        row, returns, _ = engine.run(np.ones(len(broken)))
        self.assertEqual(row["intents"], 1)
        self.assertEqual(row["unresolved"], 1)
        self.assertFalse(row["matched"])
        self.assertEqual(row["rejected"]["missing_exit"], 1)
        self.assertFalse(returns.any())


class ReplayAccounting(unittest.TestCase):
    def test_flat_prices_one_round_trip_and_both_fee_legs(self):
        p = daily()
        book = tape(p, cfg(cost_bps=20))
        scores = np.zeros(len(p))
        scores[2] = 1
        row, marks, _ = book.run(scores)
        self.assertEqual(row["trades"], 1)
        self.assertAlmostEqual(row["gross"], 0.)
        self.assertAlmostEqual(row["turnover"], 2 * .2 / 1.001)
        self.assertAlmostEqual(row["cost"], .2 * (1 - .999/1.001))
        self.assertAlmostEqual(row["net"], -row["cost"])
        self.assertAlmostEqual(row["drawdown"], row["cost"])
        self.assertAlmostEqual(row["net"], np.prod(1 + marks) - 1)
        self.assertLess(book.run(scores, friction=2.)[0]["net"], row["net"])

    def test_six_concurrent_positions_no_margin_no_duplicate_holdings(self):
        names = tuple("ABCDEFGH")
        p = daily(names)
        s = cfg(horizon=3, top_k=6, cost_bps=20)
        book = tape(p, s)
        scores = np.zeros(len(p))
        scores[p.day.between(DAYS[2], DAYS[4])] = 1.
        row, _, intents = book.run(scores)
        self.assertEqual(row["trades"], 6)
        self.assertEqual(row["active_names"], 6)
        self.assertEqual(list(intents.values()), [6])
        self.assertAlmostEqual(row["turnover"], 2 / 1.001)
        self.assertAlmostEqual(sum(row["attribution"].values()), row["net"], places=8)
        # Same-time exit proceeds cannot be used to order at the same opening price.
        scores[p.day == DAYS[5]] = 1.
        self.assertEqual(book.run(scores)[0]["trades"], 6)
        scores[p.day == DAYS[6]] = 1.
        self.assertEqual(book.run(scores)[0]["trades"], 12)

    def test_next_auction_gap_cannot_change_other_order_notional(self):
        s = cfg(top_k=6, horizon=2)
        for sale in (25.,500.):
            p = daily(tuple("ABCDEF"))
            p.loc[(p.day == DAYS[5]) & p.symbol.ne("F"), "open"] = sale
            p.loc[(p.day == DAYS[7]) & p.symbol.eq("F"), "open"] = 200.
            scores = np.zeros(len(p))
            scores[(p.day == DAYS[2]) & p.symbol.ne("F")] = 1.
            scores[(p.day == DAYS[4]) & p.symbol.eq("F")] = 1.
            row = tape(p,s).run(scores)[0]
            self.assertEqual(row["trades"],6)
            self.assertAlmostEqual(row["attribution"]["F"],1/6)

    def test_after_close_flag_fails_audit_without_vetoing_candidate(self):
        p = daily()
        s = cfg(mode="breakout")
        e = intraday(p,bars())
        baseline = replay.Tape(e,p,folds(e,s),[],s).run(np.ones(len(e)))[0]
        e["quality_issue"] = True
        book = replay.Tape(e,p,folds(e,s),[],s).run(np.ones(len(e)))[0]
        self.assertEqual(book["trades_sha256"],baseline["trades_sha256"])
        self.assertEqual(book["quality_issues"],1)
        self.assertFalse(book["matched"])

    def test_held_through_fold_with_no_reset_and_delayed_fill(self):
        p = daily()
        p.loc[7, "close"] = 110.
        p.loc[8, ["open", "close"]] = 120.
        p.loc[9, "open"] = 130.
        p.loc[10, "open"] = 150.
        book = tape(p, cfg())
        scores = np.zeros(len(p))
        scores[[0, 1, 6, 12, 13]] = 1.
        row, marks, _ = book.run(scores)
        self.assertEqual(row["trades"], 1)
        self.assertEqual(row["positive_folds"], 2)
        self.assertAlmostEqual(row["net"], .06)
        self.assertAlmostEqual(row["fold_returns"][0], .02)
        self.assertAlmostEqual(row["fold_returns"][1], 1.06 / 1.02 - 1)
        self.assertAlmostEqual(np.prod(1 + marks) - 1, .06)
        self.assertAlmostEqual(book.run(scores, delay=True)[0]["net"], .05)

    def test_witness_not_spent_and_missing_entry_does_not_promote_runner_up(self):
        p = daily(("A", "B", "C"))
        p.loc[(p.day == DAYS[3]) & (p.symbol == "A"), "open"] = np.nan
        p.loc[(p.day == DAYS[5]) & p.symbol.isin(["B", "C"]), "open"] = 200.
        score = np.zeros(len(p))
        score[p.day == DAYS[2]] = [2., 1., 3.]
        book = tape(p, cfg(), witness=("C",))
        ordinary = book.run(score)[0]
        self.assertEqual(ordinary["trades"], 0)
        self.assertEqual(ordinary["intents"], 1)
        self.assertEqual(ordinary["rejected"]["no_fill"], 1)
        self.assertAlmostEqual(ordinary["net"], 0.)
        diagnostic = book.run(score, witness=True)[0]
        self.assertEqual(diagnostic["active_names"], 1)
        self.assertAlmostEqual(diagnostic["net"], .2)
        self.assertEqual(set(diagnostic["attribution"]), {"C"})

    def test_no_fills_are_recorded_as_an_explicit_gate_failure(self):
        from winter_agents.alpha_lab import checks

        p = daily()
        p.loc[3, "open"] = np.nan
        s = cfg(cost_bps=20)
        ev = events.daily(p, s, FEATURES)
        scores = pd.DataFrame(dict(fold=folds(ev, s), raw=1., formula=1., lightgbm=1., shuffled=1.))
        agenda = dict(primary="lightgbm", control="formula")
        books, curves = replay.compare(ev, p, scores, [], s, agenda)
        result = checks.gate(dict(portfolio=books, agenda=agenda, config=s,
                                  learning=dict(trials=1, folds=[dict(fitted=["lightgbm"])]),
                                  decay=[]), curves, prior_trials=0)
        self.assertFalse(result["passed"])
        self.assertTrue(any("成交" in reason and "無法" in reason for reason in result["reasons"]))
        self.assertFalse(result["execution_authorized"])

    def test_missed_exit_freezes_mark_and_never_releases_capital(self):
        p = daily()
        p.loc[4, ["open", "close"]] = np.nan
        s = cfg(horizon=1)
        scores = np.ones(len(p))
        for quote in (50., 500.):
            p.loc[5:, "close"] = quote
            row, curve, _ = tape(p, s).run(scores)
            self.assertEqual(row["unresolved"], 1)
            self.assertEqual(row["intents"], 1)
            self.assertEqual(row["trades"], 0)
            self.assertFalse(row["matched"])
            self.assertEqual(row["rejected"]["missing_exit"], 1)
            self.assertAlmostEqual(row["net"], 0.)
            self.assertFalse(curve.any())

    def test_missing_daily_mark_blocks_admission_even_if_exit_observed(self):
        p = daily()
        p.loc[4, "close"] = np.nan
        p.loc[5, "open"] = 110.
        scores = np.zeros(len(p))
        scores[2] = 1.
        row, _, _ = tape(p, cfg()).run(scores)
        self.assertEqual(row["stale_marks"], 1)
        self.assertFalse(row["matched"])
        self.assertEqual(row["trades"], 1)
        self.assertAlmostEqual(row["net"], .02)

    def test_intraday_quota_and_non_overlapping_cash(self):
        s = cfg(mode="breakout", cost_bps=20)
        p = daily()
        e = intraday(p, bars())
        engine = replay.Tape(e, p, folds(e, s), [], s)
        active = e.loc[e.eligible].iloc[0]
        row, _, quota = engine.run(np.ones(len(e)))
        expected = .2 * (active.exit * .999 / (active.entry * 1.001) - 1)
        self.assertEqual(row["trades"], 1)
        self.assertAlmostEqual(row["net"], expected)
        self.assertEqual(engine.run(np.ones(len(e)), quotas={})[0]["trades"], 0)
        self.assertEqual(engine.run(np.ones(len(e)), quotas=quota)[0]["trades_sha256"], row["trades_sha256"])
        late = engine.run(np.ones(len(e)), delay=True)[0]
        self.assertAlmostEqual(late["net"], .2 * (active.exit * .999 / (active.delayed * 1.001) - 1))

    def test_fold_mismatch_and_turnover_baseline(self):
        p = daily()
        s = cfg(cost_bps=20)
        ev = events.daily(p, s, FEATURES)
        with self.assertRaises(ValueError):
            replay.Tape(ev, p, np.zeros(len(ev), dtype=int), [], s)
        known = folds(ev, s)
        with self.assertRaises(ValueError):
            replay.Tape(ev, p, known[:-1], [], s)
        for step in (-1, len(DAYS) * events.CLOCK, ev.clock.iloc[4] - 1):
            bad = ev.copy()
            bad.loc[5, "clock"] = step
            with self.assertRaises(ValueError):
                replay.Tape(bad, p, known, [], s)
        score = pd.DataFrame(dict(fold=folds(ev, s), raw=1., formula=1., lightgbm=0.))
        score.loc[[3, 6], "lightgbm"] = 1.
        books, curves = replay.compare(ev, p, score, [], s, dict(primary="lightgbm", control="formula"))
        self.assertEqual(books["turnover"]["intents"], books["lightgbm"]["intents"])
        np.testing.assert_array_equal(curves["turnover"], curves["lightgbm"])
        self.assertLess(books["lightgbm"]["stress_net"], books["lightgbm"]["net"])
