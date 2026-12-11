import math
from datetime import date,timedelta
from unittest import TestCase
from winter_agents import vibe_finance as f


class FinanceCases(TestCase):
    def test_bond_price_yield_duration(self):
        r=f.calculate("bond",f.DEFAULT_BOND)
        self.assertAlmostEqual(r["price"],sum(2.5/1.02**i for i in range(1,11))+100/1.02**10)
        self.assertAlmostEqual(r["implied_ytm"],.05)
        self.assertAlmostEqual(r["dv01"],r["price"]*r["modified_years"]*.0001)
        self.assertAlmostEqual(r["cashflows"][-1]["amount"],102.5)

    def test_spread_break_even_and_unbounded(self):
        r=f.calculate("options",f.DEFAULT_OPTIONS)
        a,b=[v["summary"] for v in r["strategies"]]
        self.assertTrue(a["profit_unbounded"])
        self.assertEqual([b["max_loss"],b["max_profit"],b["breakevens"]],[-300,700,[103]])
        self.assertTrue(all(0<c["delta"]<1 for c in r["per_leg_marks"]))

    def test_cashflow_manual_and_unmarked(self):
        r=f.calculate("performance",f.DEFAULT_PERFORMANCE)
        self.assertAlmostEqual(r["summary"]["time_weighted_return"],.21)
        self.assertTrue(r["exact_flow_marks"])
        request={**f.DEFAULT_PERFORMANCE,"flows":[dict(date="2024-06-21",kind="contribution",amount=-50)]}
        self.assertEqual(f.calculate("performance",request)["unmarked_flow_dates"],["2024-06-21"])
        with self.assertRaisesRegex(ValueError,"contributions"):
            f.calculate("performance",{**request,"flows":[dict(date="2024-02-01",kind="contribution",amount=50)]})

    def test_risk_tail_known_returns(self):
        rows=[{"date":(date(2025,1,1)+timedelta(days=i)).isoformat(),"A":100*(.99**i)}
              for i in range(61)]
        r=f.calculate("risk",dict(weights={"A":1},closes=rows))
        self.assertAlmostEqual(r["tail_risk"]["var_95"],.01)
        self.assertAlmostEqual(r["tail_risk"]["expected_shortfall_99"],.01)
        with self.assertRaisesRegex(ValueError,"weights"):
            f.calculate("risk",dict(weights={"A":.8},closes=rows))

    def test_chain_archive_errors(self):
        h="symbol,expiry,side,strike,bid,ask,quote_time\n"
        text="AAPL,2027-01-15,call,350,5,6,"
        r=f.manual_chain(h+text,"AAPL","example")
        self.assertEqual(r["quotes"][0]["mid_price"],5.5)
        self.assertIsNone(r["quotes"][0]["quote_time"])
        for body in (text+"\n"+text,text+"2026-10-11",text.replace(",5,6,",",7,6,")):
            with self.assertRaises(ValueError):f.manual_chain(h+body,"AAPL","example")
        with self.assertRaises(ValueError):f.archive_risk({},30)
