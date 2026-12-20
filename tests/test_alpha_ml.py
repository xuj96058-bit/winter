"""Synthetic causal clock, controls, diagnostics, native booster and leakage tests."""
from __future__ import annotations

import json
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.alpha_lab import alpha_models as ml
from winter_agents.alpha_lab import dependencies, learning, validation


def panel(days=180, names=8, repeats=1):
    # Decision-time features plus a nonlinear synthetic outcome, payable 3 sessions later.
    rng = np.random.default_rng(81)
    d = pd.bdate_range("2010-01-04", periods=days+3)
    i = np.repeat(np.arange(days), names*repeats)
    x,y,z = rng.normal(size=(3,len(i)))
    f = pd.DataFrame(dict(
        day=d[i], symbol=np.tile(np.repeat([f"S{j}" for j in range(names)], repeats), days),
        eligible=np.ones(len(i),dtype=bool), formula=x + rng.normal(size=len(i)),
        target=.019*x+.015*y+.011*x*y+.002*rng.normal(size=len(i))-.004,
        label_end=d[i+3], f_mom20=x, f_vol20=y, f_gap=z,
        f_blank=np.nan, f_constant=.1, f_duplicate=-x))
    f.loc[i >= days-3, "target"] = np.nan
    f.loc[i >= days-3, "label_end"] = pd.NaT
    return f


def run_panel(f, **kw):
    config = dict(features=[k for k in f if k.startswith("f_")], basic=["f_gap"],
                  train_days=90, folds=3, witness=("S6","S7"), models=("ridge","elastic"))
    return learning.predict(f, **{**config, **kw})


