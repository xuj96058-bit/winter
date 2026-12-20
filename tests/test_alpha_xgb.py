"""Synthetic XGBoost contracts for development, one-shot inference and admission."""
from copy import deepcopy
from hashlib import sha256
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from winter_agents.alpha_lab import alpha_models as ml
from winter_agents.alpha_lab import checks, dependencies, learning
from tests.test_alpha_ml import panel, run_panel
from tests.test_alpha_diagnostics import experiment


PAIRS = (("xgboost", "xgb_basic", "xgb_shuffled", "xgb_"),
         ("xgb_filtered", "formula", "xgb_filtered_shuffled", "xgb_filtered_"))


class GainNames(TestCase):
    def test_total_gain_uses_post_screening_order_and_preserves_unused_gaps(self):
        keys = ["f_vol20","f_gap","f_mom20"]
        booster = Mock(feature_names=None)
        booster.get_score.return_value = {"f2":3., "f0":2.}
        self.assertEqual(ml._xgb_gain(booster,keys), {"f_vol20":2., "f_gap":0., "f_mom20":3.})
        booster.get_score.assert_called_once_with(importance_type="total_gain")
        booster.feature_names = keys
        booster.get_score.return_value = {"f_mom20":3., "f_vol20":2.}
        self.assertEqual(list(ml._xgb_gain(booster,keys).values()),[2.,0.,3.])
        for invalid in ({"f3":1.}, {"alien":5.}, {"f0":2., "f_vol20":1.},
                        {"f_gap":-5.}, {"f0":np.inf}, {"f0":np.nan}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                booster.get_score.return_value = invalid
                ml._xgb_gain(booster,keys)
        booster.get_score.return_value = {}
        booster.feature_names = keys[::-1]
        with self.assertRaises(ValueError):
            ml._xgb_gain(booster,keys)


@skipUnless("xgboost" in dependencies.models(), "optional Alpha Lab runtime")
class XGBDevelopment(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = panel(repeats=2)
        cls.kw = dict(features=[k for k in cls.f if k.startswith("f_")], basic=["f_gap"],
                      seed=952, witness=("S6","S7"))
        with patch.object(ml,"backends",wraps=ml.backends) as load:
            cls.s,cls.audit = run_panel(cls.f,**cls.kw,models=("xgboost",))
        load.assert_called_once_with(["xgboost"])

    def test_each_placebo_permutation_is_exactly_the_corresponding_purged_training_sample(self):
        f = self.f
        self.assertTrue(self.audit["complete"])
        self.assertEqual(self.audit["trial_detail"]["fits"],15)
        self.assertNotIn("lightgbm",self.audit["versions"])
        self.assertEqual(set(self.s),{"raw","formula","simple","fold","xgboost","xgb_basic",
                                     "xgb_filtered","xgb_shuffled","xgb_filtered_shuffled"})
        for primary, _, placebo, prefix in PAIRS:
            self.assertTrue(self.s[primary].notna().equals(self.s[placebo].notna()))
            if primary=="xgb_filtered":
                self.assertTrue(self.s[primary][~(f.formula>0)].isna().all())
            self.assertGreater(self.audit["metrics"][primary]["rank_ic"],
                               self.audit["metrics"][placebo]["rank_ic"])
            self.assertTrue(self.audit[prefix+"interactions"])
            self.assertAlmostEqual(sum(e["importance"] for e in self.audit[prefix+"effects"]),1.)
            for fold in self.audit["folds"]:
                fits = fold["fits"]
                self.assertTrue(checks._paired_fit(fold,primary,placebo))
                self.assertEqual(fits[primary]["seed"],952+fold["fold"])
                self.assertAlmostEqual(sum(fold[prefix+"gain"].values()),1.)
                self.assertTrue(set(fold[prefix+"gain"])<=set(fold["views"][fits[primary]["view"]]["features"]))
                # f is already ordered by day, stock and occurrence. No cap or missing features.
                ordinary = ~f.symbol.isin(self.kw["witness"])
                take = ordinary & (f.label_end < pd.Timestamp(fold["embargo"]))
                if primary=="xgb_filtered":
                    take &= f.formula > 0
                y = f.loc[take,"target"].to_numpy(dtype="<f8")
                permuted = np.random.default_rng(952+fold["fold"]).permutation(y)
                self.assertEqual(fits[primary]["target_sha256"],sha256(y.tobytes()).hexdigest())
                self.assertEqual(fits[placebo]["target_sha256"],sha256(permuted.tobytes()).hexdigest())
                self.assertEqual(fits[primary]["rows"],len(y))
                ids = np.flatnonzero(ordinary & (self.s.fold==fold["fold"]) & self.s[primary].notna())
                self.assertEqual(fits[primary]["ordinary_rows_sha256"],sha256(ids.astype("<i8").tobytes()).hexdigest())

    def test_formula_rejects_and_witness_targets_cannot_change_filtered_fits_or_explanations(self):
        f = self.f.copy()
        masked = (f.formula<=0) | f.symbol.isin(self.kw["witness"])
        f.loc[masked & f.target.notna(),"target"] = -.20
        s,audit = run_panel(f,**self.kw,models=("xgboost",))
        for key in ("xgb_filtered","xgb_filtered_shuffled"):
            self.assertTrue(s[key].equals(self.s[key]))
        for key in ("xgb_filtered_effects","xgb_filtered_interactions"):
            self.assertEqual(audit[key],self.audit[key])
        self.assertFalse(s.xgboost.equals(self.s.xgboost))

    def test_ablation_and_locked_pair_have_no_dependency_on_the_other_backend(self):
        dev = self.f[self.s.fold==0].copy()
        blind = self.f[self.s.fold>0].reset_index(drop=True)
        for primary, control, _, prefix in PAIRS:
            pair = (primary,control)
            key = self.audit[prefix+"effects"][0]["feature"]
            with patch.object(ml,"backends",wraps=ml.backends) as load:
                _,audit = learning.ablate(self.f,**self.kw,variants=pair,train_days=90,folds=3,omit_feature=key)
                lock = learning.freeze(dev,**self.kw,variants=pair)
            self.assertEqual([c.args[0] for c in load.call_args_list],[["xgboost"],["xgboost"]])
            self.assertTrue(audit["complete"])
            self.assertNotEqual(audit["ordinary_score_sha256"][primary],self.audit["ordinary_score_sha256"][primary])
            for fold in audit["folds"]:
                self.assertNotIn(key,fold["views"][fold["fits"][primary]["view"]]["features"])
            self.assertTrue(lock.audit[prefix+"effects"])
            self.assertEqual(lock.audit["folds"][0][prefix+"gain"],self.audit["folds"][0][prefix+"gain"])
            with patch.object(ml,"fit",side_effect=AssertionError("refit")):
                scores,report = lock.predict(blind.drop(columns=["label_end","target"]))
                changed,other = lock.predict(blind.assign(target="never parse",label_end="never parse"))
            pd.testing.assert_frame_equal(scores,changed,check_exact=True)
            self.assertEqual(report,other)
            self.assertEqual(report["refits"],0)
            self.assertEqual(set(scores),{*pair,"fold"})
            first = self.s.loc[self.s.fold==1,scores.columns].reset_index(drop=True)
            pd.testing.assert_frame_equal(scores.iloc[:len(first)],first,check_exact=True)
            ids = ~blind.symbol.isin(self.kw["witness"])
            expected = sha256(scores.loc[ids,primary].to_numpy(dtype="<f8").tobytes()).hexdigest()
            self.assertEqual(report["ordinary_score_sha256"][primary],expected)

    def test_empty_filter_never_substitutes_broad_predictions(self):
        f = self.f.assign(formula=-1.)
        s,a = run_panel(f,**self.kw,models=("xgboost",))
        self.assertFalse(a["complete"])
        self.assertTrue(s.xgb_filtered.isna().all() and s.xgb_filtered_shuffled.isna().all())
        self.assertEqual(a["xgb_filtered_effects"],[])
        self.assertEqual(a["xgb_filtered_interactions"],[])
        self.assertTrue(s.xgboost.equals(self.s.xgboost))
        with self.assertRaises(ml.Insufficient):
            learning.freeze(f,**self.kw,variants=("xgb_filtered","formula"))


class XGBAdmission(TestCase):
    def test_only_registered_xgb_arms_and_their_own_placebos_count(self):
        for theory, (primary,control,placebo,prefix) in zip(("discovery","momentum"), PAIRS):
            report,returns = experiment(hypothesis=theory,xgb=True)
            original = checks.gate(report,returns,7)
            self.assertTrue(original["passed"],original["reasons"])
            report["diagnostics"] = {"trials":23}
            counted = checks.gate(report,returns,7)
            self.assertEqual(counted["new_trials"],original["new_trials"]+23)
            self.assertEqual(counted["trials"],original["trials"]+23)
            for name in (primary,control,placebo,"turnover"):
                for changes in (dict(matched=False),dict(trades=0),dict(rejected={"no_fill":1}),
                                dict(stale_marks=1),dict(unresolved=1),dict(quality_issues=1)):
                    altered = deepcopy(report)
                    altered["portfolio"][name].update(changes)
                    with self.subTest(primary=primary,arm=name,changes=changes):
                        self.assertFalse(checks.gate(altered,returns,0)["passed"])
                altered = deepcopy(report)
                del altered["portfolio"][name]
                self.assertFalse(checks.gate(altered,returns,0)["passed"])
                self.assertFalse(checks.gate(report,{k:v for k,v in returns.items() if k!=name},0)["passed"])
                self.assertFalse(checks.gate(report,{**returns,name:returns[name][1:]},0)["passed"])
                if name!=primary:
                    altered = deepcopy(report)
                    altered["portfolio"][name]["net"] = report["portfolio"][primary]["net"]
                    self.assertFalse(checks.gate(altered,returns,0)["passed"])
            altered = deepcopy(report)
            del altered["learning"][prefix+"effects"]
            self.assertFalse(checks.gate(altered,returns,0)["passed"])
            altered = deepcopy(report)
            altered["sensitivity"][1]["omit_feature"] = "f_gap"
            self.assertFalse(checks.gate(altered,returns,0)["passed"])

    def test_equal_counts_but_different_rows_seed_backend_or_unchanged_target_fail_closed(self):
        for theory, (primary,control,placebo,_) in zip(("discovery","momentum"), PAIRS):
            report,returns = experiment(hypothesis=theory,xgb=True)
            fold = report["learning"]["folds"][0]
            for changes in (dict(view="basic"),dict(backend="lightgbm"),dict(seed=998),
                            dict(target_sha256=fold["fits"][primary]["target_sha256"]),
                            dict(design_sha256="e"*64),dict(ordinary_rows_sha256="e"*64)):
                altered = deepcopy(report)
                altered["learning"]["folds"][0]["fits"][placebo].update(changes)
                with self.subTest(primary=primary,changes=changes):
                    result = checks.gate(altered,returns,0)
                    self.assertFalse(result["passed"])
                    self.assertTrue(any("打亂" in r for r in result["reasons"]))
            if control=="formula":
                fold["formula_pass"] = 0
            else:
                fold["fitted"].remove(control)
            self.assertFalse(checks.gate(report,returns,0)["passed"])
