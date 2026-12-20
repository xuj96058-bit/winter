"""Independent audit reconstruction. No files, external feeds or holdout rows."""
from copy import deepcopy
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np

from tests.test_alpha_ten_models import sample, options
from winter_agents.alpha_lab import alpha_models as ml, dependencies, learning
from winter_agents.alpha_lab.phase10 import ten_models, ten_verify


def run(f, **kwargs):
    kw = options(f, folds=1, seeds=ten_models.SEEDS, **kwargs)
    return ten_models.predict(f, **kw)


@skipUnless("xgboost" in dependencies.models(), "optional XGBoost runtime")
class VerifyAudit(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = sample().sample(frac=1., random_state=913).reset_index(drop=True)
        cls.f.loc[cls.f.index%23 == 0, "eligible"] = False
        cls.s, cls.a = run(cls.f)

    def test_verification_rebuilds_training_without_another_fit(self):
        self.assertTrue(self.a["complete"])
        with patch.object(ml, "fit", side_effect=AssertionError("unexpected refit")):
            self.assertTrue(ten_verify.validate_audit(self.f,self.s,self.a))
        f = self.f.copy()
        train = f.eligible & f.symbol.ne("S7") & f.formula.gt(0) & self.s.fold.eq(0)
        f.loc[train,"target"] *= -1
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(f,self.s,self.a)

    def test_relabelled_seeds_and_copied_fit_cannot_claim_distinct_permutations(self):
        for reset_seed in (False,True):
            a = deepcopy(self.a)
            b = a["folds"][0]
            original = b["shuffles"]["E_1"]["seed"]
            for field in ("fits", "shuffles"):
                b[field]["E_1"] = deepcopy(b[field]["E_0"])
            if reset_seed:
                b["shuffles"]["E_1"]["seed"] = original
            with self.assertRaises(ValueError):
                ten_verify.validate_audit(self.f,self.s,a)
        for field in ("row_sha256","source_row_sha256","target_sha256","changed_rows","cross_day_rows"):
            a = deepcopy(self.a)
            a["folds"][0]["shuffles"]["E_63"][field] = None
            with self.subTest(field=field), self.assertRaises(ValueError):
                ten_verify.validate_audit(self.f,self.s,a)

    def test_unchanged_masks_do_not_authorize_swapping_finite_outputs(self):
        s = self.s.assign(E_3=self.s.E_2)
        self.assertTrue(s.E_3.notna().equals(self.s.E_3.notna()))
        self.assertFalse(s.E_3.equals(self.s.E_3))
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(self.f,s,self.a)
        # Even if one digest set was incorrectly regenerated, the other is
        # checked independently for ordinary and diagnostic names.
        changed = deepcopy(self.a)
        changed["score_sha256"] = learning._fingerprints(s)
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(self.f,s,changed)
        s = self.s.copy()
        mask = self.f.symbol.eq("S7") & self.s.D.notna()
        self.assertTrue(mask.any())
        s.loc[mask,"D"] += .01
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(self.f,s,self.a)

    def test_documented_failed_draws_are_retained_even_when_labels_naturally_repeat(self):
        f = sample()
        # Most days have a constant cross section. On the first day only two
        # admitted stocks can exchange labels, so there are two possible targets.
        f["formula"] = 1.
        f.loc[2:7,"formula"] = -1.
        f["target"] = f.f_13f_activity.where(f.label_end.notna())
        f.loc[1,"target"] += .07
        s,a = run(f)
        self.assertFalse(a["complete"])
        self.assertEqual(sum(k.startswith("E_") for k in s),64)
        self.assertEqual(sum(k.startswith("E_") and ok for k,ok in a["complete_by_arm"].items()),1)
        self.assertTrue(ten_verify.validate_audit(f,s,a))
        missing = next(k for k,ok in a["complete_by_arm"].items() if k.startswith("E_") and not ok)
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(f,s.drop(columns=[missing]),a)
        a["folds"][0]["shuffles"][missing]["verified"] = True
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(f,s,a)

    def test_no_filtered_training_and_insufficient_optionals_are_real_diagnostics(self):
        f = sample().assign(formula=-1.)
        s,a = run(f)
        self.assertFalse(a["complete"])
        self.assertTrue(ten_verify.validate_audit(f,s,a))
        a["complete"] = True
        with self.assertRaises(ValueError):
            ten_verify.validate_audit(f,s,a)
        f = sample(120,20).drop(columns="f_13f_activity")
        f["formula"] = np.where(f.symbol.isin(["S0","S1","S2"]),1.,-1.)
        with patch.object(ml,"MAX_SAMPLES",125):
            s,a = run(f)
            self.assertTrue(a["complete"])
            self.assertEqual(set(a["optional_failures"]),{"market","F"})
            self.assertTrue(ten_verify.validate_audit(f,s,a))
