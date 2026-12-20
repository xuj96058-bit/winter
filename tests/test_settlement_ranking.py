"""Synthetic signed-payload structure, including the original A/C/D draw logic."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock

import numpy as np
import pandas as pd

from winter_agents.alpha_lab.phase10 import contrasts, ten_attr_signal
from winter_agents.settlement_review.ranking import summary


def fixture(*, blank=False, missing_fold=False, edges=False, no_slots=False):
    cfg = dict(top_k=3, horizon=10, cost_bps=20, folds=2)
    dates = pd.bdate_range("2010-02-11", periods=47)
    days = dates.strftime("%Y-%m-%d").tolist()
    d = np.repeat(np.arange(47), 7)
    j = np.tile(np.arange(7), 47)
    formula = 1.+j
    formula[(d == 2) & (j >= 2)] = 0.
    if edges:
        formula[(d == 3) & (j >= 3)] = 0.
        formula[d == 10] = 0.
    net = (.01*j)*np.where(d%2,-1.,1.)
    net[d == 4] = 0.
    net[((d == 1) & (j == 3)) | ((d == 5) & (j == 0)) | (d >= 36)] = np.nan
    if blank:
        net[:] = np.nan
    f = pd.DataFrame(dict(day=dates[d], symbol=[f"S{x}" for x in j], clock=d*100+80,
                          formula=formula, eligible=True, target=net,
                          label_end=pd.Series(dates[d]).shift(-11*7)))
    # D is always negative. Both ranking diagnostics must still keep it.
    s = pd.DataFrame(dict(fold=1+(d>=22).astype(int), A=formula, C=j+.1, D=-j-.2))
    for i,seed in enumerate(contrasts.SEEDS):
        s[f"E_{i}"] = s.D if edges else np.random.default_rng(seed).normal(size=len(f))
    if missing_fold:
        s.loc[s.fold == 2,"E_1"] = np.nan
    slots = {}
    for day, count in ((0,1),(1,2),(3,3),(5,2),(7,2),(11,1)):
        # The missing observation on day one is outside the common pool.
        slots[day*100+80] = dict(cash=1., free=count, available=[day*7+i for i in (0,1,2,6)])
    books = {key:dict(slots={} if no_slots else slots) for key in ("A","C","D")}
    draws = contrasts.matched_draws(f,s,books)
    rank = contrasts.rank_placebo(f,s,())
    signals = {a:dict(daily=[]) for a in books}
    check = Mock()
    none = np.array([], dtype=int)
    for i,day in enumerate(days[:-11]):
        pool = np.flatnonzero((d == i) & (formula > 0))
        for a in books:
            # The separate four-arm common group is deliberately empty.
            row = ten_attr_signal.observe(a,day,pool,s[a].to_numpy(),j,net,net,3,
                                          pool,none,0,none,none,None,check)
            row.update(entry_day=days[i+1], scheduled_exit_day=days[i+11])
            signals[a]["daily"].append(row)
    scope = dict(**cfg, dates=len(days), signal_days=len(days)-11, witness_included=False)
    models = dict(model="xgboost", seeds=list(contrasts.SEEDS),
                  complete_by_arm={k:True for k in s if k!="fold"})
    if missing_fold:
        models["complete_by_arm"]["E_1"] = False
    payload = dict(models=models, draws=draws, rank=rank, signal=dict(signals=signals,scope=scope))
    return json.loads(json.dumps(payload,allow_nan=False)), cfg, days


class SignedRanking(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload,cls.cfg,cls.days = fixture()
        cls.report = summary(cls.payload,cls.cfg,cls.days,cls.days[7])

    def test_daily_matched_full_and_changed_slots_are_separate_estimands(self):
        r = self.report
        self.assertEqual((r["calendar_days"],r["signal_days"]), (47,36))
        self.assertEqual(r["full_pool"]["days"],33)
        # Although the missing name is absent from both top threes, it must
        # spoil the whole pool, even when the smaller A/C/D pool is intact.
        self.assertIsNone(r["daily"][1]["full"])
        self.assertIsNotNone(r["daily"][1]["common"])
        self.assertEqual(r["daily"][2]["exclusion"],"below_k")
        self.assertIsNone(r["daily"][5]["common"])
        paired = [self.days[i] for i in (0,3,7,11)]
        self.assertEqual(r["matched_full"]["dates"],paired)
        self.assertEqual(r["matched_slots"]["dates"],paired)
        self.assertEqual(r["matched_full"]["slots"],12)
        self.assertEqual(r["matched_slots"]["slots"],7)
        self.assertEqual(r["all_usable_slots"]["slots"],9)
        self.assertAlmostEqual(r["matched_full"]["day_weighted"]["D_C"],.02)
        self.assertAlmostEqual(r["matched_slots"]["day_weighted"]["D_C"],(-.06+.02+.035+.06)/4)
        self.assertAlmostEqual(r["matched_slots"]["slot_weighted"]["D_C"],(-.06+.02*3+.035*2+.06)/7)
        self.assertAlmostEqual(r["matched_slots"]["day_weighted"]["C_A"],0.)
        self.assertEqual(r["matched_slots"]["wins"],3)
        self.assertEqual(r["matched_slots"]["losses"],1)
        self.assertFalse(r["promotion_allowed"] or r["execution_authorized"])
        self.assertTrue(r["post_hoc"])
        json.dumps(r,allow_nan=False)

    def test_failure_split_counts_raw_and_usable_slots_and_exits_on_exact_dates(self):
        c = self.report["coverage"]
        self.assertEqual((c["days"],c["slots"],c["usable_days"],c["usable_slots"]),(6,11,5,9))
        self.assertEqual(c["before_failure"]["slots"],8)
        self.assertEqual(c["before_failure"]["usable_slots"],6)
        self.assertEqual(c["before_failure"]["matched_slots"],4)
        self.assertEqual(c["on_or_after_failure"]["slots"],3)
        self.assertEqual(c["exit_before_failure"]["slots"],0)
        c = summary(self.payload,self.cfg,self.days,self.days[12])["coverage"]
        self.assertEqual(c["exit_before_failure"]["dates"],[self.days[0]])
        self.assertIsNone(summary(self.payload,self.cfg,self.days)["coverage"]["before_failure"])

    def test_offsets_do_not_renumber_missing_observations_or_rebuild_seeds(self):
        groups = self.report["offsets"]
        self.assertEqual(len(groups),11)
        self.assertEqual(sum(r["scheduled"] for r in groups),36)
        self.assertEqual(sum(r["days"] for r in groups),33)
        self.assertEqual(groups[1]["start"],self.days[1])
        self.assertEqual(groups[1]["dates"],[self.days[i] for i in (12,23,34)])
        self.assertEqual(groups[2]["dates"],[self.days[i] for i in (13,24,35)])
        self.assertEqual(groups[5]["dates"],[self.days[i] for i in (16,27)])
        self.assertEqual(sum(g["rank_ic"]["days"] for g in groups),32)
        signed = self.payload["rank"]["daily"]
        for i,group in enumerate(groups):
            ic = group["rank_ic"]
            dates = self.days[i::11]
            rows = [row for row in signed if row["day"] in dates]
            values = [row["D"] - row["placebo_mean"] for row in rows]
            self.assertEqual(ic["dates"],[r["day"] for r in rows])
            self.assertAlmostEqual(ic["D_E"],sum(values)/len(values))
            self.assertEqual(ic["wins"],sum(v>1e-12 for v in values))
            self.assertEqual(ic["losses"],sum(v< -1e-12 for v in values))
            self.assertNotIn("right_tail",ic)
            self.assertNotIn("E",ic)

    def test_original_full_period_rank_comparison_and_64_way_tie_rule(self):
        a = self.report["rank_ic"]
        origin = self.payload["rank"]["distribution"]
        self.assertEqual(a["E"],origin["values"])
        self.assertEqual(len(a["E"]),64)
        self.assertEqual(a["days"],32)
        self.assertAlmostEqual(a["D"],origin["observed"])
        self.assertAlmostEqual(a["D_E"],origin["observed"]-origin["mean"])
        self.assertEqual(a["not_lower"],sum(v>=origin["observed"] for v in a["E"]))
        self.assertEqual(a["right_tail"],origin["right_tail"])
        self.assertEqual(a["wins"]+a["losses"]+a["ties"],32)

    def test_all_seeds_exactly_tied_k_exactly_met_and_one_empty_date(self):
        payload,cfg,days = fixture(edges=True)
        r = summary(payload,cfg,days)
        self.assertEqual(r["rank_ic"]["not_lower"],64)
        self.assertEqual(r["rank_ic"]["right_tail"],1.)
        self.assertEqual(r["rank_ic"]["ties"],r["rank_ic"]["days"])
        self.assertIsNone(r["daily"][10]["full"])
        self.assertEqual(r["daily"][10]["candidates"],0)
        for basket in ("full","common"):
            day = r["daily"][3][basket]
            for a in ("A","C","D"):
                self.assertAlmostEqual(day[a],-.01)
        payload["signal"]["signals"]["D"]["daily"][3]["top_net"] = .5
        with self.assertRaises(ValueError):
            summary(payload,cfg,days)

    def test_no_common_slots_does_not_hide_original_pool(self):
        r = summary(*fixture(no_slots=True))
        self.assertEqual(r["full_pool"],self.report["full_pool"])
        self.assertEqual(r["rank_ic"],self.report["rank_ic"])
        self.assertEqual(r["coverage"]["slots"],0)
        for name in ("matched_slots","matched_full","all_usable_slots"):
            self.assertEqual(r[name]["dates"],[])
            self.assertIsNone(r[name]["day_weighted"]["C_A"])
            self.assertIsNone(r[name]["slot_weighted"]["D_C"])

    def test_synthetic_phase10_account_and_attribution_round_trip(self):
        from tests import test_alpha_ten_attr as synthetic
        from winter_agents.alpha_lab import protocol

        base = None
        for case in ({},{"missing":(34,3)},{"history":(20,6)},{"abstain":True},{"witness_shock":True}):
            with self.subTest(case=case):
                inputs = synthetic.fixture(**case)
                # This helper disables the external Qlib worker.
                signal = synthetic.measure(inputs)
                frame,panel,pred,witness,cfg,_,books = inputs
                for i,seed in enumerate(contrasts.SEEDS):
                    pred[f"E_{i}"] = np.random.default_rng(seed).normal(size=len(frame))
                days = panel.day.drop_duplicates().dt.strftime("%Y-%m-%d").tolist()[cfg["train_days"]:]
                models = dict(model="lightgbm", seeds=list(contrasts.SEEDS),
                              complete_by_arm={k:True for k in pred})
                draws = contrasts.matched_draws(frame,pred,books)
                rank = contrasts.rank_placebo(frame,pred,witness)
                raw = dict(signal=signal,rank=rank,draws=draws,models=models)
                result = summary(json.loads(protocol.encode(raw)),cfg,days,days[8])
                self.assertEqual(result["signal_days"],18)
                self.assertEqual(sum(x["scheduled"] for x in result["offsets"]),18)
                self.assertEqual(result["full_pool"]["days"],16 if "missing" in case else 18)
                self.assertEqual(result["rank_ic"]["right_tail"],rank["distribution"]["right_tail"])
                if not case:
                    base = result
                if "witness_shock" in case:
                    self.assertEqual(result,base)
                json.dumps(result,allow_nan=False)

    def test_missing_outcomes_or_fold_do_not_produce_a_tail_or_fake_zeroes(self):
        empty = summary(*fixture(blank=True))
        for name in ("full_pool","matched_full","matched_slots","all_usable_slots"):
            self.assertEqual(empty[name]["days"],0)
            self.assertIsNone(empty[name]["day_weighted"]["D_C"])
            self.assertIsNone(empty[name]["slot_weighted"]["D"])
        self.assertEqual(empty["coverage"]["slots"],11)
        self.assertEqual(empty["coverage"]["usable_slots"],0)
        self.assertIsNone(empty["rank_ic"]["right_tail"])
        self.assertTrue(all(row["rank_ic"]["D_E"] is None for row in empty["offsets"]))
        partial = summary(*fixture(missing_fold=True))
        self.assertGreater(partial["rank_ic"]["days"],0)
        self.assertFalse(partial["rank_ic"]["complete"])
        self.assertIsNone(partial["rank_ic"]["right_tail"])
        self.assertEqual(partial["rank_ic"]["missing_folds"],[2])

    def test_structural_contradictions_are_not_silently_intersected(self):
        for change in (
                lambda p:p["signal"]["signals"]["C"]["daily"].pop(),
                lambda p:p["signal"]["signals"]["D"]["daily"][0].update(candidates=4),
                lambda p:p["signal"]["signals"]["C"]["daily"][5].update(mean_net=0.),
                lambda p:p["signal"]["signals"]["C"]["daily"][0].update(scheduled_exit_day=self.days[12]),
                lambda p:p["signal"]["scope"].update(witness_included=True),
                lambda p:p["draws"]["daily"][0].update(slots=4),
                lambda p:p["draws"]["daily"][1].update(signal=self.days[0]),
                lambda p:p["draws"]["daily"][3].update(used=True),
                lambda p:p["draws"]["daily"][0].update(missing_labels=1,used=False),
                lambda p:p["rank"]["daily"][0].update(placebo_mean=.99999),
                lambda p:p["rank"]["distribution"]["values"].pop(),
                lambda p:p["rank"]["distribution"].update(right_tail=0.),
                lambda p:p["models"]["seeds"].reverse(),
                lambda p:p["models"]["seeds"].pop()):
            test = deepcopy(self.payload)
            change(test)
            with self.subTest(change=change), self.assertRaises(ValueError):
                summary(test,self.cfg,self.days)
        with self.assertRaises(ValueError):
            summary(self.payload,self.cfg,self.days[::-1])
        with self.assertRaises(ValueError):
            summary(self.payload,self.cfg,self.days,"2011-05-11")
