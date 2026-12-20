"""Phase 10 controls use synthetic point-in-time panels and real local boosters."""
from hashlib import sha256
import json
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests.test_alpha_ml import panel
from winter_agents.alpha_lab import alpha_models as ml
from winter_agents.alpha_lab import dependencies, learning, validation
from winter_agents.alpha_lab.phase10 import ten_matching, ten_models


_NATIVE = {"lightgbm", "xgboost"} <= set(dependencies.models())
_SEEDS = (929, 983, 1103)


def sample(days=115, names=8):
    f = panel(days, names)
    f["f_13f_activity"] = np.repeat(np.sin(np.arange(days)/4.), names)
    return f


def options(f, **changes):
    kw = dict(features=[k for k in f if k.startswith("f_")], basic=["f_gap"],
              witness=("S7",), train_days=70, folds=2, seeds=_SEEDS)
    return {**kw, **changes}


def digest(a, dtype="<f8"):
    return sha256(np.asarray(a, dtype=dtype).tobytes()).hexdigest()


class ShuffleSafety(TestCase):
    def setUp(self):
        f = sample()
        self.cal = validation.calendar(f, options(f)["features"], [], 70, 2, ("S7",))
        train, *_ = self.cal.split(1)
        self.ids = train[self.cal.formula[train] > 0]

    def test_invalid_permutation_never_reaches_a_model(self):
        ids, cal = self.ids, self.cal
        for order in (np.roll(np.arange(len(ids)), 1), np.zeros(len(ids), dtype=int),
                      np.arange(len(ids)-1), np.arange(len(ids))+1, np.arange(len(ids),dtype=float)):
            with patch.object(ten_matching,"permutation",return_value=order), self.assertRaises(ValueError):
                ten_matching.shuffled(cal, ids, 1, within_day=True)
        with self.assertRaises(ValueError):
            ten_matching.shuffled(cal, ids[::-1], 1, within_day=True)
        for bad in (cal.witness, cal.formula <= 0, ~np.isfinite(cal.y)):
            with self.assertRaises(ValueError):
                ten_matching.shuffled(cal, np.r_[ids,np.flatnonzero(bad)[0]], 1, within_day=True)

    def test_invalid_plan_fails_before_importing_boosters(self):
        f = sample()
        bad = (dict(seeds=[]), dict(seeds=[True]), dict(seeds=[1,1]), dict(seeds=[81823]),
               dict(seeds=[-50]), dict(seeds=tuple(range(65))), dict(seed=2**31), dict(model="ridge"),
               dict(reduced=1), dict(market=["f_removed"]), dict(features=["target"]))
        with patch.object(ml,"backends",side_effect=AssertionError("premature import")):
            for error in bad:
                with self.subTest(error=error), self.assertRaises(ValueError):
                    ten_models.predict(f, **options(f, **error))
            with self.assertRaises(ValueError):
                ten_models.predict(pd.concat([f,f.iloc[:1]],ignore_index=True), **options(f))
        with patch.object(ml,"backends",side_effect=ValueError("native missing")), self.assertRaisesRegex(
                ValueError, "native missing"):
            ten_models.predict(f, **options(f))


