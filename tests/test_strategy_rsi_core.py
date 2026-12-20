"""Deterministic stock fixtures. This suite never opens a live ledger."""
from __future__ import annotations

from datetime import date
import hashlib
from io import BytesIO
import itertools
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.lab_data_sources import sessions, close_hour
from winter_agents.strategy_rsi import author, judge, machine, mandate, mine, portfolio, remedy, scout, signals, sources, synthesis


def bars(n=6,seed=2):
    days = itertools.islice(sessions("XNYS",date(2022,1,3),date(2025,12,31)),n)
    slots = [pd.date_range(str(d)+" 09:30",periods=(close_hour("XNYS",d)*60-570)//5,
                           freq="5min",tz=sources.NY) for d in days]
    ix = slots[0].append(slots[1:])
    rng = np.random.default_rng(seed)
    op = 100*np.exp(rng.normal(0,.002,len(ix)).cumsum())
    close = op*(1+rng.normal(0,.001,len(ix)))
    return pd.DataFrame(dict(open=op,high=np.maximum(op,close)+.1,low=np.minimum(op,close)-.12,
                             close=close,volume=rng.integers(1,1500,len(ix))),index=ix)


def flat(n=5):
    f = bars(1).iloc[:n].copy()
    f["open"] = f["close"] = 100.
    f["low"],f["high"] = 99.8,100.2
    f["volume"] = 100
    f["reset_state"] = np.arange(n)==0
    return f


def orders(n=5,when=0,rank=1,stop=0):
    x = np.zeros((n,6))
    x[when] = (1,0,stop,rank,0,0)
    return x


def py(expr):
    return "def strategy(bar, memory):\n    return "+expr+", False, 0, 1\n"


class SourceTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(sources,"root",return_value=Path(root)))

    def test_pinned_manifest_offline_and_untrusted_symbol(self):
        self.assertGreater(len(sources.catalog()["files"]),1200)
        with patch.object(sources,"_public_file") as get:
            for s in ("AAPL","../bad","a:bad","QQQ/../XX","",None):
                with self.subTest(s=s),self.assertRaises(ValueError):
                    sources.acquire(s)
            get.assert_not_called()

    def test_untrusted_redirect_is_never_followed(self):
        for url in ("http://huggingface.co","https://huggingface.co.invalid/file","https://127.0.0.1/foo",
                    "https://user@huggingface.co/x","https://x.hf.co:1234/x"):
            with self.subTest(url=url),self.assertRaises(ValueError):
                sources._public_file(url,20)

    def test_sha_failure_never_admitted(self):
        ref = {"revision":"synthetic","files":{"AAPL":[4,hashlib.sha256(b"good").hexdigest()]}}
        with patch.object(sources,"catalog",return_value=ref),patch.object(sources,"_public_file",return_value=b"evil"):
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                sources.acquire("AAPL",True)
            self.assertFalse(sources.cache_path("AAPL").exists())
            path = sources.cache_path("AAPL")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"evil")
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                sources.acquire("AAPL")

    def test_partial_minutes_and_early_close(self):
        dt = pd.to_datetime(["2025-07-03 "+x for x in ("09:31","09:32","09:35","09:45","12:59","13:00")])
        data = pd.DataFrame(dict(datetime=dt,Open=[100,104,103,101,100,100],High=105,Low=95,Close=101,
                                 Volume=7,source="iex"))
        df = sources._minute_bars(data.to_parquet(index=False),"AAPL")
        self.assertEqual(len(df),4)
        self.assertEqual(df.first_minute.tolist(),[1,0,0,4])
        self.assertEqual(int(df.volume.sum()),35)
        self.assertEqual(df.iloc[0].open,100)
        self.assertEqual(df.iloc[0].observed,2)
        self.assertFalse(any(df.index.minute==40))
        self.assertEqual(sources._quality(df,date(2025,7,3),date(2025,7,3))["missing"],38)
        data.loc[0,"source"]="other"
        with self.assertRaises(ValueError):
            sources._minute_bars(data.to_parquet(index=False),"AAPL")

    def test_search_by_intent_and_no_substitution(self):
        with patch.object(sources,"available",return_value=["AAPL","AMD","MSFT","NVDA"]):
            self.assertEqual(scout.find("只研究 AMD 和 MSFT")["symbols"],["AMD","MSFT"])
            self.assertEqual(scout.find("半導體")["symbols"],["NVDA","AMD"])
            with self.assertRaises(ValueError):
                scout.find("只要 JPM")
            self.assertEqual(scout.find("只要 JPM",network=True)["symbols"],["JPM"])
            p = mandate.create(mode="C",goal="科技股最大回撤不超過 8%，不隔夜")
            self.assertEqual(p["search"]["theme"],"科技")
            self.assertEqual(p,mandate.create(**p))
            self.assertEqual(scout.goal_hints(p["goal"])["max_dd"],8.)
            self.assertTrue(scout.goal_hints(p["goal"])["flat_daily"])
        self.assertIsNone(scout.intent("我想用來做美股市場"))
        self.assertEqual(scout.intent("C 模式自行研究美股策略"),"C")
        self.assertEqual(scout.intent("保留原稿，策略自我迭代"),"B")

    def test_mode_and_hints_do_not_steal_legacy_lab_research(self):
        for cmd in ("C模式","開始用 C 模式","模式 C","C mode","mode C","自主研究策略"):
            self.assertEqual(scout.intent(cmd),"C",cmd)
        for text in ("自主研究 SPY QQQ，因子公式=roc(close,5)，最多 2 輪","自主研究 AAPL MSFT NVDA，動能，每週，最多 3 輪",
                     "自主研究 AAPL MSFT NVDA，研究想法「20 日動能除以波動率」","先討論 C 模式怎麼做"):
            self.assertIsNone(scout.intent(text))
        self.assertEqual(scout.intent("B 模式只做三買"),"B")
        phrase="只做三買，初始資金 5 萬，同時最多兩隻，止損 4%，不隔夜，單股上限 18%，每筆風險 0.4%，每邊佣金 5 基點，滑點 3bps"
        self.assertEqual(scout.settings(phrase),dict(picks="3",initial_cash=50000.,max_slots=2,risk_pct=4.,
                         trade_risk_pct=.4,allocation_pct=18.,fee_bps=5.,slip_bps=3.))
        self.assertTrue(scout.goal_hints(phrase)["flat_daily"])
        self.assertEqual(scout.settings("保留一買、二買，不做一買，最多十一隻"),dict(picks="2",max_slots=11))
        self.assertEqual(scout.settings("2023 年到 2024 年"),dict(start="2023-01-01",end="2024-12-31"))
        self.assertFalse(scout.incompatible("研究NVDA股價，不沽空，不加槓桿，不做BTC"))
        self.assertTrue(scout.incompatible("改用BTC策略"))
        with patch.object(sources,"available",return_value=["AMD","MSFT"]):
            self.assertEqual(scout.find("只研究 amd、msft")["symbols"],["AMD","MSFT"])
            self.assertEqual(scout.find("只研究 AMD，基準 SPY")["symbols"],["AMD"])
            self.assertEqual(scout.find("科技股，排除 AMD")["symbols"],["MSFT"])
            for text in ("只研究 AMD、ZZZZZZ","只研究 $zzzzzz"):
                with self.assertRaisesRegex(ValueError,"ZZZZZZ"):
                    scout.find(text)

    def test_mandate_blocks_drift_and_secrets(self):
        for opt in (dict(mode="A",basis="discovery"),dict(mode="B",basis="python",code=py("True")),
                    dict(mode="A",basis="idea",goal="text",cloud=True,model="demo",max_usd=1),
                    dict(goal="api_key=private"),dict(books={}),dict(max_dd=float("inf")),dict(max_seconds=2),
                    dict(symbols=["AMD","AMD"]),dict(book={"max_slots":True}),dict(book={"risk_pct":0}),
                    dict(mode="C",source="winter",network=True),dict(mode="B",basis="idea",goal="help")):
            with self.subTest(opt=opt),self.assertRaises((ValueError,TypeError)):
                mandate.create(**opt)

    def test_visual_draft_selection(self):
        doc = dict(type="strategy_draft",draft_job_id="job-"+"b"*32,
                   preferences=dict(market="US",signal="三"),markdown="中樞背馳 30 分 5 分 一買 三買")
        p = mandate.create(**mandate.from_draft(doc))
        self.assertEqual(p["picks"],"3")
        self.assertNotIn("buy1",p["entry"])
        doc["preferences"].update(universe="AMD / MSFT",target_pct=12,initial_cash=60000,stop_loss_pct=3,take_profit_pct=6)
        p=mandate.create(**mandate.from_draft(doc))
        self.assertEqual(p["symbols"],["AMD","MSFT"])
        self.assertEqual([p["book"][s] for s in ("initial_cash","allocation_pct","risk_pct","profit_pct")],
                         [60000.,12.,3.,6.])
        self.assertEqual(p,mandate.create(**p))
        doc["preferences"]["market"]="BTC"
        with self.assertRaises(ValueError):
            mandate.from_draft(doc)