class DevelopmentClocks(TestCase):
    def test_global_folds_embargo_and_overlapping_exit_purge(self):
        f = panel()
        scores, audit = run_panel(f)
        self.assertTrue(audit["complete"])
        self.assertFalse(audit["execution_authorized"])
        self.assertTrue(audit["research_only"])
        self.assertEqual(len(audit["folds"]),3)
        for i, fold in enumerate(audit["folds"]):
            self.assertLess(fold["label_end"],fold["embargo"])
            self.assertLess(fold["embargo"],fold["test_start"])
            self.assertEqual(fold["purged_rows"],4*6)
            self.assertEqual(fold["train_rows"],(90+i*30-4)*6)
            self.assertEqual(fold["test_rows"],30*8)
            self.assertEqual(fold["witness_rows"],30*2)
            self.assertEqual(fold["ordinary_rows"],30*6)
            self.assertEqual(fold["fits"]["ridge"]["predictions"],30*6)
            self.assertEqual(fold["fits"]["ridge"]["witness_predictions"],30*2)
            self.assertEqual(fold["train_symbols"],6)
            block = scores.fold == i+1
            self.assertEqual(fold["test_start"], str(f.day[block].min().date()))
            self.assertEqual(fold["test_end"], str(f.day[block].max().date()))
        self.assertEqual(scores.fold.groupby(f.day).nunique().max(),1)
        self.assertTrue(scores.loc[scores.fold == 0].drop(columns="fold").isna().all().all())
        self.assertEqual(audit["metrics"]["ridge"]["labeled"],87*6)
        self.assertEqual(audit["metrics"]["ridge"]["scored"],90*6)
        self.assertEqual(audit["witness_metrics"]["ridge"]["labeled"],87*2)
        self.assertTrue(scores.loc[f.target.isna(),"ridge"].notna().all())
        self.assertEqual(audit["trials"],sum(audit["trial_detail"].values()))
        self.assertEqual(audit["trial_detail"]["fits"],6)
        json.dumps(audit,allow_nan=False)

    def test_duplicate_events_share_session_and_same_day_labels_are_allowed(self):
        f = panel(repeats=3)
        f["label_end"] = f.day
        f.loc[f.target.isna(), "target"] = .01
        scores, audit = run_panel(f)
        self.assertEqual(audit["folds"][0]["purged_rows"],18)
        # The final three sessions have no target dispersion and no rank IC.
        self.assertEqual(audit["metrics"]["ridge"]["ic_days"],87)
        self.assertEqual(scores.fold.groupby(f.day).nunique().max(),1)
        self.assertEqual(audit["metrics"]["simple"]["positive"],18*6*3)
        self.assertIsNone(audit["metrics"]["simple"]["rank_ic"])

    def test_ineligible_events_never_receive_scores_or_participate_in_fit(self):
        f = panel()
        f.loc[f.symbol == "S2","eligible"] = False
        s,a = run_panel(f)
        self.assertTrue(s.loc[~f.eligible].drop(columns="fold").isna().all().all())
        self.assertEqual(a["folds"][0]["train_symbols"],5)
        changed = f.copy()
        changed.loc[~f.eligible,["f_mom20","f_vol20"]] = 100.
        changed.loc[~f.eligible & f.target.notna(),"target"] = -.95
        s2,a2 = run_panel(changed)
        self.assertTrue(s.equals(s2))
        self.assertEqual(a,a2)

    def test_feature_screen_is_frozen_and_abstains_on_entirely_blank_rows(self):
        f = panel()
        f.loc[f.day >= f.day.unique()[90],"f_blank"] = 1.
        f.loc[800,"f_mom20"] = np.nan
        f.loc[801, ["f_mom20","f_vol20","f_gap"]] = np.nan
        s,a = run_panel(f)
        fold = a["folds"][0]
        self.assertEqual(fold["excluded"],dict(f_blank="sparse", f_duplicate="redundant:f_mom20",
                                                 f_constant="constant_or_extreme"))
        self.assertTrue(np.isfinite(s.loc[800, "ridge"]))
        self.assertTrue(np.isnan(s.loc[801,"ridge"]))
        self.assertEqual(s.loc[801,"raw"],1.)

    def test_first_fold_ignores_early_long_lived_labels(self):
        f = panel()
        ids = np.arange(40)
        f.loc[ids, "label_end"] = f.day.unique()[105]
        s,a = run_panel(f)
        f.loc[ids,"target"] = .20
        s2,a2 = run_panel(f)
        self.assertTrue(s.loc[s.fold == 1].equals(s2.loc[s.fold == 1]))
        self.assertEqual(a["folds"][0],a2["folds"][0])
        self.assertFalse(s.loc[s.fold == 2].equals(s2.loc[s.fold == 2]))

    def test_future_market_not_used_as_fit_or_factor_selection(self):
        f = panel()
        s,a = run_panel(f)
        future = f.day >= f.day.unique()[120]
        f.loc[future,["f_gap", "f_mom20","f_vol20","f_blank"]] = 2_000.
        f.loc[future,"target"] = np.nan
        f.loc[future,"label_end"] = pd.NaT
        s2,a2 = run_panel(f)
        self.assertTrue(s.loc[s.fold == 1].equals(s2.loc[s.fold == 1]))
        self.assertEqual(a["folds"][0],a2["folds"][0])

    def test_symbol_order_invariance_and_no_input_mutation(self):
        f = panel()
        before = f.copy(deep=True)
        s,_ = run_panel(f)
        self.assertTrue(f.equals(before))
        mixed = f.sample(frac=1, random_state=901)
        s2,_ = run_panel(mixed.reset_index(drop=True))
        pd.testing.assert_frame_equal(s.iloc[mixed.index].reset_index(drop=True), s2)

    def test_fixed_uniform_train_cap_is_recorded(self):
        with patch.object(ml,"MAX_SAMPLES",120):
            s,a = run_panel(panel())
            self.assertTrue(a["warnings"])
            self.assertEqual(a["folds"][0]["views"]["all"]["fit_rows"],120)
            self.assertGreater(a["folds"][0]["views"]["all"]["available_rows"],120)
            self.assertTrue(run_panel(panel())[0].equals(s))

    def test_sparse_or_no_target_variation_never_substitutes_a_pair_of_zeros(self):
        f = panel()
        f.loc[f.target.notna(),"target"] = .001
        s,a = run_panel(f)
        self.assertFalse(a["complete"])
        self.assertTrue(s.ridge.isna().all())
        self.assertTrue(a["warnings"])
        self.assertEqual(a["folds"][0]["status"],"insufficient")
        self.assertEqual(a["metrics"]["ridge"]["scored"],0)
        self.assertIsNone(a["metrics"]["ridge"]["rank_ic"])
        self.assertIsNone(a["metrics"]["ridge"]["positive_net_bp"])
        self.assertGreater(a["trials"],len(s.columns)-1)

    def test_blank_fold_appears_as_a_failure_not_an_active_zero(self):
        f = panel()
        f.loc[(f.day >= f.day.unique()[90]) & (f.day < f.day.unique()[120]),"eligible"] = False
        s,a = run_panel(f)
        self.assertFalse(a["complete"])
        self.assertEqual(a["folds"][0]["status"],"insufficient")
        self.assertEqual(a["folds"][0]["test_rows"],0)
        self.assertTrue(s.loc[s.fold==1, "raw"].isna().all())

    def test_cross_symbol_predictions_do_not_count_towards_admission(self):
        f = panel()
        future = f.day >= f.day.unique()[90]
        held = f.symbol.isin(["S6","S7"])
        f.loc[future & ~held,"eligible"] = False
        f.loc[future & held,"formula"] = 1.
        s,a = run_panel(f)
        self.assertFalse(a["complete"])
        self.assertTrue(s.loc[future & held,"ridge"].notna().all())
        for fold in a["folds"]:
            self.assertEqual(fold["ordinary_rows"],0)
            self.assertEqual(fold["formula_pass"],0)
            self.assertEqual(fold["witness_formula_pass"],60)
            self.assertEqual(fold["fits"]["ridge"]["predictions"],0)
            self.assertEqual(fold["fits"]["ridge"]["witness_predictions"],60)

    def test_cancel_callback_is_not_swallowed(self):
        def stop():
            raise RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            run_panel(panel(),tick=stop)

    def test_invalid_contracts_are_rejected_before_learning(self):
        f = panel()
        for cfg in (dict(seed=True),dict(folds=25),dict(train_days=178),dict(witness="S6"),
                    dict(features=["target"]),dict(features=["f_ret"]),dict(models=["bad"]),
                    dict(features=["f_gap","f_gap"]),dict(basic=["target"]),
                    dict(witness=["S0","S0"])):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                run_panel(f,**cfg)
        for bad in (f.assign(day=f.day.dt.tz_localize("UTC")),f.assign(label_end=f.day-pd.Timedelta(1,"D")),
                    f.assign(label_end=pd.NaT), f.assign(eligible=1), f.assign(formula=np.inf),
                    f.assign(day=f.day+pd.Timedelta(5,"m")), f.assign(f_gap="bad"), f.iloc[1:],
                    f.assign(f_target=f.target), f.assign(f_future_outcome=f.target)):
            with self.assertRaises(ValueError):
                run_panel(bad)

    def test_missing_requested_booster_fails_closed(self):
        with patch.dict("sys.modules",{"lightgbm":None}), self.assertRaises(ValueError):
            run_panel(panel(),models=("ridge","lightgbm"))


