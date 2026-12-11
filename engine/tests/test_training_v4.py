"""Frozen scoring and selectable baseline contract for the new research round."""
import json
from pathlib import Path
import unittest
import pandas as pd
from early_winter.training import build_folds
from early_winter.training_v4 import candidates_v4, RouterV4
from early_winter.runner import sha256
from early_winter.scoring_v3 import DEFAULT_SCORING_PROTOCOL


class V4ProtocolTests(unittest.TestCase):
    def test_actual_prior_scoring_file_and_settings_are_unchanged(self):
        root = Path(__file__).resolve().parents[1]
        prior = json.loads((root/"runs/stage3-user-score-20261025/protocol.json").read_text(encoding="utf-8"))
        self.assertEqual(DEFAULT_SCORING_PROTOCOL, prior["scoring"])
        self.assertEqual(sha256(root/"src/early_winter/scoring_v3.py"), prior["code_sha256"]["src/early_winter/scoring_v3.py"])

    def test_pool_contains_fixed_half_and_router_can_select_it(self):
        candidates = candidates_v4()
        self.assertEqual(len(candidates),50)
        self.assertEqual(len({r["candidate_id"] for r in candidates}),50)
        half = next(c for c in candidates if c["candidate_id"] == "f050")
        self.assertEqual(half["parameters"], {"multiplier":.5})
        dates = pd.bdate_range("2024-01-01",periods=527)
        folds=build_folds(dates)
        choices=[{**f,**half} for f in folds]
        router=RouterV4(pd.DataFrame(index=dates),folds,choices,candidates)
        half["parameters"]["multiplier"]=1.
        self.assertEqual(router({"date":dates[251]})["multiplier"],1.)
        self.assertEqual(router({"date":dates[252]})["multiplier"],.5)
        self.assertEqual(router({"date":dates[-1]})["multiplier"],.5)
        provenance=router.provenance(dates)
        validation=provenance.loc[provenance.phase=="validation"]
        self.assertTrue((pd.to_datetime(validation.training_cutoff)<validation.date).all())


if __name__ == "__main__": unittest.main()
