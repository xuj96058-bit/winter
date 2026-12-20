"""Numerical identities, clocks, independent computations and selection bias gates."""
from __future__ import annotations

from unittest import TestCase
from unittest.mock import patch
import json
import numpy as np
import pandas as pd

from tests.test_strategy_rsi_core import bars
from winter_agents.quant_science import algebra,audit,catalog,daily,discovery,estimators as est,lab,replication
from winter_agents.strategy_rsi import machine,mine,remedy,synthesis


class Math(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars={s:bars(339,i) for i,s in enumerate(("A","B","C","D"))}
        cls.d=daily.panel(cls.bars)
        cls.last=str(cls.d["close"].index[251].date())
        cls.x,cls.locked=daily.compute(cls.d,cls.last)

    def test_every_kernel_emits_values_and_agrees_on_truncated_data(self):
        self.assertGreaterEqual(len(self.x),41)
        self.assertEqual(set(self.x),set(catalog.DEFS))
        for n in (134,269):
            short={k:v.iloc[:n].copy() for k,v in self.d.items()}
            x,_=daily.compute(short,self.last)
            for k,f in self.x.items():
                self.assertTrue(f.notna().any().any(),k)
                self.assertFalse(np.isinf(f.to_numpy()).any(),k)
                self.assertTrue(f.iloc[:catalog.DEFS[k][2]-1].isna().all().all(),k)
                np.testing.assert_allclose(x[k],f.iloc[:n],atol=1e-8,rtol=1e-7,err_msg=k,equal_nan=True)

    def test_freeze_never_refits_on_validation_or_new_stocks(self):
        with patch.object(est,"_fit",side_effect=AssertionError("unexpected learning")):
            x,z=daily.compute(self.d,self.last,self.locked)
        self.assertEqual(self.locked,z)
        self.assertLessEqual(max(z["history"]),self.last)
        for name in ("elastic","ridge"):
            np.testing.assert_allclose(x[name],self.x[name],equal_nan=True)
        with self.assertRaises(ValueError):
            daily.compute(self.d,"2016-01-01",self.locked)

    def test_open_cannot_see_the_same_session_close(self):
        f=self.bars["A"]
        days=self.d["close"].index
        m=pd.DataFrame(np.arange(len(days),dtype=float),index=days,columns=["A"])
        frame=daily.project(m,{"A":f})["A"]
        self.assertNotIn("qs_score",f)
        sessions=frame.groupby(daily.dates(f.index)).qs_score
        self.assertTrue(np.isnan(frame.iloc[0].qs_score))
        self.assertEqual(sessions.nunique().max(),1)
        np.testing.assert_allclose(sessions.last(),m["A"].shift(),equal_nan=True)

    def test_missing_intraday_price_and_close_have_distinct_clocks(self):
        f=self.bars["A"].iloc[:78*3]
        before=daily.panel({"A":f})
        k=f.drop(f.index[[3,7,8,9,155]])
        after=daily.panel({"A":k})
        self.assertTrue(np.isnan(after["rv"].iat[0,0]))
        self.assertEqual(after["close"].iat[0,0],before["close"].iat[0,0])
        self.assertTrue(np.isnan(after["close"].iat[1,0]))
        self.assertTrue(np.isnan(daily.project(after["close"],{"A":k})["A"].qs_score.iloc[-1]))
        with self.assertRaises(ValueError):
            daily.panel({"A":pd.concat([f,f.iloc[-1:]])})

    def test_intraday_square_return_definition_and_amihud_units(self):
        f=self.bars["A"].iloc[:78]
        v=np.diff(np.log(np.r_[f.open.iloc[0],f.close]))
        self.assertAlmostEqual(self.x["rv"].iat[0,0],float(np.sqrt(v@v)))
        f=self.d["close"]["A"].to_numpy()
        value=np.mean(np.abs(f[1:21]/f[:20]-1)/(self.d["amount"]["A"].to_numpy()[1:21]/1e6))
        self.assertAlmostEqual(self.x["amihud"].iat[20,0],value)

    def test_conditional_variance_probability_and_direction(self):
        h,c,j,g=est.states(np.ones(24)*.01,np.r_[np.zeros(23),-7.])
        self.assertTrue((h>=0).all() and (h<=1).all())
        self.assertGreater(h[-1],h[-2])
        self.assertEqual(c[-1],-1)
        self.assertEqual(j[-1],.30)
        self.assertAlmostEqual(g[-1],.01)
        self.assertTrue((self.x["hmm"].dropna()<=1.).all().all())

    def test_information_theory_exact_binary_cases(self):
        x=pd.DataFrame({"flag":([1.,-1.]*50),"constant":np.ones(100)})
        h,js,mi=est.information(x)
        self.assertAlmostEqual(h.flag.iloc[-1],1.)
        self.assertAlmostEqual(mi.flag.iloc[-1],1.)
        self.assertAlmostEqual(mi.constant.iloc[-1],0.)
        self.assertAlmostEqual(js.flag.iloc[-1],0.)

    def test_short_window_null_is_calibrated_not_doubled(self):
        null=est.scaling_null()
        self.assertEqual(null["hurst"]["n"],2048)
        self.assertTrue(.40<null["hurst"]["center"]<.49)
        self.assertTrue(.55<null["hurst_rs"]["center"]<.63)
        self.assertTrue(.44<null["dfa"]["center"]<.55)
        walk=np.random.default_rng(99).normal(size=126).cumsum()
        m=np.arange(2,21)
        target=np.polyfit(np.log(m),np.log([np.std(walk[t:]-walk[:-t]) for t in m]),1)[0]
        self.assertAlmostEqual(est.variogram(walk)[-1],target)

    def test_isotropic_shrinkage_matches_outer_product_definition(self):
        rng=np.random.default_rng(701)
        a=rng.normal(size=(72,4))*np.arange(1,5)
        b,k=est.shrink_cov(a)
        centered=a-a.mean(axis=0)
        outer=np.array([np.outer(r,r) for r in centered])
        cov=outer.mean(0)
        target=np.eye(4)*np.trace(cov)/4
        num=np.mean(np.square(outer-cov).sum(axis=(1,2)))/len(a)
        den=np.square(cov-target).sum()
        self.assertAlmostEqual(k,min(1,num/den))
        np.testing.assert_allclose(b,(1-k)*cov+k*target)
        self.assertGreaterEqual(np.linalg.eigvalsh(b).min(),-1e-10)

    def test_adf_and_kpss_against_direct_regression(self):
        rng=np.random.default_rng(19)
        y=rng.normal(size=64).cumsum()
        dy=np.diff(y)
        design=np.c_[np.ones(62),y[1:-1],dy[:-1]]
        coef=np.linalg.inv(design.T@design)@design.T@dy[1:]
        e=dy[1:]-design@coef
        t=coef[1]/np.sqrt(e.dot(e)/59*np.linalg.inv(design.T@design)[1,1])
        self.assertAlmostEqual(est._adf(y,1),t)
        centered=y-y.mean()
        lrv=np.mean(centered**2)+sum(2*(1-k/5)*sum(centered[k:]*centered[:-k])/64 for k in range(1,5))
        self.assertAlmostEqual(est._kpss(y),sum(centered.cumsum()**2)/64**2/lrv)

    def test_tsmom_reuses_existing_kernel_and_resets_at_gap(self):
        from winter_agents import quant_papers
        expected=quant_papers.weights("tsmom",self.d["close"])
        np.testing.assert_allclose(self.x["tsmom"].iloc[252:],expected.iloc[252:])
        close=self.d["close"].copy()
        close.iloc[190,2]=np.nan
        self.assertTrue(daily.existing(close)["bab"].isna().all().all())

    def test_reproduction_never_returns_forward_returns_or_trade_signals(self):
        summary=replication.nonlocal_volatility(self.x)
        self.assertEqual(summary["trials"],6)
        self.assertTrue(all("delta_pp" in r for r in summary["evidence"]))
        report=replication.volatility(self.x,"source")
        self.assertEqual(report["trials"],3)
        self.assertTrue(all(r["valid_days"]>100 for r in report["evidence"]))


class Language(TestCase):
    def setUp(self):
        rng=np.random.default_rng(1234)
        self.data={k:pd.DataFrame(rng.normal(size=(291,4))) for k in ("ret","rv","mom")}
    def test_only_plain_declared_mathematics(self):
        for code in ("None","1","ret.iloc[-1]","ret[0]","abs.__call__(ret)","lag(ret,-1)",
                     "lag(ret,0)","lag(ret,127)","z(ret,1)","ret.argmax()","eval(ret)","ret**2","ret // 2",
                     "ret+nan","ret+21","__import__(os)","ret or rv","tanh("*13+"ret"+")"*13,
                     "ret+holdout","1e1000*ret","ret;pass","exit(ret)","a.b","[ret]"):
            with self.subTest(code=code),self.assertRaises(ValueError):
                algebra.describe(code,self.data)
        with self.assertRaises(ValueError):
            algebra.compute("ret/0",self.data)
        with self.assertRaises(ValueError):
            algebra.challenge("ret-ret",("ret",))
        self.assertTrue(algebra.compute("rv/(ret-ret)",self.data).isna().all().all())

    def test_distinguishes_structure_from_parameter_only_edit(self):
        a=algebra.describe("avg(ret,10)+rv",self.data)
        b=algebra.describe("rv+avg(ret,20)",self.data)
        self.assertEqual(a["shape"],b["shape"])
        self.assertNotEqual(a["identity"],b["identity"])
        self.assertNotEqual(a["shape"],algebra.describe("rv*avg(ret,20)",self.data)["shape"])

    def test_every_operation_is_prefix_causal(self):
        for expr in (["%s(ret,5)"%k for k in algebra.WINDOWS]+["%s(ret)"%k for k in algebra.SCALARS]+
                     ["%s(ret,rv)"%k for k in algebra.PAIRS]):
            desc=algebra.describe(expr,self.data)
            self.assertTrue(algebra.challenge(expr,tuple(desc["inputs"]))["passed"],expr)
        self.assertTrue(algebra.compute("lag(ret,1)",self.data).equals(self.data["ret"].shift()))

    def test_directional_information_detects_lagged_driver_and_rejects_gaps(self):
        rng=np.random.default_rng(771)
        x=pd.DataFrame(rng.choice([-1.,1.],size=(225,4)))
        y=x.shift(1)
        bank={"peer":x,"ret":y}
        expr="flow(peer,ret)"
        actual=algebra.compute(expr,bank)
        self.assertGreater(float(actual.iloc[100:].mean().mean()),.94)
        self.assertLess(float(algebra.compute("flow(ret,peer)",bank).iloc[100:].mean().mean()),.065)
        self.assertTrue(actual.iloc[:81].isna().all().all())
        self.assertTrue(lab.independent(algebra.describe(expr,bank),bank,actual)["passed"])
        y.iloc[110]=np.nan
        broken=algebra.compute(expr,bank)
        self.assertTrue(broken.iloc[110:191].isna().all().all())
        self.assertEqual(len(replication.information(bank,"article")["evidence"]),2)

    def test_dynamic_combination_is_time_ordered(self):
        # Positive calls are better in the first half, negative calls in the second.
        n=130
        f=pd.DataFrame(np.ones((n,2)))
        r=f*.01
        r.iloc[65:]*=-1
        values={"mom":f,"rv":-f,"ret":r}
        expr="blend(mom,rv,ret)"
        x=algebra.compute(expr,values)
        self.assertTrue(x.iloc[:32].isna().all().all())
        self.assertTrue((x.iloc[32:65]>.7).all().all())
        self.assertTrue((x.iloc[97:]<-.7).all().all())
        self.assertTrue(x.iloc[:66].equals(algebra.compute(expr,{k:v.iloc[:66] for k,v in values.items()})))
        info=lab.independent(algebra.describe(expr,values),values,x)
        self.assertEqual(info["replayed_cells"],260)
        self.assertRaises(ValueError,algebra.describe,"blend(mom,rv,lag(ret,2))",values)
        self.assertRaises(ValueError,algebra.describe,"blend(mom,rv,rv)",values)

    def test_long_panel_uses_only_causal_worker_batches(self):
        f=pd.DataFrame(np.ones((1011,2)),index=pd.bdate_range("2001-01-01",periods=1011),columns=["A","B"])
        meta=dict(id="long_sample",columns_required=["close"],extras_required=[],requires_sector=False,
                  universe=["equity_us"],min_warmup_bars=99)
        seen=[]
        def call(request,timeout):
            self.assertEqual(len(request["dates"]),max(request["points"])+1)
            seen.append(len(request["points"]))
            return [[x,x] for x in request["points"]]
        with patch.object(catalog,"zoo",return_value={meta["id"]:meta}),patch(
                "winter_agents.vibe_factors._request",side_effect=call):
            values=daily.zoo_output({"close":f},meta["id"])
            self.assertEqual(seen,[1000,11])
            self.assertEqual(values.iloc[-1,0],1010)

    def test_sandbox_and_independent_array_oracle(self):
        for form in ("residual(tanh(z(ret,10)),rv)","adapt(ema(delta(ret,2),6),abs(rv))","rank(ret)+sign(mom)",
                     "kernel(mom,rv)+state(ret,mom)","blend(tanh(ret),rv,ret)"):
            spec=algebra.describe(form,self.data)
            bank={k:self.data[k] for k in spec["inputs"]}
            score=algebra.compute(form,bank)
            self.assertTrue(lab.independent(spec,bank,score)["passed"])
        with self.assertRaises(ValueError):
            lab.independent(spec,bank,score+1)

    def test_field_cannot_be_used_as_an_intraday_window(self):
        with self.assertRaises(ValueError):
            machine.describe("def strategy(bar, memory):\n    return avg(bar.qs_score, 5) > 0, False, 0, 0")
        with self.assertRaises(ValueError):
            machine.describe("def strategy(bar, memory):\n    bar.qs_score=1\n    return True, False, 0, 0")

    def test_proxy_counts_do_not_impose_an_unresolvable_p_value(self):
        data=np.random.default_rng(7).normal(size=(330,5))*.0003
        data[:,0]+=.002
        f=pd.DataFrame(data,columns=list("abcde"))
        test=audit.search_correction(f,"a",826)
        self.assertLess(test["resolution"],.05)
        self.assertLess(test["adjusted_p"],.05)
        self.assertEqual(test["dsr"]["trial_count"],826)
        self.assertFalse(audit.search_correction(f.iloc[:251],"a",826)["passed"])
        self.assertRaises(ValueError,audit.search_correction,f,"a",3)

    def test_equal_paths_are_no_increment_and_dates_must_match(self):
        a=self.data["ret"][0]
        self.assertEqual(audit.paired(a,a)["upper_bp"],0.)
        self.assertRaises(ValueError,audit.paired,a,a.iloc[:-1])
        self.assertTrue(audit.hac(a)["se_bp"]>=0)

    def test_replay_is_exact_even_when_the_opposite_sign_is_better(self):
        x=self.data["ret"]
        target=-x.shift(1)*.01
        self.assertEqual(discovery.evaluate(x,target)["direction"],-1)
        old={**algebra.describe("ret",self.data),"source_ids":["previous"]}
        plan=dict(seed="decay",preference=[],prior=dict(replay=[old]),screen_cap=18,
                  reading=dict(papers=[]),budget=dict(evolution_depth=2))
        d={"open":x*0+1,"close":target+1}
        scan=discovery.discover(d,self.data,plan,lambda:None)
        row=next(r for r in scan["archive"] if r["origin"]=="retest")
        self.assertEqual(row["score"]["direction"],1)
        self.assertLess(row["score"]["quality"],0)
        self.assertEqual(row["expression"],old["formula"])
        self.assertEqual(row["parents"],[old["identity"]])
        self.assertEqual(scan["tries"],2*len(scan["archive"]))
        joint=next(r for r in scan["archive"] if r["origin"]=="combination")
        self.assertEqual(joint["expression"],joint["formula"])
        self.assertEqual(joint["score"]["direction"],1)
        old["identity"]="outdated"
        stale=discovery.discover(d,self.data,plan,lambda:None)
        self.assertFalse(stale["archive"][0]["score"]["ok"])
        self.assertIn("指紋",stale["archive"][0]["score"]["reason"])

    def test_empty_adverse_search_and_rejected_tree_spend_trials_once(self):
        stamp=pd.date_range("2023-01-03",periods=90,freq="5min",tz="UTC")
        frames=dict(A=pd.DataFrame(1.,index=stamp,columns=list(mine.TERMS)))
        trades=[dict(symbol="A",pnl=-1,signal=t+pd.Timedelta(minutes=5),shares=1,entry=100) for t in stamp]
        doc={"science":{"search":{}}}
        for _ in range(2):
            self.assertIsNone(remedy.pattern(frames,trades,**mine.search_log(doc,"adverse")))
        with patch.object(mine,"_extract",return_value=()),patch.object(synthesis,"_branches",return_value=([],19)):
            for rev in (5,6):
                self.assertIsNone(synthesis.generate(frames,{},24,rev,**mine.search_log(doc,"tree",horizon=24,revision=rev)))
        self.assertEqual(mine.search_log({},"adverse"),{})
        saved=dict(condition_searches=doc["pending_searches"],partitions=dict(tested=19))
        d=dict(attempts=[saved],discovery=dict(tested=12))
        self.assertEqual(audit.condition_counts(d),dict(adverse=len(mine.TERMS)*2,pairs=12,tree=38))
        saved["partitions"]["tested"]=39
        self.assertRaises(ValueError,audit.condition_counts,d)
        legacy=dict(attempts=[dict(diagnosis=dict(adverse_pattern=dict(tested=14)))])
        self.assertEqual(audit.condition_counts(legacy)["adverse"],14)

    def test_capped_stats_do_not_forge_a_diagnosis(self):
        self.assertIsNone(audit.hac(np.ones(5)))
        self.assertIsNone(audit.benford(pd.DataFrame([1,0]))["mad"])
        self.assertFalse(discovery.evaluate(self.data["ret"]*0,self.data["rv"])["ok"])
