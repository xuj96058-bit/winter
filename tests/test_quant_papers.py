"""Offline causal, numerical and exposure checks for the four paper adaptations."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents import quant_papers as qp


def prices(returns, names, *, start="2019-01-01"):
    levels = 100 * np.cumprod(1 + np.vstack([np.zeros(len(names)), returns]), axis=0)
    dates = pd.bdate_range(start, periods=len(levels), tz="America/New_York", name="session")
    return pd.DataFrame(levels, columns=names, index=dates)


def panel():
    rng = np.random.default_rng(100)
    market = rng.normal(.0002, .01, 450)
    sectors = market[:, None] * np.linspace(.5, 1.5, 11) + rng.normal(0, .01, (450, 11))
    data = prices(np.column_stack([market, sectors]), ["SPY"] + [f"S{i}" for i in range(11)])
    data["^VIX"] = rng.uniform(10, 30, len(data))
    return data


class PaperSignals(unittest.TestCase):
    def test_metadata_variant_warmup_gross_and_preservation(self):
        data = panel()
        original = data.copy()
        self.assertEqual(set(qp.PAPERS), {"tsmom", "bab", "stat_arb", "vrp"})
        for kind, info in qp.PAPERS.items():
            self.assertTrue(all(info[field] for field in ("title", "authors", "limitations", "description")))
            self.assertTrue(info["source"].startswith("https://"))
            self.assertEqual(len(set(info["windows"])), 3)
            for variant, length in zip((-1, 0, 1), info["windows"]):
                with self.subTest(kind=kind, variant=variant):
                    out = qp.weights(kind, data, variant=variant)
                    self.assertTrue(data.index.identical(out.index))
                    self.assertTrue(data.columns.identical(out.columns))
                    self.assertTrue(np.isfinite(out.to_numpy()).all())
                    self.assertFalse(out.iloc[:length].to_numpy().any())
                    self.assertTrue(out.iloc[length:].to_numpy().any())
                    self.assertFalse(out["^VIX"].any())
                    self.assertLessEqual(out.abs().sum(axis=1).max(), 1 + 1e-12)
                    self.assertFalse(qp.weights(kind, data.iloc[:length], variant=variant).to_numpy().any())
        pd.testing.assert_frame_equal(data, original)

    def test_no_future_prices_or_cross_section_enter_prior_decisions(self):
        original = panel()
        changed = original.copy()
        changed.iloc[329:] *= np.linspace(.15, 2.5, len(original.columns))
        for kind in qp.PAPERS:
            for variant in (-1, 0, 1):
                with self.subTest(kind=kind, variant=variant):
                    before = qp.weights(kind, original.iloc[:329], variant=variant)
                    full = qp.weights(kind, changed, variant=variant)
                    pd.testing.assert_frame_equal(before, full.iloc[:329], check_exact=True)

    def test_market_proxy_reordering_and_adjusted_price_rebasing(self):
        assets = panel().drop(columns=["SPY", "^VIX"])
        rebased = (assets * np.linspace(.4, 1.5, assets.shape[1])).iloc[:, ::-1]
        for kind in ("tsmom", "bab", "stat_arb"):
            before = qp.weights(kind, assets)
            after = qp.weights(kind, rebased)[assets.columns]
            np.testing.assert_allclose(before, after, rtol=1e-10, atol=1e-12)
            pd.testing.assert_frame_equal(before.iloc[:331], qp.weights(kind, assets.iloc[:331]), check_exact=True)
            self.assertTrue(before.to_numpy().any())

    def test_tsmom_annual_sign_and_inverse_volatility(self):
        r = .002 + .001 * np.sin(np.arange(252))
        data = prices(np.column_stack([r, -2*r, np.zeros_like(r), r]), ["UP", "DOWN", "FLAT", "SPY"])
        out = qp.weights("tsmom", data)
        np.testing.assert_allclose(out.iloc[-1], [2/3, -1/3, 0, 0])
        self.assertEqual(qp.weights("tsmom", data[["SPY"]]).iloc[-1, 0], 1)
        data.iloc[-1, 0] = 50  # the observation at the current close can change today's decision
        self.assertLess(qp.weights("tsmom", data).iloc[-1, 0], 0)

    def test_bab_matches_rank_weighted_shrunken_market_exposures(self):
        r = .01 * np.sin(np.arange(252))
        data = prices(np.column_stack([.5*r, r, 1.5*r, r]), ["LOW", "MID", "HIGH", "SPY"])
        for df in [data, data.drop(columns="SPY")]:
            out = qp.weights("bab", df)
            # The unshrunk beta vector (.5, 1, 1.5) becomes (.7, 1, 1.3).
            # Long and short contribute the same estimated market exposure.
            np.testing.assert_allclose(out.iloc[-1, :3], [.65, 0, -.35])
            self.assertAlmostEqual(out.iloc[-1, :3] @ [.7, 1, 1.3], 0)
        self.assertFalse(qp.weights("bab", data)["SPY"].any())

    def test_flat_markets_and_unidentifiable_spreads_stay_in_cash(self):
        no_spread = prices(np.tile(np.sin(np.arange(400))[:, None] * .01, (1, 3)), ["A", "B", "SPY"])
        for kind in ("bab", "stat_arb"):
            self.assertFalse(qp.weights(kind, no_spread).to_numpy().any())
        flat = no_spread * 0 + 100
        for kind in ("tsmom", "bab", "stat_arb"):
            self.assertFalse(qp.weights(kind, flat).to_numpy().any())
        falling_beta = no_spread.copy()
        falling_beta["A"] = 100 * np.cumprod(1 - np.sin(np.arange(401)-1) * .01)
        self.assertFalse(qp.weights("bab", falling_beta).to_numpy().any())

    def test_stat_arb_scores_match_independent_two_regressions(self):
        df = panel().iloc[:61].drop(columns="^VIX")
        returns = df.pct_change(fill_method=None).iloc[1:]
        market = returns.pop("SPY").to_numpy()
        observed, hedge = qp._residual_scores(returns.to_numpy(), market, 60)
        expected = {}
        for j, column in enumerate(returns):
            design = np.column_stack([np.ones(60), market])
            fit = np.linalg.lstsq(design, returns[column], rcond=None)[0]
            self.assertAlmostEqual(hedge[0, j], fit[1])
            path = np.cumsum(returns[column].to_numpy() - design @ fit)
            lagged = np.column_stack([np.ones(59), path[:-1]])
            a, b = np.linalg.lstsq(lagged, path[1:], rcond=None)[0]
            if 0 < b < np.exp(-1/30):
                eps = path[1:] - (a + b * path[:-1])
                expected[j] = (a/(1-b), eps.std(ddof=1)/np.sqrt(1-b*b))
            else:
                self.assertTrue(np.isnan(observed[0, j]))
        self.assertGreater(len(expected), 1)
        center = np.mean([m for m, _ in expected.values()])
        for j, (m, sigma) in expected.items():
            self.assertAlmostEqual(observed[0, j], -(m-center)/sigma, places=10)

    def test_stat_arb_holds_until_exit_and_hedges_without_trading_index(self):
        scores = np.array([[-1.4], [-.6], [-.5], [1.3], [.8], [.75], [-1.9], [np.nan]])
        beta = np.full_like(scores, .5)
        df = panel().iloc[:60+len(scores)][["SPY", "S0", "^VIX"]]
        with patch.object(qp, "_residual_scores", return_value=(scores, beta)):
            out = qp.weights("stat_arb", df).iloc[60:]
        np.testing.assert_allclose(out["S0"], np.array([1, 1, 0, -1, -1, 0, 1, 0]) * (2/3))
        np.testing.assert_allclose(out["SPY"], -.5*out["S0"])
        self.assertFalse(out["^VIX"].any())

    def test_stat_arb_is_hedged_against_observed_or_equal_weight_factor(self):
        for include_spy in [False, True]:
            df = panel().drop(columns="^VIX")
            if not include_spy:
                df = df.drop(columns="SPY")
            out = qp.weights("stat_arb", df)
            ret = df.pct_change(fill_method=None)
            factor = ret["SPY"] if include_spy else ret.mean(axis=1)
            self.assertTrue(out.to_numpy().any())
            for i in (65, 150, 401):
                sample = ret.iloc[i-59:i+1]
                m = factor.iloc[i-59:i+1]
                beta = sample.apply(lambda x: x.cov(m) / m.var())
                self.assertAlmostEqual(out.iloc[i] @ beta, 0, places=10)

    def test_vrp_uses_lagged_daily_log_variance_and_only_allocates_to_spy(self):
        dates = pd.bdate_range("2018-02-01", periods=25)
        df = pd.DataFrame({"^VIX": 16., "SPY": 100 * np.exp(.01*np.arange(25)), "XLF": 30.}, index=dates)
        # Implied break-even VIX = 100 * sqrt(252 * .01**2) = 15.8745.
        # Subtracting the mean return would instead give zero variance.
        df.iloc[22, 0] = 15.8
        df.iloc[24, 1] *= .8
        out = qp.weights("vrp", df)
        np.testing.assert_equal(out["SPY"].to_numpy(), [0]*21 + [1, 0, 1, 0])
        self.assertFalse(out[["^VIX", "XLF"]].to_numpy().any())
        df.index = pd.bdate_range("2002-02-01", periods=25)
        self.assertFalse(qp.weights("vrp", df).to_numpy().any())

    def test_input_contract_and_no_missing_price_fills(self):
        data = panel()
        for invalid in [data.iloc[::-1], data.reset_index(drop=True), data.iloc[[0, 0, 1]],
                        data.iloc[:, [0, 1, 1]], data.assign(S0=True), data.assign(S0="100"),
                        data.assign(S0=0), data.assign(S0=-1), data.assign(S0=np.inf), data.assign(S0=np.nan),
                        data.assign(S0=1+2j), data.assign(spy=1.), data.assign(VIX=18.)]:
            with self.assertRaises(ValueError):
                qp.weights("tsmom", invalid)
        for value in (-2, 2, 0., True, "0", None):
            with self.assertRaises(ValueError):
                qp.weights("tsmom", data, variant=value)
        for kind, tickers in [("vrp", ["SPY"]), ("vrp", ["^VIX"]), ("stat_arb", ["S1"]),
                              ("bab", ["S2", "SPY"]), ("other", ["S0"])]:
            with self.assertRaises(ValueError):
                qp.weights(kind, data[tickers])