class FunctionTests(unittest.TestCase):
    def setUp(self):
        self.f = signals.prepare(bars(),mandate.create(mode="C",symbols=["AMD"]))

    def test_no_ambient_access(self):
        for snippet in ("__import__('os')","getattr(bar,'close')","bar.__class__","memory.__dict__",
                        "bar.close.real","open(1)","strategy(bar, memory)","bar['close']","1e999",
                        "bar.close**100","bar.close+sum([1])","[bar.close for x in ()]","(a:=bar.close)",
                        "lag(bar.close, -2)","lag(bar.close,0)","bar.next_close","lag(bar.close,505)",
                        "lambda: bar.open","f'{bar}'","memory.foo","sma(bar.close,bar.close)","max(*[1,2])"):
            with self.subTest(snippet=snippet), self.assertRaises(ValueError):
                machine.describe(py(snippet))
        for snippet in ("import os","if bar.close:\n        x = 1","bar.open = 1","while True:\n        x = 1",
                        "memory._key = True","def f():\n        pass","raise Exception()","x = bar"):
            with self.subTest(snippet=snippet),self.assertRaises(ValueError):
                machine.describe(py("x > bar.close").replace("return",snippet+"\n    return"))
        for bad in ("@memoize\n"+py("bar.exit"),py("bar.exit").replace("memory)","memory=1)"),
                    py("bar.exit").replace("bar,","bar: int,"),py("bar.exit")+"x = 1",py("bar.exit")*2):
            with self.assertRaises(ValueError):
                machine.describe(bad)

    def test_shape_ignores_numbers_and_names(self):
        x = machine.describe(py("bar.close > sma(bar.close, 12)"))
        y = machine.describe(py("bar.close > sma(bar.close, 22)"))
        z = machine.describe(py("bar.close < sma(bar.close, 12)"))
        self.assertEqual(x["shape"],y["shape"])
        self.assertNotEqual(x["shape"],z["shape"])
        self.assertNotEqual(x["sha256"],y["sha256"])
        self.assertEqual(x,machine.describe(x["source"]))

    def test_isolation_timeout_division_guard_and_invalid_stop(self):
        with self.assertRaisesRegex(ValueError,"除數"):
            signals.execute(py("bar.close/0 > 1"),{"X":self.f})
        with self.assertRaisesRegex(ValueError,"超時"):
            signals.execute(py("bar.exit"),{"X":self.f},timeout=.00001)
        with self.assertRaisesRegex(ValueError,"失效價"):
            signals.execute(py("bar.close>0").replace("0, 1","bar.close, 1"),{"X":self.f})
        with self.assertRaises(ValueError):
            signals.execute(py("bar.close"),{"X":self.f})

    def test_b_has_external_lock(self):
        self.f["required"]=False
        with self.assertRaisesRegex(ValueError,"鎖定"):
            signals.execute(py("bar.close > 0"),{"X":self.f})
        self.f["required"]=True
        self.f["locked_stop"]=70.
        arr = signals.execute(py("bar.close > 0"),{"X":self.f})["X"]
        self.assertTrue(np.all(arr[:,2]==70))

    def test_different_lengths_prefix_no_future_changes(self):
        p = mandate.create(mode="C",symbols=["AMD"])
        raw = bars(10).drop(bars(10).index[157])
        full = signals.prepare(raw,p)
        code = py("bar.close > sma(bar.close, 10) and bar.volume > lag(bar.volume, 2)")
        all_signals = signals.execute(code,{"X":full})["X"]
        self.assertTrue(full.iloc[157].reset_state)
        self.assertFalse(all_signals[157:166,0].any())
        for n in (76,157,236,491,704):
            prefix = signals.prepare(raw.iloc[:n],p)
            pd.testing.assert_frame_equal(full.iloc[:n],prefix,check_dtype=False)
            np.testing.assert_equal(all_signals[:n],signals.execute(code,{"X":prefix})["X"])

    def test_state_cannot_cross_symbol_or_hole(self):
        code = machine.SIGNATURE+"\n    memory.age = memory.age + 1\n    return memory.age==1 and bar.required, False, 0, memory.age"
        self.f.iloc[10,self.f.columns.get_loc("reset_state")]=True
        result = signals.execute(code,{"X":self.f,"Y":self.f})
        for x in result.values():
            self.assertEqual(np.flatnonzero(x[:,0]).tolist(),[0,10])

    def test_confirm_after_cancels_and_uses_frozen_edge(self):
        p = mandate.create(picks="3")
        code = author._chan(p,"confirm_after")["source"]
        f = self.f.iloc[:78].copy()
        f["daily_up"]=True
        f["buy3"]=f["bull5_event"]=False
        f["low"],f["close"],f["stop3"]=100.,101.,np.nan
        f.loc[f.index[[3,15,23,49]],"buy3"]=True
        f.loc[f.index[[3,15,23,49]],"stop3"]=99.
        f.loc[f.index[[3,6,8,18,43,50]],"bull5_event"]=True
        f.loc[f.index[17],"low"]=98.
        f["bull5"]=f.bull5_event
        f["required"],f["locked_stop"],_=signals._chan_lock(f,"3")
        x = signals.execute(code,{"X":f})["X"]
        self.assertEqual(np.flatnonzero(x[:,0]).tolist(),[6,50])
        self.assertEqual(x[6,2],99.)
        self.assertEqual(x[:,5].sum(),2.)

    def test_pullback_remembers_earlier_divergence(self):
        p = mandate.create(picks="3")
        f = self.f.iloc[:78].copy()
        for name in ("buy3","bull5","bull5_event","breakout30","top30"):
            f[name]=False
        f["daily_up"]=True
        f["center_high"]=f["stop3"]=95.
        f["low"],f["close"]=97.,100.
        for i,k in ((5,"breakout30"),(11,"top30"),(13,"bull5_event"),(29,"buy3")):
            f.loc[f.index[i],k]=True
        f["required"],f["locked_stop"],_=signals._chan_lock(f,"3")
        x = signals.execute(author._chan(p,"remember_pullback")["source"],{"X":f})["X"]
        self.assertEqual(np.flatnonzero(x[:,0]).tolist(),[29])

    def test_discovery_and_all_operations_compile(self):
        p = mandate.create(mode="C",symbols=["AMD"])
        terms,n = mine.discover({"X":self.f},p)
        self.assertGreater(n,500)
        self.assertTrue(terms)
        for op in author.METHODS:
            with self.subTest(op=op):
                if op in ("confirm_after","remember_pullback","dual_order"):
                    trial = author._chan(mandate.create(),op)
                else:
                    trial = author._synthesize(p,op,terms[0])
                signals.execute(trial["source"],{"X":self.f})


    def test_synthesized_branches_and_same_day_horizon(self):
        p=mandate.create(mode="C",symbols=["AMD"])
        f=signals.prepare(bars(65),p)
        trial=synthesis.generate({"AMD":f},p,12,1)
        self.assertGreater(trial["partitions"]["tested"],100)
        self.assertEqual(len(trial["partitions"]["entry"]),2)
        self.assertIn("memory.armed",trial["source"])
        self.assertNotIn("labels",trial["source"])
        signals.execute(trial["source"],{"AMD":f})
        # There is no 78-bar intraday label in a complete 78-bar session.
        self.assertIsNone(mine._extract({"AMD":f},78,{**p,"flat_daily":True}))


    def test_loss_evidence_drives_structural_change_on_the_parent_only(self):
        p=mandate.create(mode="C",symbols=["AMD"])
        f=signals.prepare(bars(6),p)
        f["roc3"]=np.arange(len(f))%5
        trades=[dict(symbol="AMD",shares=10,entry=100,signal=(t+pd.Timedelta(minutes=5)).isoformat(),
                     pnl=-10 if i%5<2 else 3) for i,t in enumerate(f.index)]
        evidence=remedy.pattern({"AMD":f},trades)
        self.assertEqual(evidence["condition"][0],"roc3")
        self.assertEqual(evidence["blocks"],3)
        self.assertLess(evidence["flagged_bps"],evidence["other_bps"])
        self.assertIsNone(remedy.pattern({"AMD":f},trades[:9]))
        self.assertIsNone(remedy.pattern({"AMD":f},[dict(t,pnl=4) for t in trades]))
        # Force repeated negatives in one time block only. There is no recurring adverse pattern.
        self.assertIsNone(remedy.pattern({"AMD":f},[dict(t,pnl=t["pnl"] if i<len(f)//3 else 4) for i,t in enumerate(trades)]))
        parent=dict(source=py("bar.minute == 575"),outcome="disproved",index=0,diagnosis=dict(adverse_pattern=evidence))
        rewritten=remedy.propose(parent)
        self.assertIn("memory.retry_high",rewritten["source"])
        self.assertNotEqual(machine.describe(rewritten["source"])["shape"],machine.describe(parent["source"])["shape"])
        self.assertNotIn("pnl",rewritten["source"])
        f.loc[f.index[:4],"roc3"]=0.
        f.loc[f.index[:4],"low"]=90.
        f.loc[f.index[:4],"high"]=105.
        f.loc[f.index[:4],"close"]=[99.,100.,106.,102.]
        flags=signals.execute(rewritten["source"],{"AMD":f})["AMD"]
        self.assertEqual(flags[:4,0].tolist(),[0.,0.,1.,0.])
        self.assertIsNone(remedy.propose(dict(parent,outcome="shortlist")))
        first=dict(return_pct=-3.,drawdown_pct=4.,cost_pct=1.,trades=100)
        self.assertFalse(remedy.compare(first,dict(first,return_pct=-2.,drawdown_pct=5.))["improved"])
        self.assertTrue(remedy.compare(first,dict(first,return_pct=-2.,drawdown_pct=3.))["improved"])


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.p = {"book":dict(initial_cash=1000.,max_slots=1,allocation_pct=100.,fee_bps=0.,slip_bps=0.,trade_risk_pct=5.)}

    def test_shared_rank_cash_and_tie(self):
        frames = {"Z":flat(),"A":flat()}
        for rank,expected in ((1,"A"),(2,"Z")):
            result = portfolio.run(frames,{"A":orders(),"Z":orders(rank=rank)},self.p)
            self.assertEqual(len(result["trades"]),1)
            tr = result["trades"][0]
            self.assertEqual(tr["symbol"],expected)
            self.assertEqual(tr["shares"],10)
            self.assertEqual(tr["entry_time"],frames["A"].index[1].isoformat())
            self.assertEqual(tr["entry_time"],tr["signal"])
            self.assertEqual(result["metrics"]["skipped"],{"slots":1})
            self.assertEqual(result["metrics"]["min_cash"],0.)

    def test_sell_proceeds_before_buys_no_intrabar_leakage(self):
        first=orders()
        first[1,1]=1
        a=flat()
        b=flat()
        result=portfolio.run({"A":a,"B":b},{"A":first,"B":orders(when=1)},self.p)
        self.assertEqual([t["symbol"] for t in result["trades"]],["A","B"])
        first[1,1]=0
        a.iloc[2,a.columns.get_loc("low")]=94.
        result=portfolio.run({"A":a,"B":b},{"A":first,"B":orders(when=1)},self.p)
        self.assertEqual(len(result["trades"]),1)
        self.assertEqual(result["trades"][0]["reason"],"stop")
        self.assertEqual(result["metrics"]["return_pct"],-2.)

    def test_zero_volume_gaps_and_late_prints(self):
        for col,value,reason in (("reset_state",True,"missing_next"),("first_minute",2,"absent_open"),
                                 ("volume",0,"invalid_open")):
            f=flat()
            if col not in f:
                f[col]=0
            f.loc[f.index[1],col]=value
            m = portfolio.run({"X":f},{"X":orders()},self.p)["metrics"]
            self.assertEqual(m["skipped"],{reason:1})
            self.assertEqual(m["trades"],0)

    def test_gap_stop_actual_open_and_unavailable_mark(self):
        f=flat()
        f.loc[f.index[2],["open","low","high","close"]]=94.
        d = portfolio.run({"X":f},{"X":orders()},self.p)
        self.assertEqual(d["trades"][0]["reason"],"gap_stop")
        self.assertEqual(d["trades"][0]["pnl"],-60.)
        f=flat()
        f.loc[f.index[-1],"volume"]=0
        self.assertEqual(portfolio.run({"X":f},{"X":orders()},self.p)["metrics"]["unresolved"],1)

    def test_profit_target_and_adverse_order_for_ambiguous_prints(self):
        p={"book":{**self.p["book"],"profit_pct":3.}}
        f=flat()
        f.loc[f.index[1],"high"]=105.
        trade=portfolio.run({"AMD":f},{"AMD":orders()},p)["trades"][0]
        self.assertEqual((trade["reason"],trade["exit"]),("target",103.))
        f.loc[f.index[1],"low"]=95.
        trade=portfolio.run({"AMD":f},{"AMD":orders()},p)["trades"][0]
        self.assertEqual((trade["reason"],trade["exit"]),("stop",98.))
        f=flat()
        f.loc[f.index[2],["high","open"]]=107.
        trade=portfolio.run({"AMD":f},{"AMD":orders()},p)["trades"][0]
        self.assertEqual((trade["reason"],trade["exit"]),("gap_target",107.))
        self.assertNotIn("profit_pct",portfolio.checked({"profit_pct":0.}))

    def test_flat_daily_missing_exit_print_prevents_approval(self):
        p=mandate.create(mode="A",symbols=["AMD"],flat_daily=True)
        f=bars(2)
        f["open"]=f["close"]=100.
        f["low"]=99.9
        f["high"]=100.1
        f["reset_state"]=False
        sig={"AMD":orders(len(f))}
        normal=portfolio.run({"AMD":f},sig,p)
        self.assertEqual(normal["trades"][0]["reason"],"session")
        self.assertEqual(normal["metrics"]["overnight_breaches"],0)
        f.loc[f.index[77:79],"volume"]=0
        breached=portfolio.run({"AMD":f},sig,p)
        self.assertEqual(breached["metrics"]["overnight_breaches"],1)
        self.assertEqual(breached["trades"][0]["exit_time"],f.index[79].isoformat())
        self.assertTrue(any("不隔夜" in r for r in judge.screen(breached["metrics"],p)))
        self.assertTrue(judge._stress_failed({**breached["metrics"],"return_pct":3.},p))

    def test_risk_budget_and_book_reconciliation(self):
        p = dict(book=dict(initial_cash=10000.,allocation_pct=100.,trade_risk_pct=.1,risk_pct=2.,
                           slip_bps=0.,fee_bps=0.))
        d = portfolio.run({"X":flat()},{"X":orders()},p)
        self.assertEqual(d["trades"][0]["shares"],5)
        p["book"]["fee_bps"]=5.
        d = portfolio.run({"X":flat()},{"X":orders()},p)
        self.assertEqual(d["trades"][0]["shares"],4)
        self.assertAlmostEqual(d["metrics"]["end_equity"],10000-d["metrics"]["costs"])
        self.assertLess(portfolio.run({"X":flat()},{"X":orders()},p,stress=2.)["metrics"]["return_pct"],
                        d["metrics"]["return_pct"])
