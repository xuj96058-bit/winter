"""The long factor archive is an all-or-nothing research study, with identical SC controls."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import unittest
import pandas as pd

from tests.test_strategy_comparison import fixture
from winter_agents import long_factor_research as m


def meta(fields=("close",),warmup=4):
    return dict(id="qlib158_std20",source_sha256="b"*64,min_warmup_bars=warmup,
                columns_required=list(fields),extras_required=[],requires_sector=False)


class LongFactorTests(TestCase):
    def test_missing_data_rejected_without_writing(self):
        with TemporaryDirectory() as t,patch.object(m.a1,"PRIVATE",Path(t)):
            for fields,extra in [(("book_value","close"),"book_value"),(("vwap",),"vwap")]:
                f=meta(fields)
                with patch.object(m.vibe_factors,"catalog",return_value=[f]),patch.object(m.archive,"load_verified") as read:
                    with self.assertRaisesRegex(ValueError,extra): m.run(f["id"])
                    read.assert_not_called()
            with self.assertRaises(ValueError): m.run("n/b","other")
            self.assertFalse(m.history());self.assertFalse(m._db().exists())

    def test_panels_keep_date_alignment_and_do_not_invent_first_return(self):
        ds,bars,_=fixture()
        for s in m.SYMBOLS:
            for i,d in enumerate(ds):
                bars[s][d].update(close=100+i,high=102+i,low=98+i)
        p=m._panel(bars,ds,{"returns","close","high","volume"})
        self.assertEqual(set(p),{"returns","close","high","volume"})
        self.assertTrue(all(df.index.equals(pd.to_datetime(ds[1:])) for df in p.values()))
        self.assertAlmostEqual(p["returns"].iloc[0,0],.01)
        self.assertEqual(p["high"].iloc[0,0],103)
        with patch.object(m.vibe_factors,"compute") as calc:
            with self.assertRaisesRegex(ValueError,"warm-up"):
                m._factor_ranks(meta(("returns",),warmup=6),"strongest",bars,ds,[ds[5]])
            calc.assert_not_called()

    def test_exact_direction_ties_flat_and_nonfinite_never_shorten_windows(self):
        ds,bars,_=fixture(); signals=ds[-2:]
        def frame(vals):
            return pd.DataFrame(vals,index=pd.to_datetime(signals),columns=m.SYMBOLS)
        vals=[1.,1.,4.,3.,2.,-1.,4.,4.,4.,0.,0.]
        with patch.object(m.vibe_factors,"compute",return_value=frame([vals,vals])) as calc:
            rank=m._factor_ranks(meta(),"strongest",bars,ds,signals)
            self.assertEqual([v["symbol"] for v in rank[signals[0]][:3]],[m.SYMBOLS[i] for i in (2,6,7)])
            rank=m._factor_ranks(meta(),"weakest",bars,ds,signals)
            self.assertEqual([v["symbol"] for v in rank[signals[0]][:3]],[m.SYMBOLS[i] for i in (5,9,10)])
            self.assertTrue(all(call.kwargs["signal_dates"]==signals for call in calc.call_args_list))
        for invalid,why in [([1.]*11,"identical"),([float('nan')]+vals[1:],"Missing scores")]:
            with patch.object(m.vibe_factors,"compute",return_value=frame([vals,invalid])):
                with self.assertRaisesRegex(ValueError,signals[-1]+".*"+why):
                    m._factor_ranks(meta(),"strongest",bars,ds,signals)

    def test_real_vibe_scores_stable_when_future_bars_change(self):
        if not m.vibe_factors.PYTHON.is_file(): self.skipTest("local Alpha Zoo missing")
        ds,bars,_=fixture()
        for i,s in enumerate(m.SYMBOLS):
            for j,d in enumerate(ds): bars[s][d]["close"]=100+(1+i/11)*j
        points=[ds[28],ds[52]]
        selections=[]
        for mutate in (False,True):
            if mutate:
                for i,s in enumerate(m.SYMBOLS):
                    for d in ds[53:]: bars[s][d]["close"]*=1+i/2
            selections.append(m._factor_ranks(meta(warmup=20),"weakest",bars,ds,points))
        self.assertEqual(selections[0],selections[1])

    def test_expensive_formula_timeout_retries_smaller_prefix_batches(self):
        ds,bars,_=fixture()
        dates=ds[-4:]
        pnl=m._panel(bars,ds,{"close"})
        def retry(fid,buf,signal_dates):
            # The first score in each retry still has full history. Input is
            # cut at the final date in the batch and never at the initial date.
            self.assertEqual(str(buf["close"].index[0].date()),ds[0])
            self.assertEqual(str(buf["close"].index[-1].date()),signal_dates[-1])
            if len(signal_dates)>1: raise RuntimeError("Factor calculation timed out.")
            return pd.DataFrame([[1.]*11],index=pd.to_datetime(signal_dates),columns=m.SYMBOLS)
        with patch.object(m.vibe_factors,"compute",side_effect=retry):
            self.assertEqual(list(m._evaluate("test",pnl,dates).index.strftime("%Y-%m-%d")),dates)
        with patch.object(m.vibe_factors,"compute",side_effect=RuntimeError("Factor calculation timed out.")):
            with self.assertRaisesRegex(ValueError,"No partial study"):
                m._evaluate("test",pnl,dates[:1])

    def test_atomic_cache_digest_and_unchanged_benchmarks(self):
        ds,bars,src=fixture(); f=meta()
        periods=[("2024-01-10","2024-01-21","A"),("2024-01-22","2024-01-31","B")]
        refs=[]
        vals=[float(i) for i in range(11)]
        def make_scores(fid,panel,signal_dates):
            return pd.DataFrame([vals]*len(signal_dates),index=pd.to_datetime(signal_dates),columns=m.SYMBOLS)
        for i,(a,b,label) in enumerate(periods):
            weeks,trades=m.baseline._window(ds,a,b)
            refs.append(dict(id="SC-"+str(i)*64,source=src, research_only=True,
                start=trades[0],end=trades[-1],label=label,requested_start=a,requested_end=b,sessions=len(trades),
                first_signal=weeks[0][1],protocol=dict(initial_cash=100000.,policy_version=m.baseline.VERSION,
                universe=list(m.SYMBOLS),top_k=3,rebalance="weekly",factor_ids={"momentum20":"qlib158_roc20"},
                directions={"momentum20":"weakest"},vibe_version=m.VIBE,factor_tree_sha256=m.SOURCE_TREE_SHA256,
                qlib_version="unit"),rankings=dict(momentum20=[dict(signal_date=s,trade_date=d) for _,s,d in weeks]),
                scenarios={c:dict(commission_bps=v,slippage_bps=v,books={s:{"tag":s+c+label} for s in m.CONTROL_KEYS})
                           for c,v in m.CASES.items()}))
        response=dict(qlib_version="unit",scenarios={c:dict(commission_bps=v,slippage_bps=v,books=dict(factor={"tag":"new"}))
                                                     for c,v in m.CASES.items()})
        with TemporaryDirectory() as t,patch.object(m.a1,"PRIVATE",Path(t)),patch.object(m.baseline,"PERIODS",periods), \
            patch.object(m.archive,"load_verified",return_value=(bars,src)),patch.object(m.vibe_factors,"catalog",return_value=[f]), \
            patch.object(m.baseline,"history",return_value=refs),patch.object(m.baseline,"load",side_effect=lambda k:next(x for x in refs if x["id"]==k)), \
            patch.object(m.vibe_factors,"compute",side_effect=make_scores) as calc:
            with patch.object(m,"run_worker",side_effect=[response,ValueError("interrupted")]):
                with self.assertRaisesRegex(ValueError,"interrupted"): m.run(f['id'],"weakest")
            self.assertFalse(m._db().exists())
            with patch.object(m,"run_worker",return_value=response) as worker:
                summ=m.run(f['id'],"weakest"); self.assertEqual(worker.call_count,2)
                self.assertEqual(m.run(f['id'],"weakest"),summ); self.assertEqual(worker.call_count,2)
                x=m.run(f['id'],"strongest"); self.assertEqual(worker.call_count,4)
                self.assertNotEqual(x['id'],summ['id'])
                self.assertEqual(calc.call_count,3)
            self.assertEqual(len(m.history()),2)
            result=m.load(summ["id"])
            for p,ref in zip(result["periods"],refs,strict=True):
                for case in m.CASES:
                    self.assertEqual(p["scenarios"][case]["books"]["momentum20"],ref["scenarios"][case]["books"]["momentum20"])
                    self.assertEqual(p["scenarios"][case]["books"]["equal_hold"],ref["scenarios"][case]["books"]["equal_hold"])
            with closing(sqlite3.connect(m._db())) as c,c:
                c.execute("UPDATE studies SET evidence=? WHERE id=?",(b"bad",summ["id"]))
            with self.assertRaisesRegex(ValueError,"archive"): m.load(summ["id"])


if __name__ == "__main__": unittest.main()
