"""Deterministic accounting checks on small, synthetic sequences only."""
import json
import unittest
from copy import deepcopy

from winter_agents import lab_portfolio as lab


def series(*prices):
    return [dict(date=f"2026-01-{i:02d}",open=v,high=v,low=v,close=v,volume=100) for i,v in enumerate(prices,1)]


def settings(kind="fixed",**other):
    s = dict(kind=kind,symbols=["A","B"],initial_cash=1000,commission_bps=0,slippage_bps=0,
             funding_bps=0,borrow_bps=0)
    return dict(s,**other)


class PortfolioTests(unittest.TestCase):
    def test_languages_and_neutral(self):
        a = lab.parse("回測 多空動能 AAPL MSFT NVDA TSLA，20 日動能，做多 1 隻，做空 1 隻，每週，總曝險 100%，初始資金 100000 美元，佣金 5 bps，滑價 2 bps")
        self.assertEqual(a["short_k"],1)
        self.assertEqual(a["initial_cash"],100000)
        self.assertEqual(a["commission_bps"],5)
        self.assertEqual(a["frequency"],"weekly")
        self.assertEqual(a["lookback"],20)
        self.assertEqual(a["symbols"],["AAPL","MSFT","NVDA","TSLA"])
        self.assertEqual(lab.parse("回測 配對交易 AAPL MSFT")["kind"],"pairs")
        b = lab.parse("backtest pairs trading AAPL MSFT, from 2024-01-01 to 2025-01-01, entry z 1.5, exit z 0.2")
        self.assertEqual(b["entry_z"],1.5)
        self.assertEqual(b["end_date"],"2025-01-01")
        c = lab.parse("回測 做多 AAPL 70%，做空 MSFT 30%")
        self.assertEqual(c["weights"],{"AAPL":70,"MSFT":-30})
        self.assertEqual(lab.parse("backtest long AAPL 70%, short MSFT 30%")["weights"],c["weights"])
        self.assertIsNone(lab.parse("一般問題"))
        for text in ("回測 固定權重 A 50% A 50%","回測 配對交易 A B C","固定權重 A 80% B 30%",
                     "回測 做多 A 30% 止損5%","回測 多空動能 A","配對 A B 每週 每月","回測 做多 A 100% 市場中性"):
            with self.subTest(text=text),self.assertRaises(ValueError):
                lab.parse(text)

    def test_target_latency_open_execution_and_no_mutation(self):
        bars = dict(A=series(10,20,40,80,100),B=series(10,10,10,10,10))
        bars["A"][1]["close"] = 30
        spec = settings("targets",targets={"2026-01-01":{"A":100},"2026-01-03":{},"2026-01-05":{"B":100}})
        before = deepcopy((bars,spec))
        r = lab.run(spec,bars)
        self.assertEqual((bars,spec),before)
        self.assertEqual(r["metrics"]["ending_nav"],4000)
        self.assertEqual([f["price"] for f in r["fills"]],[20,80])
        self.assertEqual([f["date"] for f in r["fills"]],["2026-01-02","2026-01-04"])
        self.assertEqual([f["signal_date"] for f in r["fills"]],["2026-01-01","2026-01-03"])
        self.assertEqual(r["positions"],{"A":0,"B":0})
        self.assertFalse(r["execution_authorized"])
        self.assertNotIn("targets",r["spec"])
        self.assertEqual(r,lab.run(spec,bars))
        json.dumps(r,allow_nan=False)

    def test_warmup_momentum_neutral(self):
        bars = dict(A=series(10,11,12,14,16),B=series(10,10,10,10,10))
        for rows in bars.values():
            for r in rows[:3]:
                r["warmup"] = True
        result = lab.run(settings("momentum",market_neutral=True,lookback=2,max_position_pct=30),bars)
        self.assertEqual(result["fills"][0]["price"],14)
        self.assertEqual(result["fills"][0]["signal_date"],"2026-01-03")
        self.assertAlmostEqual(result["nav"][0]["net_pct"],0)
        self.assertAlmostEqual(result["nav"][0]["gross_pct"],60)
        self.assertEqual(len(result["nav"]),2)

    def test_no_future_dependency(self):
        bars = dict(A=series(10,11,12,14,16),B=series(10,10,10,10,10))
        s = settings("momentum",short_k=1,lookback=1)
        r = lab.run(s,bars)
        bars["A"][-1]["close"] = 3
        r2 = lab.run(s,bars)
        self.assertEqual(r2["nav"][:-1],r["nav"][:-1])
        self.assertEqual(r2["fills"],r["fills"])

    def test_pair_entry_prior_close(self):
        bars = dict(A=series(10,10,15,10,10),B=series(10,10,10,10,10))
        r = lab.run(settings("pairs",lookback=3,entry_z=1.2),bars)
        self.assertEqual(r["fills"][0]["date"],"2026-01-04")
        self.assertEqual(r["fills"][0]["side"],"sell")
        self.assertEqual(r["fills"][1]["side"],"buy")
        self.assertEqual(r["positions"],dict(A=0,B=0))

    def test_split_short_dividend_calendar_borrow_cost(self):
        bars = dict(A=series(10,5),B=series(20,20))
        for rows in bars.values():
            rows[1]["date"] = "2026-01-05"
        bars["A"][1].update(split=2,dividend=0.5)
        bars["B"][1].update(dividend=0.5)
        bars["B"][0]["borrow_bps"] = 365
        r = lab.run(settings(weights=dict(A=50,B=-50)),bars)
        self.assertEqual(r["positions"],{"A":100,"B":-25})
        self.assertAlmostEqual(r["metrics"]["dividend_cash"],37.5)
        self.assertAlmostEqual(r["metrics"]["borrow_cost"],.2)
        self.assertAlmostEqual(r["metrics"]["ending_nav"],1037.3)

    def test_recall_neutral_unwind_and_removal(self):
        bars = dict(A=series(10,10,10),B=series(20,20,20))
        bars["B"][1]["borrowable"] = False
        r = lab.run(settings(weights=dict(A=50,B=-50),market_neutral=True),bars)
        self.assertEqual(r["positions"],dict(A=0,B=0))
        self.assertEqual(r["fills"][-1]["reason"],"neutral_unwind")
        bars["A"][1]["eligible"] = False
        r = lab.run(settings(weights=dict(A=100)),bars)
        self.assertEqual(r["positions"],dict(A=0,B=0))

    def test_margin_gap_drawdown_and_permanent_halt(self):
        bars = dict(A=series(10,6,9),B=series(20,20,20))
        r = lab.run(settings(weights=dict(A=200),gross_pct=200,frequency="daily"),bars)
        self.assertEqual(r["metrics"]["halt_reason"],"margin_call")
        self.assertEqual(r["metrics"]["ending_nav"],200)
        self.assertEqual(r["fills"][-1]["price"],6)
        bars["A"][0]["close"] = 9
        r = lab.run(settings(weights=dict(A=100),max_drawdown_pct=10,frequency="daily"),bars)
        self.assertEqual(r["events"][0]["observed_at"],"close")
        self.assertEqual(r["metrics"]["ending_nav"],600)
        self.assertEqual(r["metrics"]["halt_reason"],"drawdown")

    def test_adverse_fees_collateral_and_financing(self):
        bars = dict(A=series(10,10),B=series(20,20))
        r = lab.run(settings(weights=dict(A=150,B=-50),gross_pct=200,funding_bps=365),bars)
        self.assertAlmostEqual(r["metrics"]["funding_cost"],.05)
        r = lab.run(settings(weights=dict(A=100),commission_bps=50,slippage_bps=20),bars)
        self.assertAlmostEqual(r["nav"][0]["gross_pct"],100,places=5)
        self.assertAlmostEqual(r["metrics"]["ending_nav"],1000-r["metrics"]["commission"]-r["metrics"]["slippage_cost"])
        self.assertGreater(r["fills"][0]["price"],10)

    def test_intraday_and_late_release(self):
        rows = [dict(date=f"2026-01-02T09:{m}:00-05:00",open=v,close=v,
                     available_at=f"2026-01-02T09:{m+5}:00-05:00") for m,v in ((30,10),(35,20))]
        s = settings("targets",symbols=["A"],targets={rows[0]["date"]:{"A":100}})
        r = lab.run(s,{"A":rows})
        self.assertEqual(r["fills"][0]["price"],20)
        rows[0]["available_at"]="2026-01-02T09:36:00-05:00"
        with self.assertRaises(ValueError):
            lab.run(s,{"A":rows})

    def test_no_turnover_from_numerical_residue(self):
        s = settings(weights=dict(A=100),initial_cash=100000,frequency="daily",commission_bps=5,slippage_bps=5)
        bars = dict(A=series(100,102,99,100,101),B=series(20,20,20,20,20))
        r = lab.run(s,bars)
        self.assertEqual(r["metrics"]["trade_count"],1)
        self.assertAlmostEqual(r["nav"][0]["cash"],0,places=7)

    def test_bad_dates_unsupported_and_invalid_numbers(self):
        bars = dict(A=series(10),B=series(10))
        for change in (dict(commission_bps=float("nan")),dict(max_position_pct=30),
                       dict(market_neutral=True),dict(borrow_bps=-1),dict(not_a_rule=1),dict(gross_pct=300),
                       dict(weights=dict(A=101)),dict(weights=dict(A=True)),dict(weights=dict(C=5))):
            with self.subTest(change=change),self.assertRaises(ValueError):
                lab.run(dict(settings(weights=dict(A=100)),**change),bars)
        bars["A"].append(bars["A"][0])
        with self.assertRaises(ValueError):
            lab.run(settings(weights=dict(A=100)),bars)
