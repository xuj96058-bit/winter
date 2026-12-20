"""Synthetic checks for a high-timeframe cloud study. Production keys and data are never used."""
from datetime import date
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from tests.test_strategy_rsi_core import bars, py
from tests import test_strategy_rsi_workflow as wf, test_strategy_rsi_ui as studio
from winter_agents.strategy_rsi import (author, cloud, higher, journal, machine, mandate,
                                         portfolio, research, signals, sources)


class HigherBarTests(unittest.TestCase):
    def test_non_overlapping_regular_clock_and_daily_close(self):
        f=bars(3)
        z=higher.features(f)
        self.assertEqual(set(z),machine.HIGH_FLAGS|machine.HIGH_NUMBERS)
        self.assertEqual(np.flatnonzero(z.h4_ready).tolist(),[47,95,143,191])
        self.assertEqual(np.flatnonzero(z.d1_ready).tolist(),[77,155,233])
        self.assertTrue(z.h4_close[:47].isna().all())
        self.assertTrue(z.d1_close[:77].isna().all())
        self.assertEqual(z.h4_open.iloc[95],f.open.iloc[48])
        self.assertEqual(z.h4_high.iloc[95],f.high.iloc[48:96].max())
        self.assertEqual(z.h4_low.iloc[95],f.low.iloc[48:96].min())
        self.assertEqual(z.h4_prev_close.iloc[95],f.close.iloc[47])
        self.assertEqual(z.h4_volume.iloc[95],f.volume.iloc[48:96].sum())
        self.assertEqual(z.h4_close.iloc[94],f.close.iloc[47])
        self.assertEqual(z.d1_close.iloc[96],f.close.iloc[77])

    def test_half_day_not_counted_as_a_whole_four_hours_or_ordinary_length_day(self):
        f=bars(238)
        f=f[f.index.date>=date(2022,11,25)]
        z=higher.features(f)
        self.assertEqual(f.index[41].strftime("%Y-%m-%d %H:%M"),"2022-11-25 12:55")
        self.assertTrue(z.d1_ready.iloc[41])
        self.assertFalse(z.h4_ready.iloc[:42].any())
        self.assertEqual(z.h4_ready.idxmax().strftime("%Y-%m-%d %H:%M"),"2022-11-28 09:55")
        self.assertEqual(z.h4_volume.iloc[47],f.volume.iloc[:48].sum())

    def test_gaps_never_synthesize_prices_or_trigger_early_and_reset_independently(self):
        f=bars(5)
        g=f.drop(f.index[[10,49,53,155]])
        z=signals.prepare(g,{"higher":True})
        self.assertTrue(z.reset_state.loc[f.index[11]])
        self.assertAlmostEqual(z.h4_coverage.loc[f.index[47]],47/48)
        self.assertEqual(z.h4_volume.loc[f.index[47]],f.volume.iloc[:48].sum()-f.volume.iloc[10])
        self.assertFalse(z.d1_ready.loc[f.index[77]])
        self.assertFalse(z.h4_ready.loc[f.index[95]])
        self.assertEqual(z.h4_close.loc[f.index[94]],f.close.iloc[47])
        self.assertTrue(np.isnan(z.h4_close.loc[f.index[95]]))
        self.assertTrue(z.h4_ready.loc[f.index[143]])
        self.assertTrue(np.isnan(z.h4_prev_close.loc[f.index[143]]))
        self.assertTrue(np.isnan(z.d1_prev_close.loc[f.index[233]]))
        self.assertFalse(z.d1_ready.iloc[:200].any())

    def test_future_prices_and_missing_windows_cannot_rewrite_a_confirmation(self):
        f=bars(300)
        f=f.drop(f.index[[1,95,150,151,310,321,322,467,*range(78*180,78*181)]])
        z=higher.features(f)
        self.assertTrue(z.h4_top.any() and z.d1_bottom.any())
        self.assertTrue(z.h4_center_high.notna().any() and z.d1_center_low.notna().any())
        for i in (1,37,47,95,107,319,455,1921,6900,14000,len(f)-3):
            pd.testing.assert_frame_equal(higher.features(f.iloc[:i]),z.iloc[:i])
        for level in ("h4","d1"):
            mask=~z[level+"_ready"]
            for event in ("stroke","top","bottom","buy1","buy2","buy3","exit","div"):
                self.assertFalse(z[level+"_"+event].loc[mask].any())

    def test_closed_program_receives_latest_close_only_and_next_open_fills(self):
        p=mandate.create(mode="A",basis="python",symbols=["AMD"],code=py("bar.h4_ready and bar.required"))
        self.assertEqual(mandate.create(**p),p)
        self.assertTrue(p["higher"])
        f=signals.prepare(bars(4),p)
        frames={"AMD":f}
        out=signals.execute(p["code"],frames)
        self.assertEqual(np.flatnonzero(out["AMD"][:,0])[0],47)
        tr=portfolio.run(frames,out,p)["trades"][0]
        self.assertEqual(tr["entry_time"],f.index[48].isoformat())
        self.assertEqual(tr["signal"],f.index[48].isoformat())

    def test_no_silent_plan_upgrade(self):
        p=mandate.create(mode="C",symbols=["AMD"])
        self.assertNotIn("higher",p)
        self.assertEqual(mandate.create(**p),p)
        self.assertNotIn("h4_ready",cloud.packet(p,[],{},{},[])["input_fields"]["boolean"])
        with self.assertRaises(ValueError):
            mandate.create(mode="C",higher="yes")


