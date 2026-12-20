"""Hand-calculated fixtures for the cash-settled historical contract simulator."""
from copy import deepcopy
import json
import unittest

from winter_agents import lab_derivatives as lab

HEADER = b"date,symbol,contract,expiry,multiplier,bid,ask,right,strike,spot,iv\n"
CALL = b"2025-01-14,SYNOPT,C100,2025-01-17,100,1.0,1.2,call,100,100,0.30\n"
CALL_END = b"2025-01-17,SYNOPT,C100,2025-01-17,100,2.9,3.1,call,100,103,\n"
PUT = b"2025-01-14,SYNOPT,P100,2025-01-17,100,1.0,1.2,put,100,100,0.30\n"
PUT_END = b"2025-01-17,SYNOPT,P100,2025-01-17,100,0.0,0.1,put,100,103,\n"
FUTURES = b"""date,symbol,contract,expiry,multiplier,bid,ask,settle
2025-02-06,SYNFUT,FEB,2025-02-14,10,99.9,100.1,100
2025-02-06,SYNFUT,MAR,2025-03-14,10,104.9,105.1,105
2025-02-07,SYNFUT,FEB,2025-02-14,10,100.9,101.1,101
2025-02-07,SYNFUT,MAR,2025-03-14,10,105.9,106.1,106
2025-02-10,SYNFUT,FEB,2025-02-14,10,101.9,102.1,102
2025-02-10,SYNFUT,MAR,2025-03-14,10,106.9,107.1,107
2025-02-14,SYNFUT,FEB,2025-02-14,10,96.9,97.1,97
2025-02-14,SYNFUT,MAR,2025-03-14,10,101.9,102.1,102
"""


def options(**extra):
    return dict(dict(symbols=["SYNOPT"],kind="options",right="call"),**extra)


def futures(**extra):
    return dict(dict(symbols=["SYNFUT"],kind="futures"),**extra)