class IndependentChecks(TestCase):
    def test_regularized_linear_solvers_agree_with_closed_form(self):
        f = panel()
        scores, audit = run_panel(f, features=["f_mom20"],basic=["f_mom20"])
        train = f[(f.day < f.day.unique()[86]) & ~f.symbol.isin(["S6","S7"])]
        x = train.f_mom20.to_numpy()
        lo, hi = np.quantile(x,[.005,.995])
        x = np.clip(x,lo,hi)
        y = train.target.to_numpy()
        z = (x-x.mean())/x.std()
        test = scores.fold==1
        t = (np.clip(f.f_mom20[test],lo,hi)-x.mean())/x.std()
        cross = np.mean(z*(y-y.mean()))
        for name,penalty in (("ridge",0),("elastic",.0003)):
            b = np.sign(cross)*max(abs(cross)-penalty,0.)/(1+.12)
            np.testing.assert_allclose(scores.loc[test,name],b*t+y.mean(),atol=1e-12)
            self.assertEqual(audit["folds"][0]["fits"][name]["model"]["n"],len(train))

    def test_rank_ic_is_not_dominated_by_repeat_events_or_silent_columns(self):
        f = panel(days=40,names=4,repeats=2)
        f["target"] = f.symbol.str.slice(1).astype(float)*.01
        f["formula"] = -f.target
        f["label_end"] = f.day
        _,a = run_panel(f,witness=(),train_days=30,folds=2)
        q = a["metrics"]["formula"]
        self.assertAlmostEqual(q["rank_ic"],-1.)
        self.assertAlmostEqual(q["spread_bp"],-300.)
        self.assertEqual(q["ic_days"],10)
        self.assertEqual(q["fold_ic"],[-1.,-1.])
        self.assertIsNone(a["metrics"]["raw"]["rank_ic"])
        self.assertIsNone(a["metrics"]["raw"]["spread_bp"])