@skipUnless(_NATIVE, "optional Alpha Lab tree runtimes")
class DailyControls(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = sample()
        cls.f.loc[cls.f.index%31 == 0, "eligible"] = False
        cls.f.loc[cls.f.index%37 == 0, "formula"] = np.nan
        cls.f.loc[cls.f.index%53 == 0, "formula"] = 0.
        cls.kw = options(cls.f)
        cls.s, cls.a = ten_models.predict(cls.f, **cls.kw)

    def test_control_c_has_no_model_and_is_a_bitwise_mask_even_for_negative_values(self):
        f, s, a = self.f, self.s, self.a
        self.assertTrue(a["complete"] and a["c_reuse_verified"])
        self.assertTrue(a["research_only"] and not a["execution_authorized"])
        self.assertEqual(a["optional_failures"], [])
        self.assertEqual(a["trials"], sum(a["trial_detail"].values()))
        self.assertEqual(a["top_feature"], a["effects"][0]["feature"])
        self.assertAlmostEqual(sum(x["importance"] for x in a["effects"]), 1.)
        self.assertEqual(s.columns.tolist(), ["A","B","C","D","E_0","E_1","E_2","G","market","stock","F","fold"])
        self.assertTrue(s.loc[(s.fold == 0) | ~f.eligible].drop(columns="fold").isna().all().all())
        self.assertTrue(s.A.equals(f.formula.where(f.eligible & (s.fold > 0))))
        self.assertEqual(digest(s.B.where(f.formula > 0)), digest(s.C))
        self.assertTrue(s.C.lt(0).any())
        self.assertTrue(s.B[f.target.isna() & f.eligible].notna().all())
        for col in ("D","F","G","stock","market","E_0","E_1","E_2"):
            self.assertTrue(s.C.notna().equals(s[col].notna()))
        for b in a["folds"]:
            self.assertNotIn("C", b["fits"])
            self.assertNotIn("A", b["fits"])
            self.assertEqual(b["controls"]["C"]["refits"], 0)
            self.assertTrue(b["comparison"]["identical_C_D_rows"])
            self.assertLess(b["label_end"], b["embargo"])
            self.assertLess(b["embargo"], b["test_start"])
            self.assertEqual(b["views"]["market"]["features"], ["f_13f_activity"])
            self.assertNotIn("f_13f_activity", b["views"]["stock"]["features"])
            self.assertEqual(b["views"]["D"]["excluded"]["f_duplicate"], "redundant:f_mom20")
        self.assertEqual(s.market.groupby(f.day).nunique().max(), 1)
        for col in s:
            self.assertEqual(a["ordinary_score_sha256"][col], digest(s.loc[f.symbol.ne("S7"), col]))
        json.dumps(a, allow_nan=False)

    def test_both_real_backends_reproduce_phase9_and_reduced_does_not_refit_c(self):
        for model, names in (("lightgbm", ("filtered","filtered_shuffled")),
                             ("xgboost", ("xgb_filtered","xgb_filtered_shuffled"))):
            with self.subTest(model=model):
                kw = {**self.kw, "model":model}
                old_kw = {k:v for k,v in self.kw.items() if k != "seeds"}
                old, _ = learning.predict(self.f, **old_kw, seed=81823, models=(model,))
                s, a = ten_models.predict(self.f, **kw)
                for key, ref in zip(("A","B","D","G","fold"), ("formula", model, *names, "fold")):
                    self.assertTrue(s[key].equals(old[ref]), key)
                self.assertTrue(a["complete"])
                with patch.object(ml,"fit",wraps=ml.fit) as fit:
                    short, report = ten_models.predict(self.f, **kw, reduced=True)
                self.assertEqual(fit.call_count, 2*kw["folds"])
                self.assertEqual(report["required"], ["B","C","D"])
                self.assertEqual(report["seeds"], [])
                self.assertEqual(a["effects"],report["effects"])
                pd.testing.assert_frame_equal(short, s[["B","C","D","fold"]], check_exact=True)

    def test_all_64_seeds_preserve_every_days_filtered_labels_and_scoring_support(self):
        f = self.f.sample(frac=1., random_state=8221).reset_index(drop=True)
        kw = options(f, folds=1)
        del kw["seeds"]
        s,a = ten_models.predict(f, **kw)
        self.assertTrue(a["complete"])
        self.assertEqual(a["seeds"],[73001+977*i for i in range(64)])
        b = a["folds"][0]
        use = (f.eligible & f.symbol.ne("S7") & f.formula.gt(0) & f.label_end.lt(pd.Timestamp(b["embargo"]))
               & f.target.notna())
        history = f[use].sort_values(["day","symbol"])
        days, y = history.day.to_numpy(), history.target.to_numpy()
        self.assertEqual(b["fits"]["D"]["target_sha256"], digest(y))
        self.assertEqual(b["views"]["D"]["train_rows_sha256"], digest(history.index,"<i8"))
        seen = {digest(y)}
        for i,base in enumerate(a["seeds"]):
            name = f"E_{i}"
            info, fit = b["shuffles"][name], b["fits"][name]
            self.assertTrue(info["verified"] and info["same_day"] and info["bijective"])
            self.assertEqual(info["cross_day_rows"],0)
            self.assertEqual(fit["seed"], b["fits"]["D"]["seed"])
            self.assertEqual(info["seed"], base+1)
            rng = np.random.default_rng(base+1)
            ids = np.concatenate([rng.permutation(np.flatnonzero(days == day)) for day in np.unique(days)])
            self.assertEqual(info["target_sha256"], digest(y[ids]))
            self.assertEqual(info["source_row_sha256"], digest(history.index[ids],"<i8"))
            self.assertEqual(info["changed_rows"], int((y != y[ids]).sum()))
            self.assertNotIn(fit["target_sha256"], seen)
            seen.add(fit["target_sha256"])
            self.assertEqual(fit["design_sha256"], b["fits"]["D"]["design_sha256"])
            self.assertEqual(fit["ordinary_rows_sha256"], b["fits"]["D"]["ordinary_rows_sha256"])
            self.assertTrue(s[name].notna().equals(s.D.notna()))
        self.assertGreater(b["shuffles"]["G"]["cross_day_rows"], 0)
        self.assertNotIn(b["fits"]["G"]["target_sha256"], seen)

    def test_test_labels_embargo_and_witness_never_affect_earlier_predictions(self):
        f, s, a = self.f.copy(), self.s, self.a
        first = a["folds"][0]
        after = f.label_end.ge(pd.Timestamp(first["embargo"])) | f.symbol.eq("S7")
        f.loc[after, "target"] = np.nan
        f.loc[after, "label_end"] = pd.NaT
        f.loc[s.fold == 2,"f_vol20"] = 900.
        changed, audit = ten_models.predict(f, **self.kw)
        pd.testing.assert_frame_equal(changed[s.fold == 1],s[s.fold == 1],check_exact=True)
        self.assertEqual(audit["folds"][0]["fits"], first["fits"])
        self.assertEqual(audit["folds"][0]["shuffles"], first["shuffles"])

    def test_rejected_outcomes_cannot_enter_filtered_training_or_xgb_base_score(self):
        f = self.f.copy()
        f.loc[~f.formula.gt(0) & f.target.notna(), "target"] = -.67
        scores,a = ten_models.predict(f, **self.kw)
        self.assertFalse(scores.B.equals(self.s.B))
        for name in ("D","F","stock","market","E_0","E_1","E_2","G"):
            self.assertTrue(scores[name].equals(self.s[name]), name)
        self.assertEqual(a["effects"],self.a["effects"])
        f.loc[~f.formula.gt(0), "f_mom20"] = 7.
        changed, audit = ten_models.predict(f, **self.kw)
        self.assertEqual(audit["effects"],self.a["effects"])
        self.assertTrue(changed.D.equals(self.s.D))
        self.assertNotEqual(audit["folds"][0]["views"]["F"]["bounds"], self.a["folds"][0]["views"]["F"]["bounds"])


@skipUnless(_NATIVE, "optional Alpha Lab tree runtimes")
class FailureBoundaries(TestCase):
    def test_training_provenance_is_rechecked_after_preprocessing(self):
        f = sample()
        kw = options(f,folds=1)
        design = ml.design
        def corrupt(*args, **kwargs):
            data = design(*args, **kwargs)
            data.ids[0] = leaked
            return data
        with patch.object(ml,"design",side_effect=corrupt), patch.object(ml,"fit",side_effect=AssertionError("leak")):
            # Witness row, label maturing on the embargo, future row, duplicate.
            for leaked in (7, 66*8, 74*8, 1):
                with self.subTest(leaked=leaked), self.assertRaisesRegex(ValueError,"訓練矩陣"):
                    ten_models.predict(f, **kw)

    def test_f_inherits_b_preprocessing_and_leaf_parameter_without_using_b_labels(self):
        f = sample(130,20)
        for model, leaf in (("xgboost","min_child_weight"),("lightgbm","min_data_in_leaf")):
            kw = options(f, model=model, train_days=110, folds=1)
            s,a = ten_models.predict(f, **kw)
            self.assertTrue(a["complete"])
            block = a["folds"][0]
            b,d,pair = (block["fits"][key] for key in ("B","D","F"))
            for key in ("features","bounds","excluded"):
                self.assertEqual(block["views"]["F"][key], block["views"]["B"][key])
            self.assertEqual(pair["target_sha256"], d["target_sha256"])
            self.assertEqual(pair["rows"], d["rows"])
            self.assertLess(pair["rows"], b["rows"])
            self.assertEqual(pair["natural_leaf_minimum"], d["params"][leaf])
            self.assertEqual(pair["params"][leaf], b["params"][leaf])
            self.assertLess(d["params"][leaf], b["params"][leaf])
            self.assertFalse(block["comparison"]["identical_D_F_leaf"])
            self.assertTrue(block["comparison"]["identical_D_F_train_rows"])
            self.assertTrue(pair["matched_parameters"])
            self.assertTrue(s.C.notna().equals(s.F.notna()))
            if model == "xgboost":
                self.assertEqual(pair["params"]["base_score"], d["params"]["base_score"])
                self.assertNotEqual(pair["params"]["base_score"], b["params"]["base_score"])

    def test_subsampling_cannot_be_misreported_as_same_training_rows(self):
        f = sample(110,16)
        with patch.object(ml,"MAX_SAMPLES",240):
            s,a = ten_models.predict(f, **options(f,folds=1))
        b = a["folds"][0]
        self.assertTrue(a["complete"])
        self.assertFalse(b["comparison"]["identical_D_F_train_rows"])
        self.assertTrue(b["views"]["F"]["sampled"])
        self.assertEqual(b["views"]["D"]["fit_rows"],240)
        self.assertLess(b["views"]["F"]["fit_rows"],240)
        self.assertTrue(s.C.notna().equals(s.D.notna()))
        for e in b["shuffles"].values():
            self.assertEqual(e["row_sha256"],b["views"]["D"]["train_rows_sha256"])

    def test_f_and_missing_market_diagnostics_cannot_invalidate_the_main_pair(self):
        f = sample(120,20).drop(columns=["f_13f_activity"])
        f["formula"] = np.where(f.symbol.isin(["S0","S1","S2"]),1.,-1.)
        with patch.object(ml,"MAX_SAMPLES",125):
            s,a = ten_models.predict(f, **options(f,folds=1))
        self.assertTrue(a["complete"])
        self.assertEqual(set(a["optional_failures"]),{"F","market"})
        self.assertTrue(s.F.isna().all() and s.market.isna().all())
        self.assertTrue(s.D.equals(s.stock))
        self.assertLess(a["fitted_models"],a["trial_detail"]["fits"])
        self.assertTrue(a["warnings"])

    def test_no_ordinary_pass_cannot_be_rescued_by_witness_or_broad_scores(self):
        f = sample()
        f["formula"] = np.where(f.symbol.eq("S7"),1.,-1.)
        s,a = ten_models.predict(f, **options(f))
        self.assertFalse(a["complete"])
        self.assertEqual(a["top_feature"],"")
        self.assertTrue(s.C.notna().any())
        self.assertTrue(s.D.isna().all())
        self.assertTrue(s.E_0.isna().all())
        self.assertFalse(a["complete_by_arm"]["C"])
        self.assertFalse(a["complete_by_arm"]["A"])
        self.assertTrue(a["complete_by_arm"]["B"])
        for b in a["folds"]:
            self.assertFalse(b["controls"]["C"]["verified"])
            self.assertIn("D",b["errors"])
            self.assertEqual(b["formula_pass"],0)
            self.assertGreater(b["witness_formula_pass"],0)

    def test_ineligible_and_witness_features_and_targets_cannot_enter_training(self):
        f = sample()
        f.loc[f.symbol.eq("S1"),"eligible"] = False
        kw = options(f)
        s,a = ten_models.predict(f, **kw)
        hidden = ~f.eligible | f.symbol.eq("S7")
        f.loc[hidden, ["f_mom20","f_gap","f_vol20","f_13f_activity","formula"]] = -901.
        f.loc[hidden & f.target.notna(),"target"] = -.99
        changed, other = ten_models.predict(f, **kw)
        pd.testing.assert_frame_equal(changed[~hidden],s[~hidden],check_exact=True)
        self.assertEqual(a["ordinary_score_sha256"],other["ordinary_score_sha256"])
        self.assertEqual(a["effects"], other["effects"])
        for before, after in zip(a["folds"],other["folds"]):
            self.assertEqual(before["views"],after["views"])
            self.assertEqual(before["shuffles"],after["shuffles"])
            for key in before["fits"]:
                self.assertEqual(before["fits"][key]["model_sha256"],after["fits"][key]["model_sha256"])

    def test_only_days_within_day_variation_can_supply_evidence(self):
        f = sample()
        f["target"] = f["f_13f_activity"].where(f.label_end.notna())
        s,a = ten_models.predict(f, **options(f,folds=1))
        self.assertFalse(a["complete"])
        self.assertTrue(s.E_0.isna().all())
        self.assertTrue(s.D.notna().any() and s.G.notna().any())
        info = a["folds"][0]["shuffles"]["E_0"]
        self.assertGreater(info["moved_rows"], 0)
        self.assertEqual(info["changed_rows"], 0)
        self.assertFalse(info["verified"])
        self.assertTrue(a["complete_by_arm"]["G"])

    def test_repeated_target_assignments_do_not_inflate_permutation_count(self):
        f = sample()
        original = ten_matching.permutation
        def same(days, seed, *, within_day):
            return original(days,42 if within_day else seed,within_day=within_day)
        with patch.object(ten_matching,"permutation",side_effect=same):
            s,a = ten_models.predict(f, **options(f,folds=1))
        self.assertFalse(a["complete"])
        self.assertTrue(s.E_0.notna().any())
        self.assertTrue(s.E_1.isna().all() and s.E_2.isna().all())
        self.assertNotIn("E_1", a["folds"][0]["fitted"])

    def test_cross_sectional_market_feature_is_flagged_without_looking_into_future(self):
        f = sample()
        kw = options(f,folds=1)
        s,_ = ten_models.predict(f, **kw)
        date = f.day.iloc[-1]
        ids = f.index[(f.day == date) & (f.formula > 0) & f.symbol.ne("S7")]
        self.assertGreaterEqual(len(ids),2)
        f.loc[ids[0],"f_13f_activity"] += 1.
        changed,a = ten_models.predict(f, **kw)
        self.assertTrue(a["complete"])
        self.assertIn("market",a["optional_failures"])
        self.assertTrue(changed.market[f.day < date].equals(s.market[f.day < date]))
        self.assertTrue(changed.market[f.day == date].isna().all())
        f.loc[f.day < date,"f_13f_activity"] = f.loc[f.day < date,"f_gap"]
        changed,a = ten_models.predict(f, **kw)
        self.assertTrue(changed.market.isna().all())
        self.assertIn("market", a["folds"][0]["errors"])
        self.assertTrue(a["complete"])

    def test_different_scoring_coverage_blocks_the_contrast_even_if_both_fit(self):
        f = sample()
        f["f_conditional"] = f.f_vol20.where(f.formula.le(0))
        kw = options(f,features=["f_mom20","f_conditional"],basic=[],folds=1)
        last = f.index[-2]
        f.loc[last,["formula","f_mom20","f_conditional"]] = [1.,np.nan,.15]
        for reduced in (True, False):
            scores, audit = ten_models.predict(f,**kw,reduced=reduced)
            self.assertFalse(audit["complete"])
            self.assertFalse(audit["identical_C_D_rows"])
            self.assertTrue(audit["complete_by_arm"]["D"])
            self.assertTrue(np.isfinite(scores.C.iloc[last]))
            self.assertTrue(np.isnan(scores.D.iloc[last]))
            self.assertEqual(audit["folds"][0]["comparison"]["B_only"],["f_conditional"])
