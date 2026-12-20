"""Paired diagnostics use synthetic, independently settled close histories."""
from copy import deepcopy
import json
import unittest

import numpy as np
import pandas as pd

from winter_agents.phase11 import clearing, portfolio_regimes as pr


def example():
    days = pd.bdate_range("2000-10-09",periods=181).strftime("%Y-%m-%d").tolist()
    states = {day:dict(day=day,regime=("up_calm" if i%2==0 else "down_stress"))
              for i,day in enumerate(days)}
    active,flat = clearing.Account(),clearing.Account()
    price = 100.
    for i,d in enumerate(days):
        step = .001 + .003*np.sin(.07*i)
        price *= 1.+(step if i%2 else -step)
        q = {"ONE":dict(open=price,close=price,history_day=days[i-1] if i else "2000-10-06",
                        dollar_adv=2e8,spread_bps=2.,sigma=.01)}
        active.advance(d,q)
        flat.advance(d,q)
        if i==0:
            active.submit(d,{"ONE":.15},"rebalance")
        if i==len(days)-2:
            active.submit(d,{},"mandatory_reduction")
    a,b = active.report(),flat.report()
    if not a["summary"]["matched"] or not b["summary"]["matched"]:
        raise AssertionError("fixture is not settled")
    accounts = {k:b for pair in pr.PAIRS for k in pair}
    accounts["X/risk"] = a
    return states,days,accounts


class PairedRegime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.states,cls.days,cls.accounts = example()
        cls.comparison = "X/risk-X/buffer"
        cls.report = pr.compare(cls.states,cls.days,cls.accounts)

    def test_all_pairs_preserve_prior_close_and_account_return_identity(self):
        output = self.report
        self.assertEqual(len(output["pairs"]),11)
        self.assertEqual(output["comparisons"],11)
        self.assertFalse(output["selection_allowed"] or output["execution_authorized"])
        self.assertEqual(output["lags"],20)
        row = output["pairs"][self.comparison]
        self.assertTrue(row["complete"])
        self.assertEqual(row["days"],180)
        self.assertEqual(row["overall"]["first"],self.days[1])
        self.assertEqual(row["by_regime"]["up_calm"]["first"],self.days[1])
        self.assertEqual(row["by_regime"]["down_stress"]["first"],self.days[2])
        self.assertEqual(sum(g["days"] for g in row["by_regime"].values()),180)
        self.assertEqual(sum(g["days"] for g in row["years"].values()),180)
        self.assertGreater(row["by_regime"]["up_calm"]["mean_net_diff"],0.)
        self.assertLess(row["by_regime"]["down_stress"]["mean_net_diff"],0.)
        self.assertIsNone(row["by_regime"]["unknown"]["mean_net_diff"])
        self.assertIsNone(row["by_regime"]["unknown"]["win_rate"])
        self.assertEqual(row["by_regime"]["up_calm"]["observed_years"],2)
        self.assertEqual(set(row["by_regime"]["up_calm"]["years"]),{"2000","2001"})
        overall = row["overall"]
        self.assertAlmostEqual(overall["mean_gross_diff"]-overall["mean_cost_diff"],overall["mean_net_diff"])
        self.assertAlmostEqual(overall["win_rate"],overall["wins"]/180.)
        self.assertEqual(overall["left_detail"]["forced_orders"],1)
        self.assertEqual(overall["right_detail"]["forced_orders"],0)
        self.assertEqual(row["by_regime"]["down_stress"]["left_detail"]["forced_days"],1)
        a = self.accounts["X/risk"]
        self.assertAlmostEqual(overall["mean_forced_cost_diff"],a["orders"][-1]["cost"]/a["daily"][-2]["nav"]/180)
        self.assertAlmostEqual(overall["mean_forced_turnover_diff"],a["orders"][-1]["notional"]/a["daily"][-2]["nav"]/180)
        json.dumps(output,allow_nan=False)

    def test_hac_matches_bartlett_matrix_on_uncompressed_calendar(self):
        out = self.report["pairs"][self.comparison]["by_regime"]["up_calm"]
        ids = np.arange(1,len(self.days),2)
        delta = np.array([self.accounts["X/risk"]["daily"][i]["net"] for i in ids])
        centered = delta-delta.mean()
        def estimate(clock):
            matrix = np.maximum(0.,1.-np.abs(clock[None,:]-clock[:,None])/21.)
            return np.sqrt(centered@matrix@centered)/len(clock)
        self.assertTrue(out["sufficient"])
        self.assertAlmostEqual(out["hac_se"],estimate(ids),places=14)
        self.assertGreater(abs(out["hac_se"]-estimate(np.arange(len(ids)))),1.e-8)
        tied = self.report["pairs"]["X/fixed-D/fixed"]["overall"]
        self.assertEqual(tied["ties"],180)
        self.assertFalse(tied["sufficient"])
        self.assertIsNone(tied["hac_se"])

    def test_a_gap_or_unreconciled_order_truncates_at_first_failure(self):
        mutations = [
            (lambda a:a["daily"][15].update(valid=False),15),
            (lambda a:a["daily"][23].update(net=9.),23),
            (lambda a:a["daily"].pop(40),40),
            (lambda a:a["summary"].update(first_gap=self.days[17]),17),
            (lambda a:a["orders"][-1].update(cost=100.),180),
            (lambda a:a["orders"][0].update(signal_day=self.days[1]),1),
            (lambda a:a["daily"][48].update(audit_error=1.),48)]
        for change,ix in mutations:
            with self.subTest(index=ix):
                a = deepcopy(self.accounts["X/risk"])
                change(a)
                entries = {**self.accounts,"X/risk":a}
                out = pr.compare(self.states,self.days,entries)["pairs"][self.comparison]
                self.assertEqual(out["first_gap"],self.days[ix])
                self.assertEqual(out["days"],ix-1)
                self.assertFalse(out["complete"])
                self.assertEqual(out["overall"]["last"],self.days[ix-1] if ix>1 else None)
                if ix<60:
                    self.assertFalse(out["overall"]["sufficient"])
                    self.assertIsNone(out["overall"]["hac_se"])

    def test_unsettled_end_does_not_imply_verified_performance(self):
        a = deepcopy(self.accounts["X/risk"])
        a["summary"].update(matched=False,net=None,unresolved=1)
        out = pr.compare(self.states,self.days,{"X/risk":a,"X/buffer":self.accounts["X/buffer"]})
        observed = out["pairs"][self.comparison]
        self.assertEqual(observed["left_issue"],"unsettled_end")
        self.assertFalse(observed["complete"])
        self.assertEqual(observed["days"],180)
        self.assertEqual(out["pairs"]["D/fixed-C/fixed"]["days"],0)
        self.assertIsNone(out["pairs"]["D/fixed-C/fixed"]["overall"]["mean_net_diff"])

    def test_duplicate_missing_calendar_or_future_state_labels_fail(self):
        for days in (self.days[::-1],self.days[:10]+self.days[11:],self.days+[self.days[-1]]):
            with self.assertRaises(ValueError):
                pr.compare(self.states,days,self.accounts)
        states = deepcopy(self.states)
        states[self.days[8]]["day"] = self.days[9]
        with self.assertRaises(ValueError):
            pr.compare(states,self.days,self.accounts)
        entries = deepcopy(self.accounts)
        entries["X/risk"]["daily"].reverse()
        with self.assertRaises(ValueError):
            pr.compare(self.states,self.days,entries)