@skipUnless({"lightgbm","xgboost"} <= set(dependencies.models()), "optional Alpha Lab runtime")
class NativeModels(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = panel()
        cls.s, cls.a = run_panel(cls.f,models=learning.MODELS)

    def test_replay_is_exact_and_native_provenance_is_reported(self):
        scores,a = run_panel(self.f,models=learning.MODELS)
        pd.testing.assert_frame_equal(self.s,scores,check_exact=True)
        self.assertEqual(self.a,a)
        self.assertEqual(set(scores),{"raw","formula","simple","ridge","elastic","lightgbm","xgboost",
                                      "filtered","filtered_shuffled","basic","shuffled","fold",
                                      "xgb_basic","xgb_filtered","xgb_shuffled","xgb_filtered_shuffled"})
        self.assertTrue(a["complete"])
        self.assertEqual(a["trial_detail"]["fits"],12*3)
        self.assertEqual(a["trials"],sum(a["trial_detail"].values()))
        for m in ("lightgbm","xgboost"):
            self.assertTrue(a["versions"][m])
            self.assertGreater(a["metrics"][m]["rank_ic"],.65)
            self.assertEqual(len(a["folds"][0]["fits"][m]["model_sha256"]),64)
        self.assertGreater(a["metrics"]["lightgbm"]["rank_ic"],a["metrics"]["shuffled"]["rank_ic"])
        self.assertEqual(a["effects"][0]["feature"],"f_mom20")
        self.assertAlmostEqual(sum(r["importance"] for r in a["effects"]),1.)
        self.assertGreater(a["interactions"][0]["interaction_bp"],20.)
        self.assertAlmostEqual(sum(r["importance"] for r in a["filtered_effects"]),1.)
        self.assertTrue(a["filtered_interactions"])
        probes = sum(len(f[prefix+"interactions"]) for f in a["folds"] for prefix in learning.EXPLAIN.values())
        self.assertEqual(a["trial_detail"]["interaction_probes"],probes)
        self.assertEqual(len(a["regimes"]),3*2*2)
        json.dumps(a, allow_nan=False)

    def test_witnesses_do_not_change_any_training_fit_or_ordinary_score(self):
        f = self.f.copy()
        held = f.symbol.isin(["S6","S7"])
        f.loc[held & f.target.notna(),"target"] = -.6
        f.loc[held,["f_gap","f_vol20","f_mom20"]] = .2
        s,a = run_panel(f,models=learning.MODELS)
        pd.testing.assert_frame_equal(self.s.loc[~held],s.loc[~held],check_exact=True)
        for k in ("folds","effects","regimes","interactions","metrics","ordinary_score_sha256",
                  "filtered_effects","filtered_interactions","xgb_effects","xgb_interactions",
                  "xgb_filtered_effects","xgb_filtered_interactions"):
            self.assertEqual(self.a[k],a[k])
        self.assertNotEqual(self.a["score_sha256"]["filtered"],a["score_sha256"]["filtered"])
        self.assertNotEqual(self.a["witness_metrics"],a["witness_metrics"])

    def test_filtered_refits_only_on_the_passed_population(self):
        f = self.f.copy()
        mask = f.formula <= 0
        f.loc[mask & f.target.notna(),"target"] = -.2
        f.loc[mask,["f_gap","f_vol20","f_mom20"]] *= -3.
        s,a = run_panel(f,models=learning.MODELS)
        self.assertTrue(s.filtered[mask].isna().all())
        self.assertTrue(s.filtered.equals(self.s.filtered))
        self.assertTrue(s.filtered_shuffled.equals(self.s.filtered_shuffled))
        self.assertTrue(s.filtered_shuffled.notna().equals(s.filtered.notna()))
        self.assertFalse(s.filtered.equals(s.filtered_shuffled))
        self.assertEqual(self.a["filtered_effects"],a["filtered_effects"])
        self.assertEqual(self.a["filtered_interactions"],a["filtered_interactions"])
        self.assertFalse(s.lightgbm.equals(self.s.lightgbm))
        for fold in a["folds"]:
            actual, placebo = (fold["fits"][k] for k in ("filtered", "filtered_shuffled"))
            self.assertEqual(actual["rows"],placebo["rows"])
            self.assertEqual(actual["predictions"],placebo["predictions"])
            self.assertEqual(actual["view"],placebo["view"])
            self.assertNotEqual(actual["target_sha256"],placebo["target_sha256"])
            self.assertLess(fold["fits"]["filtered"]["rows"],fold["fits"]["lightgbm"]["rows"])
            self.assertEqual(fold["views"]["basic"]["features"],["f_gap"])

    def test_broad_top_feature_can_be_inert_after_filtering(self):
        f = self.f.copy()
        rng = np.random.default_rng(17)
        f["f_gate_proxy"] = np.where(f.formula>0, 0., rng.normal(size=len(f)))
        target = np.where(f.formula>0, .02*f.f_vol20-.002, .08*f.f_gate_proxy)
        f["target"] = np.where(f.target.notna(), target, np.nan)
        scores, audit = run_panel(f,models=("lightgbm",))
        self.assertEqual(audit["effects"][0]["feature"], "f_gate_proxy")
        self.assertEqual(audit["filtered_effects"][0]["feature"], "f_vol20")
        for fold in audit["folds"]:
            self.assertNotIn("f_gate_proxy",fold["filtered_gain"])
            self.assertGreater(fold["filtered_gain"]["f_vol20"],0.)
        for field, changed in (("f_gate_proxy", False), ("f_vol20", True)):
            other, detail = learning.ablate(f,features=[k for k in f if k.startswith("f_")],
                basic=["f_gap"],train_days=90,folds=3,witness=("S6","S7"),
                variants=("filtered","formula"),omit_feature=field)
            self.assertTrue(detail["complete"])
            self.assertEqual(not scores.filtered.equals(other.filtered), changed)
            self.assertEqual(audit["ordinary_score_sha256"]["filtered"] !=
                             detail["ordinary_score_sha256"]["filtered"], changed)

    def test_last_fold_scores_do_not_depend_on_label_availability(self):
        f = self.f.copy()
        future = self.s.fold==3
        f.loc[future,"target"] = np.nan
        f.loc[future,"label_end"] = pd.NaT
        s,a = run_panel(f,models=learning.MODELS)
        pd.testing.assert_frame_equal(self.s,s,check_exact=True)
        self.assertEqual(a["score_sha256"],self.a["score_sha256"])
        self.assertEqual(a["effects"],self.a["effects"])
        self.assertEqual(a["metrics"]["lightgbm"]["fold_ic"][-1],None)

    def test_failed_formula_view_does_not_discard_valid_broad_model(self):
        f = self.f.assign(formula=np.nan)
        s,a = run_panel(f,models=learning.MODELS)
        self.assertTrue(s.filtered.isna().all())
        self.assertTrue(s.filtered_shuffled.isna().all())
        self.assertEqual(a["filtered_effects"],[])
        self.assertEqual(a["filtered_interactions"],[])
        self.assertTrue(s.lightgbm.equals(self.s.lightgbm))
        self.assertFalse(a["complete"])
        self.assertTrue(all(f["status"]=="partial" for f in a["folds"]))


class FrozenInference(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = panel()
        cls.dev = cls.f.iloc[:90*8].copy()
        cls.blind = cls.f.iloc[90*8:].reset_index(drop=True)
        cls.kw = dict(features=[k for k in cls.f if k.startswith("f_")],
                      basic=["f_gap"], witness=("S6", "S7"))

    def test_untouched_block_is_strictly_later_and_labels_are_not_consulted(self):
        variants = ("ridge", "elastic", "simple")
        lock = learning.freeze(self.dev, **self.kw, variants=variants)
        record = lock.audit
        self.assertLess(record["folds"][0]["label_end"], record["development_end"])
        self.assertEqual(record["folds"][0]["embargo"], record["development_end"])
        self.assertEqual(len(record["signature"]),64)
        with self.assertRaises(ValueError):
            lock.predict(self.f.iloc[89*8:].reset_index(drop=True))
        # Neither removing outcome columns nor replacing them with hostile objects can change a score.
        stripped = self.blind.drop(columns=["target", "label_end"])
        altered = self.blind.assign(target="do not parse", label_end="!!!")
        with patch.object(ml,"fit",side_effect=AssertionError("unexpected refit")):
            s,report = lock.predict(stripped)
            other,second = lock.predict(altered)
        self.assertEqual(report["refits"],0)
        self.assertEqual(report["predictions"]["ridge"],90*6)
        self.assertEqual(report["witness_predictions"]["ridge"],90*2)
        self.assertEqual(report,second)
        self.assertEqual(record,lock.audit)
        self.assertEqual(report["signature"],record["signature"])
        self.assertTrue((s.fold==1).all())
        pd.testing.assert_frame_equal(s,other,check_exact=True)

    def test_copy_of_lock_record_cannot_modify_model_and_shift_the_boundary(self):
        lock = learning.freeze(self.dev, **self.kw, variants=("ridge", "raw"))
        s,_ = lock.predict(self.blind)
        exposed = lock.audit
        exposed["development_end"] = "2000-01-01"
        exposed["folds"][0]["fits"]["ridge"]["model"]["coef"][0] = 8e8
        exposed["features"].clear()
        with self.assertRaises(ValueError):
            lock.predict(self.dev)
        self.assertTrue(lock.predict(self.blind)[0].equals(s))

    def test_freeze_must_abort_before_any_blind_read_if_required_arm_is_unfit(self):
        with self.assertRaises(ml.Insufficient):
            learning.freeze(self.dev.assign(target=np.nan),**self.kw,variants=("ridge","raw"))
        with self.assertRaises(ValueError):
            learning.freeze(self.dev,**self.kw,variants=("raw","formula"))
        with self.assertRaises(ValueError):
            learning.freeze(self.dev,**self.kw,variants=("ridge","unknown"))

    def test_omission_retrains_exactly_the_selected_arms_without_any_calendar_change(self):
        cfg = dict(variants=("ridge", "elastic", "formula"),train_days=90,folds=3,**self.kw)
        s,a = learning.ablate(self.f, **cfg, omit_symbol="S1")
        no_s1 = self.f.assign(eligible=self.f.symbol.ne("S1"))
        reference,_ = run_panel(no_s1)
        pd.testing.assert_frame_equal(s,reference[s.columns],check_exact=True)
        self.assertTrue(s.loc[self.f.symbol=="S1","ridge"].isna().all())
        self.assertEqual(a["ablation"]["omit_symbol"],"S1")
        self.assertEqual(a["trials"],sum(a["trial_detail"].values()))
        self.assertEqual(a["trial_detail"]["ablation"],1)
        # Drop the only copy of the volatility signal. The admission formula remains intact.
        drop,a = learning.ablate(self.f, **cfg, omit_feature="f_vol20")
        ref,_ = run_panel(self.f.drop(columns=["f_vol20"]))
        pd.testing.assert_frame_equal(drop,ref[drop.columns],check_exact=True)
        self.assertTrue(a["ablation"]["external_formula_unchanged"])
        self.assertTrue(all("f_vol20" not in f["features"] for f in a["folds"]))
        for options in ({}, {"omit_symbol":"no_such_ticker"}, {"omit_feature":"missing"},
                        {"omit_feature":"f_gap","omit_symbol":"S1"}):
            with self.assertRaises(ValueError):
                learning.ablate(self.f, **cfg, **options)

    @skipUnless({"lightgbm","xgboost"} <= set(dependencies.models()), "optional Alpha Lab runtime")
    def test_native_single_block_parity_and_future_feature_invariance(self):
        baseline,_ = run_panel(self.f,models=learning.MODELS,folds=1)
        reference = baseline.loc[baseline.fold==1].reset_index(drop=True)
        for variants in (("lightgbm", "basic"), ("filtered", "formula"), ("xgboost", "shuffled"),
                         ("xgboost","xgb_basic"), ("xgb_filtered","formula")):
            lock = learning.freeze(self.dev,**self.kw,variants=variants)
            altered = self.blind.copy()
            fields = ["f_gap", "f_mom20", "f_vol20", "formula"]
            altered.loc[80:,fields] = 1_000.
            prefix = self.blind.iloc[:80].copy()
            with patch.object(ml,"fit",side_effect=AssertionError("refit")):
                score,a = lock.predict(self.blind)
                short,_ = lock.predict(prefix)
                changed,_ = lock.predict(altered)
            self.assertEqual(a["predictions"].keys(),set(variants))
            self.assertTrue(a["complete"])
            pd.testing.assert_frame_equal(score, reference[score.columns],check_exact=True)
            pd.testing.assert_frame_equal(score.iloc[:80],short,check_exact=True)
            pd.testing.assert_frame_equal(score.iloc[:80],changed.iloc[:80],check_exact=True)
            no_future = self.dev.copy()
            no_future.loc[no_future.label_end >= no_future.day.max(),"target"] = -.40
            other = learning.freeze(no_future,**self.kw,variants=variants)
            self.assertEqual(lock.audit["signature"],other.audit["signature"])
            self.assertEqual(lock.audit["trials"],a["trials"])

