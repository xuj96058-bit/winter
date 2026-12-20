"""All tests are offline, including the actual Streamlit editor and local archive."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd
from streamlit.testing.v1 import AppTest

from winter_agents import intraday_program as prog, intraday_replay as sim, intraday_store as store
from tests.test_chan_structure import _index,_bars


def _sample():
    days = pd.bdate_range("2025-03-03",periods=30).strftime("%Y-%m-%d")
    index = _index(days[0]).append([_index(d) for d in days[1:]])
    bars=_bars(100+2*np.sin(np.arange(len(index))*.22),index)
    bars.attrs.update(source="synthetic",symbol="TEST",warnings=[])
    return bars


def _spec(**settings):
    return dict(entry="minute == 575",exit="minute == 585",params={**prog.DEFAULTS,**settings},
                structural_stop=False,tuning={})


class RuleTests(TestCase):
    def test_grammar(self):
        rules=prog.compile_rules("日線向上且(二買或三買) 且5分鐘底背馳","收盤價下穿20均線 或 RSI(14)高於70")
        self.assertEqual(rules["entry"],"daily_up and (buy2 or buy3) and bull5")
        self.assertEqual(rules["exit"],"cross_below(close, sma(close, 20)) or rsi(close, 14) > 70")
        for text in ["__import__('os')","lag(close,-1) > 0","close.shift(1) > 3","close[0]","close and 1","rsi(1000)>0",
                     "均線向上再依消息決定","high>0; close>0","1>0","buy3 > 0","close**5 > 1"]:
            with self.subTest(text):
                with self.assertRaises(ValueError):
                    prog.compile_rules(text,"exit")

    def test_no_silent_ignored_qualifier(self):
        for text in ["ENTRY: close>0; AND RSI(14)<30\nEXIT: close<99",
                     "ENTRY: close>0\nENTRY: high>0\nEXIT: close<0","進場：高於 30"]:
            with self.assertRaises(ValueError):
                prog.proposal({"markdown":text})
        self.assertEqual(prog.proposal({"formula_proposal":"ENTRY: volume > 100\nEXIT: close < 5"})[0]["exit"],"close < 5")

    def test_latest_reader_text_supersedes_model_lines(self):
        rules,_=prog.proposal(dict(reader_text="進場：日線向上且三買；出場：收盤價下穿20均線",
                                   formula_proposal="ENTRY: buy1\nEXIT: exit"))
        self.assertEqual(rules,dict(entry="daily_up and buy3",exit="cross_below(close, sma(close, 20))"))

    def test_replay_driver_contains_only_checked_configuration(self):
        from winter_agents.intraday_cli import generate
        code=generate(_spec(),"TEST").decode()
        compile(code,"Winter-A3.py","exec")
        self.assertIn("default_symbol='TEST'",code)
        with self.assertRaises(ValueError):
            generate(_spec(),"BAD\\n")
        with self.assertRaises(ValueError):
            generate(dict(_spec(),entry="import os"),"TEST")

    def test_draft(self):
        draft=dict(preferences=dict(market="US",signal="二"),markdown="30 分鐘中樞 5分鐘背馳 二買不破一買低點")
        rules,_=prog.proposal(draft)
        self.assertNotIn("buy1",rules["entry"])
        self.assertIn("buy2",rules["entry"])
        draft["preferences"]["direction"]="short"
        with self.assertRaises(ValueError):
            prog.proposal(draft)

    def test_numeric_and_three_valued_logic(self):
        frame=_bars([1,2,3,2,3,4,5,6])
        self.assertEqual(prog.evaluate("not (lag(close,2) > close)",frame).tolist()[:3],[False,False,True])
        self.assertEqual(prog.evaluate("cross_below(close, sma(close,2))",frame).sum(),1)
        self.assertFalse(prog.evaluate("recent(close>1,3)",frame).iat[1])
        self.assertTrue(prog.evaluate("RSI(2)>50 and ema(close,2)>2",frame).iat[-1])
        self.assertTrue(prog.evaluate("all_true(close > 1, 3)",frame).iat[-1])

    def test_settings(self):
        for settings in [dict(risk_pct=100),dict(initial_cash=0),dict(allocation_pct=110),
                         dict(max_hold=-5),dict(confirm_bars=0),dict(fee_bps=float("nan"))]:
            with self.assertRaises(ValueError):
                prog.validate(_spec(**settings))
        with self.assertRaises(ValueError):
            prog.validate(dict(_spec(),structural_stop=True))

    def test_timing_gaps_and_costs(self):
        frame=sim.prepare(_bars([100,110,111,112,108]))
        doc=sim.simulate(frame,_spec(fee_bps=0.,slip_bps=0.))
        trade=doc["trades"][0]
        self.assertEqual((trade["entry_bar"],trade["entry"],trade["exit_bar"],trade["exit"]),(1,110,3,112))
        self.assertAlmostEqual(trade["pnl"],2*181)
        self.assertGreater(sim.simulate(frame,_spec())["metrics"]["cost_pct"],0)
        gap=sim.prepare(_bars([100,110,99,98]))
        self.assertEqual(sim.simulate(gap,_spec())["trades"][0]["reason"],"gap_stop")

    def test_stop_first_and_no_future(self):
        bars=_bars([100.]*10)
        bars.iloc[1,1:3]=[115,95]
        result=sim.simulate(sim.prepare(bars),_spec(profit_pct=1.))
        self.assertEqual(result["trades"][0]["reason"],"stop")
        spec=dict(_spec(),entry="minute == 620")
        self.assertFalse(sim.simulate(sim.prepare(bars),spec)["trades"])

    def test_replay_prefix(self):
        bars=_sample()
        short=sim.prepare(bars.iloc[:874])
        long=sim.prepare(bars)
        pd.testing.assert_frame_equal(short,long.iloc[:874])
        spec=dict(_spec(trend_mode=1,retest_mode=1),entry="daily_up and close>prev_day_close")
        self.assertTrue(np.array_equal(sim.decisions(short,spec)[0],sim.decisions(long,spec)[0][:874]))

    def test_store_and_overlap(self):
        path=Path(self.enterContext(TemporaryDirectory()))/"runs.db"
        self.enterContext(patch.object(store,"_location",return_value=path))
        one=store.save(sim.run(_sample(),_spec(),"TEST",draft_id="A"))
        self.assertFalse(one["execution_authorized"])
        same=store.save(one)
        self.assertEqual(one["id"],same["id"])
        other=store.save(sim.run(_sample(),_spec(max_hold=3),"TEST",draft_id="B"))
        self.assertTrue(other["previously_seen"])
        self.assertEqual(len(store.history("A")),1)
        self.assertEqual(len(store.history()),2)
        self.assertEqual(store.read(one["id"]),one)
        json.dumps(one,allow_nan=False)

    def test_streamlit(self):
        path=Path(self.enterContext(TemporaryDirectory()))/"runs.db"
        self.enterContext(patch.object(store,"_location",return_value=path))
        self.enterContext(patch("winter_agents.chan_data.catalog",return_value={"TEST":"30 days"}))
        self.enterContext(patch("winter_agents.chan_data.load",return_value=_sample()))
        app=AppTest.from_string("from winter_agents.intraday_ui import show\n"
                                "show(dict(draft_job_id='A',markdown='ENTRY: minute == 575\\nEXIT: minute == 585',"
                                "preferences={'universe':'TEST'}))",default_timeout=30).run()
        self.assertFalse(app.exception)
        app.button(key="a3-intraday-run").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(store.history("A")),1)
        self.assertTrue(len(app.dataframe)>=2)
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(len(store.history()),1)