class HigherStudyTests(wf.Case):
    def test_high_chan_first_program_is_model_written_and_depth_feedback_is_concrete(self):
        rid=self.task(mode="C",basis="chan",cloud=True,model=wf.MODEL,max_usd=2.,max_rounds=1,
                      goal="高週期纏論",higher=True)
        p=journal.load(rid)["plan"]
        self.assertIsNone(author.baseline(p))
        self.assertIsNotNone(author.baseline({**p,"mode":"B"}))
        self.assertIsNotNone(author.baseline({**p,"cloud":False}))
        self.assertIsNotNone(author.baseline({**p,"higher":False}))
        deep=("def strategy(bar, memory):\n    t = False\n    if bar.d1_ready:\n        t = True\n"
              +"    elif bar.h4_ready:\n        t = False\n"*6+"    return t, False, 0, 1\n")
        with self.assertRaisesRegex(ValueError,r"第 15 行.*6 層.*elif"):
            machine.validate(deep)
        self.send.side_effect=[wf.response(deep),wf.response(py("bar.h4_bottom and bar.required"))]
        result=research.run(rid,key=wf.KEY,consent=True)
        self.assertEqual(result["state"],"completed")
        self.assertEqual(self.send.call_count,2)
        payload=self.send.call_args_list[-1].args[1]
        self.assertIn("6 levels",payload["instructions"])
        self.assertIn("6 層",json.loads(payload["input"])["repair"]["error"])
        self.assertEqual(result["attempts"][0]["origin"],"openai")
        self.assertIn("train",result["attempts"][0])

    def test_user_draft_and_development_feedback_only(self):
        rid=self.task(mode="C",basis="idea",cloud=True,model=wf.MODEL,max_usd=2.,max_rounds=2,
                      goal="美股纏論四小時以上",higher=True,draft_id="job-"+"a"*32,
                      draft_hash=mandate.fingerprint("原稿"),draft_text="原稿")
        self.send.side_effect=[wf.response(py("bar.h4_ready and bar.required")),
                               wf.response(py("bar.d1_bottom and bar.required"))]
        doc=research.run(rid,key=wf.KEY,consent=True)
        self.assertEqual(doc["state"],"completed",doc.get("decision"))
        self.assertEqual([a["origin"] for a in doc["attempts"]],["openai"]*2)
        self.assertEqual(len({a["shape"] for a in doc["attempts"]}),2)
        self.assertFalse(doc["execution_authorized"])
        self.assertEqual(self.send.call_count,2)
        for index,call in enumerate(self.send.call_args_list):
            packet=json.loads(call.args[1]["input"])
            self.assertEqual(packet["draft"],"原稿")
            self.assertTrue(packet["higher_timeframes"])
            self.assertIn("h4_buy3",packet["input_fields"]["boolean"])
            self.assertIn("d1_macd",packet["input_fields"]["numeric"])
            self.assertNotIn("final",packet)
            self.assertNotIn("validation",packet)
            self.assertNotIn("periods",packet)
            self.assertNotIn(wf.KEY,call.args[1]["input"])
            self.assertEqual(len(packet["history"]),index)
            if index:
                self.assertEqual(packet["last"]["source"],doc["attempts"][0]["source"])
                self.assertEqual(packet["last"]["diagnosis"],doc["attempts"][0]["diagnosis"])


class HigherFormTests(unittest.TestCase):
    def test_prefill_does_not_inherit_consent_or_launch_a_job(self):
        ui=studio.StudioTests()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        original=mandate.create(mode="A",basis="chan",symbols=["AMD"],draft_id="job-"+"4"*32,
                                draft_hash=mandate.fingerprint("原稿"),draft_text="原稿")
        rid=journal.create(original)
        doc=journal.load(rid)
        journal.save(doc,"完成",state="completed")
        app=ui.app(view="department-strategy",research="rsi")
        with patch("winter_agents.strategy_rsi.ui._session_connection",return_value=(wf.MODEL,wf.KEY)), \
             patch.object(research,"start") as start:
            app.button(key="sr-chan-higher").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(x.value=="C" for x in app.segmented_control))
            self.assertEqual(next(x for x in app.selectbox if x.label=="起始方法").value,"idea")
            self.assertTrue(next(x for x in app.checkbox if "四小時與日線" in x.label).value)
            self.assertFalse(next(x for x in app.checkbox if x.label.startswith("授權本題")).value)
            self.assertTrue(next(x for x in app.button if x.label=="開始研究").disabled)
            start.assert_not_called()
            self.assertEqual(len(journal.history()),1)
            self.assertEqual(app.session_state["sr_seed"]["initial"]["draft_text"],"原稿")
        ui.talk.assert_not_called()
