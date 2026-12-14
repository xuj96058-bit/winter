import unittest
from early_winter.analyst_sector import MODELS
from early_winter.analyst_sector_projection import METHODS,project,sensitivity

class Grid(unittest.TestCase):
    def test_eight_sectors_present_value(self):
        self.assertEqual(set(MODELS),set(METHODS))
        for sector,(_,_,drivers) in MODELS.items():
            with self.subTest(sector=sector):
                _,_,expense,multiple=METHODS[sector]
                policy=dict(years=3,exit_multiple=multiple,cost_of_equity=.10)
                if sector!="bank":policy.update(tax=.21,payout=.25,expense_rate=expense)
                x=project(sector,100,10,drivers,"2024-02-29",policy)
                grid=sensitivity(x)
                self.assertEqual(len(grid),9)
                central,=[p for p in grid if p["central"]]
                b=x["cases"]["base"]
                self.assertEqual(b["years"][-1]["period"],"2027-02-28")
                self.assertEqual(central["per_share"],b["per_share"])
                if central["per_share"] is not None:
                    self.assertLessEqual(grid[6]["per_share"],central["per_share"])
                    self.assertGreaterEqual(grid[2]["per_share"],central["per_share"])

    def test_no_recovery_of_invalid_terminal(self):
        q=project("semis",100,10,MODELS["semis"][2],"2025-11-30",
                  dict(years=2,exit_multiple=200,cost_of_equity=.001,tax=.20,payout=.2,expense_rate=1.))
        s=sensitivity(q)
        self.assertEqual(len(s),4)
        self.assertTrue(all(x["per_share"] is None and x["terminal_share"] is None for x in s))