class ChainStudies(unittest.TestCase):
    def setUp(self):
        self.opt = lab.read_csv(HEADER+CALL+CALL_END+PUT+PUT_END)
        self.fut = lab.read_csv(FUTURES)

    def test_options_contract_cash_expiry_and_costs(self):
        s = lab.parse("回測 期權 SYNOPT 買入 CALL 1 張，每張佣金 2")
        snapshot = deepcopy((s,self.opt))
        r = lab.run(s,self.opt)
        self.assertEqual(snapshot,(s,self.opt))
        self.assertEqual(r["fills"][0]["price_field"],"ask")
        self.assertEqual(r["fills"][1]["reason"],"exercise")
        self.assertEqual(r["positions"],{})
        self.assertAlmostEqual(r["metrics"]["ending_nav"],100178)
        self.assertAlmostEqual(r["metrics"]["spread_cost"],10)
        self.assertGreater(r["nav"][0]["greeks"]["delta"],50)
        self.assertGreater(r["nav"][0]["greeks"]["gamma"],0)
        self.assertLess(r["nav"][0]["greeks"]["theta_per_day"],0)
        self.assertFalse(r["execution_authorized"])
        self.assertEqual(r,lab.run(s,self.opt))
        json.dumps(r,allow_nan=False)

    def test_put_expires_and_short_call_assigned(self):
        opt = lab.run(options(right="put"),self.opt)
        self.assertEqual(opt["fills"][-1]["reason"],"expired_otm")
        self.assertEqual(opt["metrics"]["ending_nav"],99880)
        short = lab.run(options(side="short",settlement_fee=2),self.opt)
        self.assertEqual(short["fills"][-1]["reason"],"assignment")
        self.assertEqual(short["metrics"]["ending_nav"],99798)
        self.assertEqual(short["nav"][0]["initial_required"],10000)

    def test_multileg_long_straddle(self):
        spec = dict(symbols=["SYNOPT"],kind="options",legs=[{"right":"call"},{"right":"put"}])
        r = lab.run(spec,self.opt)
        self.assertEqual(r["metrics"]["ending_nav"],100060)
        self.assertEqual(r["metrics"]["trade_count"],4)
        self.assertLess(abs(r["nav"][0]["greeks"]["delta"]),5)
        with self.assertRaises(ValueError):
            lab.run(dict(spec,legs=[{"right":"put"}]*2),self.opt)

    def test_iv_inference_diagnostic_only(self):
        self.opt["SYNOPT"][0].pop("iv")
        r = lab.run(options(),self.opt)
        g = r["greeks"][0]["unit"]
        self.assertEqual(g["iv_source"],"implied_mid")
        self.assertTrue(.29<g["iv"]<.32)
        self.assertEqual(r["metrics"]["ending_nav"],100180)
        self.opt["SYNOPT"][0].update(bid=100,ask=101)
        r = lab.run(options(),self.opt)
        self.assertIsNone(r["nav"][0]["greeks"])
        self.assertIn("IV",r["warnings"][-1])

    def test_bid_ask_exit_and_fees(self):
        s = options(end_date="2025-01-14",liquidate_at_end=True,slippage_bps=100,fee_per_contract=1)
        r = lab.run(s,self.opt)
        self.assertEqual(r["fills"][-1]["reason"],"final_exit")
        self.assertAlmostEqual(r["metrics"]["ending_nav"],100000-(1.212-.99)*100-2)
        self.assertAlmostEqual(r["metrics"]["slippage_cost"],2.2)

    def test_futures_roll_without_false_jump(self):
        s = lab.parse("回測 期貨 SYNFUT 做多 1 張，提前 5 天轉倉")
        r = lab.run(s,self.fut)
        self.assertEqual(r["metrics"]["roll_count"],1)
        self.assertEqual([x["reason"] for x in r["fills"]],["open","roll_exit","roll_entry"])
        self.assertEqual(r["positions"],{"MAR":1})
        # FEB 101.9 - 100.1, MAR 102 - 107.1, each times 10.
        self.assertAlmostEqual(r["metrics"]["variation_margin"],-33)
        self.assertAlmostEqual(r["metrics"]["ending_nav"],99967)
        self.assertAlmostEqual(r["nav"][0]["cash"],99999)
        self.assertAlmostEqual(r["nav"][1]["cash"],100009)

    def test_futures_short_expiry_cash_settlement(self):
        r = lab.run(futures(side="short",roll_days=None,fee_per_contract=2,settlement_fee=1),self.fut)
        self.assertEqual(r["positions"],{})
        self.assertAlmostEqual(r["metrics"]["variation_margin"],29)
        self.assertEqual(r["metrics"]["commission"],3)
        self.assertAlmostEqual(r["metrics"]["ending_nav"],100026)
        self.assertEqual(r["fills"][-1]["reason"],"settlement")

    def test_maintenance_and_initial_margin(self):
        with self.assertRaises(ValueError):
            lab.run(futures(initial_cash=50),self.fut)
        self.fut["SYNFUT"][2].update(bid=89.9,ask=90.1,settle=90)
        r = lab.run(futures(initial_cash=150,initial_margin=100,maintenance_margin=80),self.fut)
        self.assertEqual(r["metrics"]["halt_reason"],"margin_call")
        self.assertAlmostEqual(r["metrics"]["ending_nav"],48)
        self.assertEqual(r["positions"],{})
        self.assertEqual(r["metrics"]["roll_count"],0)

    def test_quotes_must_be_consistent_and_complete(self):
        for data in (b"", b"\xff", HEADER+CALL+CALL, HEADER+CALL.replace(b"1.0,1.2",b"2.0,1.2"),
                     HEADER+CALL.replace(b"1.2",b"nan"),HEADER+CALL.replace(b"100,1.0",b"0,1.0"),
                     HEADER+CALL.replace(b"call",b"straddle"),HEADER+CALL.replace(b"2025-01-14",b"2025-01-19"),
                     HEADER+CALL.replace(b"C100",b"=FORMULA()"),HEADER.replace(b"spot",b"ask")+CALL):
            with self.subTest(data=data[:90]),self.assertRaises(ValueError):
                lab.read_csv(data)
        for data in (HEADER+CALL+PUT_END,HEADER+CALL+CALL_END.replace(b"100,2.9",b"50,2.9"),
                     HEADER+CALL+PUT.replace(b"100,0.30",b"101,0.30")):
            with self.subTest(data=data),self.assertRaises(ValueError):
                lab.run(options(),lab.read_csv(data))

    def test_unsupported_settings_or_missing_roll(self):
        for spec in (options(regularization=True),options(strike=110),options(roll_days=10),
                     options(quantity=1.1),options(side="unknown"),options(interval="5m"),options(right="straddle")):
            with self.subTest(spec=spec),self.assertRaises(ValueError):
                lab.run(spec,self.opt)
        self.fut["SYNFUT"] = [r for r in self.fut["SYNFUT"] if r["contract"]=="FEB"]
        with self.assertRaises(ValueError):
            lab.run(futures(),self.fut)
        with self.assertRaises(ValueError):
            lab.parse("回測 美式期權 SYNOPT 買入 CALL 1 張")
        self.assertIsNone(lab.parse("回測 動能 AAPL MSFT"))

    def test_english_and_chinese(self):
        s = lab.parse("backtest options SYNOPT long put 1 contract strike 100")
        self.assertEqual(s["strike"],100)
        self.assertEqual(s["right"],"put")
        f = lab.parse("回測 期貨 SYNFUT 做空 2 張，不轉倉")
        self.assertEqual(f["side"],"short")
        self.assertIsNone(f["roll_days"])
