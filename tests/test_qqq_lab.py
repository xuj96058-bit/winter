import copy
from datetime import date, timedelta
import math
import unittest

from winter_agents import qqq_lab as lab
from winter_agents import vibe_bridge


def rows(start, n):
    days = []
    d = date.fromisoformat(start)
    while len(days) < n+1:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    data = []
    for i, (a,b) in enumerate(zip(days,days[1:])):
        s = [0.7,0.81,0.86,0.92][i%4]
        r = -0.02 if i%4 < 2 else 0.012
        data.append(dict(date=b, signal_date=a, symbols=["A","B","C"], scores=[s]*3,
                         base=r,double=r-0.002,zero=r+0.002))
    return data


class TestQqqLab(unittest.TestCase):
    def test_checked(self):
        for mutate in [lambda x:x.update(symbols=["A","A","C"]),
                       lambda x:x.update(scores=[0.7,0.8,0.9]),
                       lambda x:x.update(scores=[math.nan]*3),
                       lambda x:x.update(signal_date=x["date"]),
                       lambda x:x.update(double=x["base"] + 0.1),
                       lambda x:x.pop("zero")]:
            sample = rows("2025-01-02",5)
            mutate(sample[3])
            with self.assertRaises(ValueError):
                lab._checked(sample)

    def test_comparison_and_costs(self):
        r = rows("2025-01-02",4)
        result = lab._compare(lab._decisions(r, .85))
        self.assertEqual(result["filtered"]["traded"],2)
        self.assertAlmostEqual(result["filtered"]["base"]["return_pct"],100*(1.012**2-1))
        self.assertEqual(result["cash"]["base"]["ending_nav"],100000)
        self.assertEqual(result["always"]["base"]["return_pct"],
                         lab._summary(lab._decisions(r,0))["base"]["return_pct"])
        neg = [dict(x,base=-0.01,double=-0.012) for x in r]
        self.assertAlmostEqual(lab._compare(lab._decisions(neg,0))["filtered"]["base"]["eod_max_drawdown_pct"],
                               100*(1-.99**4))
        # Ties use predeclared order, including when every candidate is identical.
        self.assertEqual(lab._train([dict(x,scores=[.95]*3) for x in r])["threshold"],0.)

    def test_bounds(self):
        with self.assertRaises(ValueError):
            lab.run(rows("2026-01-05",50), "test")
        with self.assertRaises(ValueError):
            lab.run_earlier(rows("2026-10-02",50), "test")

    def test_seal_disjoint_and_symmetry(self):
        base = lab._seal(dict(start="2026-03-01",end="2026-03-31",draft_id="x",final_lock={"threshold":.85}))
        old = lab.validate_segment(base,rows("2026-01-02",8))
        new = lab.validate_segment(base,rows("2026-04-02",8))
        self.assertEqual(old["direction"], "retrospective")
        self.assertEqual(new["direction"], "later")
        self.assertEqual(old["comparison"],new["comparison"])
        self.assertFalse(new["independent_oos"])
        with self.assertRaises(ValueError):
            lab.validate_segment(base,rows("2026-03-02",8))
        base["final_lock"]["threshold"]=.9
        with self.assertRaises(ValueError):
            lab.validate_segment(base,rows("2026-04-02",8))

    @unittest.skipUnless(vibe_bridge.PY.is_file(),"Native Vibe environment required")
    def test_native_single_split_outcomes_cannot_change_selection(self):
        data = rows("2026-02-02",62)
        first = lab.run_earlier(data, "QQQ-fixture")
        changed = copy.deepcopy(data)
        for x in changed[42:]:
            x.update(base=-.03,double=-.031,zero=-.029)
        second = lab.run_earlier(changed,"QQQ-fixture")
        self.assertEqual(first["final_lock"], second["final_lock"])
        self.assertEqual(first["final_lock"]["threshold"],.85)
        self.assertEqual(first["final_lock"]["train_end"], data[41]["date"])
        self.assertNotEqual(first["comparison"]["filtered"]["base"]["ending_nav"],
                            second["comparison"]["filtered"]["base"]["ending_nav"])
        self.assertEqual(first["folds"][0]["test_start"], data[42]["date"])
        self.assertEqual(first["native"]["version"], "0.1.20")
        self.assertEqual(first["comparison"]["filtered"]["sessions"],20)
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertIn("adapter",first["native"])
        self.assertTrue(first["research_only"])
        self.assertFalse(first["independent_oos"])


if __name__ == "__main__":
    unittest.main()
