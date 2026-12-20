"""Phase 7. Old and learned models, independent arithmetic, frozen simulations and one library."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import math
import json
import numpy as np
import pandas as pd

from tests.test_continuous_research import Fixture
from tests.test_science_papers import FEED
from winter_agents.continuous import planner,store
from winter_agents.quant_science import (algebra,audit,calibration,catalog,daily,estimators,
                                         evidence,lab,ledger,papers,stress)


def inputs(n=330):
    rng=np.random.default_rng(20261219)
    scale=np.where((np.arange(n)//22)%2,.026,.005)
    a=rng.normal(size=(n,4))*scale[:,None]
    a[155:161,0]=np.nan
    r=pd.DataFrame(a,index=pd.bdate_range("2012-04-05",periods=n),columns=list("ABCD"))
    z=r/.012
    h,g=[pd.DataFrame({s:estimators.states(r[s].to_numpy(),z[s].to_numpy())[i] for s in r},
                     index=r.index) for i in (0,3)]
    return r,z,h,g


class Learning(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=inputs()
        cls.last=str(cls.data[0].index[284].date())
        cls.bank,cls.fit=calibration.apply(*cls.data,cls.last)
        cls.locked=dict(fits=cls.fit,history={},asof=cls.last)

    def test_bounded_search_records_failures_and_fit_dates(self):
        self.assertEqual(self.fit["trials"],14)
        self.assertGreater(self.fit["evaluations"],0)
        for t,s in self.fit["history"].items():
            self.assertLess(s["fit_end"],s["inner_start"])
            self.assertLess(s["inner_start"],t)
            self.assertLessEqual(t,self.last)
            self.assertEqual(len(s["trials"]),7)
            self.assertEqual(sum(a["accepted"] for a in s["trials"]),len(s["winner"]))
            for k in s["winner"]:
                options=[v for v in s["trials"] if v["model"]==k and "loss" in v]
                winner=next(a for a in options if a["accepted"])
                if k=="hmm":
                    best=min(v["config"][0] for v in options if v["supported"] and v["gap"]<=v["paired_se"])
                    self.assertEqual(winner["config"][0],best)
                else:
                    self.assertEqual(winner["loss"],min(x["loss"] for x in options))
        self.assertTrue(all(c>0 for c in self.fit["verified_cells"].values()))
        model=next(s["winner"] for s in self.fit["history"].values() if "hmm" in s["winner"])
        h=model["hmm"]
        self.assertTrue(np.all(np.diff(h["sd"])>=0))
        np.testing.assert_allclose(np.array(h["p"]).sum(1),1)
        w,a,b=model["garch"]["theta"]
        self.assertTrue(w>0 and a>=0 and b>=0 and a+b<1)

    def test_frozen_replay_changes_no_past_value_gaps_split_and_no_refitting(self):
        changed=[a.copy() for a in self.data]
        for x in changed[:2]:
            x.iloc[285:]*=-40
        with patch.object(lab,"_worker",side_effect=AssertionError("refit")):
            bank,locked=calibration.apply(*changed,self.last,self.locked)
        self.assertEqual(locked,self.fit)
        for k in calibration.FIELDS:
            a=bank[k]
            self.assertTrue(a.iloc[:125].isna().all().all())
            self.assertTrue(a.iloc[155:161,0].isna().all())
            np.testing.assert_allclose(a.iloc[:285],self.bank[k].iloc[:285],equal_nan=True)
            self.assertTrue(np.isfinite(a.iloc[161,0]))
        cropped=[t.iloc[161:190] for t in changed]
        cold,_=calibration.apply(*cropped,self.last,self.locked)
        for k in calibration.FIELDS:
            np.testing.assert_allclose(bank[k].iloc[161:190,0],cold[k].iloc[:,0],atol=1e-10)

    def test_can_decline_dynamics_and_recover_identifiable_known_processes(self):
        # Strongly separated artificial distributions. This is a numerical control,
        # not a measurement of regime identification accuracy on market data.
        rng=np.random.default_rng(729410237)
        width=16
        states=[4,1,3,1,2]
        t=210
        r=np.zeros((len(states)*t,width))
        z=np.zeros_like(r)
        for j,k in enumerate(states):
            idx=rng.integers(k,size=width)
            scales={1:[1.],2:[.4,2.],3:[.25,.95,2.9],4:[.22,.6,1.5,4.]}[k]
            g=np.ones(width)
            for i in range(t):
                pos=j*t+i
                if i:
                    if k>1:
                        idx=(idx+(rng.random(width)<.05)*rng.integers(1,k,size=width))%k
                    g=.04+.11*r[pos-1]**2+.85*g
                z[pos]=rng.normal(size=width)*np.array(scales)[idx]
                r[pos]=rng.normal(size=width)*(np.sqrt(g) if k>1 else 1.)
        out=lab._worker(dict(op="learn",r=(r/100).tolist(),z=z.tolist(),
                             indices=[(i+1)*t-1 for i in range(len(states))]),reference=True)
        for k,epoch in zip(states,out["history"]):
            self.assertEqual(epoch["selection"]["hmm"]["states"],k)
            self.assertEqual(epoch["selection"]["garch"]["supported"],k>1)
            if k>1:
                m=epoch["winner"]["hmm"]
                np.testing.assert_allclose(m["duration"],1/(1-np.diag(m["p"])))
                np.testing.assert_allclose(epoch["winner"]["garch"]["theta"],[.04,.11,.85],atol=.055)

    def test_wrong_fit_stamp_and_stale_seal_are_refused(self):
        bad=deepcopy(self.locked)
        bad["fits"]["history"][self.last]={}
        with self.assertRaises(ValueError):
            calibration.apply(*self.data,self.last,bad)
        with self.assertRaises(ValueError):
            calibration.apply(*self.data,"2010-01-01",self.locked)
        for theta in ((-.2,.1,.5),(.1,.6,.4),(0,.1,.1)):
            with self.assertRaises(ValueError):
                calibration._parameters(dict(garch=dict(theta=theta)))

    def test_unstable_data_has_attempts_but_no_available_parameters(self):
        blank=[x.iloc[:140].fillna(0)*0 for x in self.data]
        scores,fit=calibration.apply(*blank,None)
        self.assertEqual(fit["trials"],7)
        self.assertFalse(any(x.notna().any().any() for x in scores.values()))
        self.assertFalse(any(s["better"] for s in fit["compared"].values()))

    def test_independent_filter_corruption_is_blocking(self):
        def corrupted(data,reference=False):
            n,m=np.shape(data["z"])
            return dict(history=[dict(winner={},trials=[{}]*7)],hmm=np.zeros((n,m)),garch=np.zeros((n,m)))
        with patch.object(lab,"_worker",side_effect=corrupted),self.assertRaises(ValueError):
            calibration.apply(*(x.iloc[:140] for x in self.data),None)

    def test_decaying_hawkes_scale_does_not_remember_expired_jumps(self):
        x=pd.DataFrame({s:.05+a*.65**np.arange(245) for s,a in zip("ABCD",[.25,1.,.08,1.5])})
        x.iloc[122:]+=x.iloc[:123].to_numpy()-.05
        bank={"hawkes":x}
        spec=algebra.describe("tanh(z(hawkes,16))",bank)
        actual=algebra.compute(spec["formula"],bank)
        self.assertTrue(lab.independent(spec,bank,actual)["passed"])
        sd=algebra.compute("sd(hawkes,16)",bank)
        np.testing.assert_allclose(sd.iloc[15:],[x.iloc[i-15:i+1].std().to_numpy()
                                   for i in range(15,len(x))],rtol=1e-10,atol=1e-16)
        self.assertTrue(actual.iloc[85:122].isna().all().all())
        part=algebra.compute(spec["formula"],{"hawkes":x.iloc[105:]})
        np.testing.assert_allclose(actual.iloc[120:],part.iloc[15:],equal_nan=True)

    def test_estimator_must_win_multiple_forward_blocks(self):
        gain=np.ones((45,3))
        self.assertTrue(calibration._compare(gain)["better"])
        self.assertFalse(calibration._compare(gain[:29])["better"])
        gain[:30]*=-.001
        self.assertFalse(calibration._compare(gain)["better"])


class Outcomes(TestCase):
    def test_recovery_counts_first_loss_and_open_drawdown(self):
        x=pd.Series([-.2,.25,0,-.02,-.01,-.01],index=pd.date_range("2019-09-01",periods=6))
        r=evidence.recovery(x)
        self.assertEqual((r["underwater"],r["open_days"],r["days_from_trough"]),(3,3,1))
        self.assertEqual(r["peak"],"期初")
        self.assertEqual(r["trough"],"2019-09-01")
        r=evidence.recovery(x.iloc[3:])
        self.assertFalse(r["recovered"])
        self.assertIsNone(r["recovery_day"])
        self.assertIsNone(r["days_from_peak"])
        with self.assertRaises(ValueError):
            evidence.recovery(x-1)

    def test_minimum_length_hac_and_nonpositive_edge(self):
        base=pd.Series(np.repeat([-.01,.013],40))
        hac=audit.hac(base)
        x=evidence.confidence(base,hac,0.)
        self.assertGreater(x["minimum"],len(base))
        self.assertEqual(x["remaining"],math.ceil(x["minimum"])-len(base))
        self.assertLess(x["lo_sharpe"],x["annual"])
        self.assertAlmostEqual(x["adjusted"],x["psr"])
        for b in (x["sr"],2.):
            bad=evidence.confidence(base,hac,b)
            self.assertIsNone(bad["minimum"])
            self.assertIsNone(bad["remaining"])
        self.assertIsNone(evidence.confidence(base*0,audit.hac(base*0),0)["minimum"])
        self.assertNotIn("psr",evidence.confidence(base[:4],None))

    def test_execution_does_not_charge_slippage_twice_and_skips_unmatched(self):
        idx=pd.date_range("2023-05-02 09:30",periods=14,freq="5min",tz="America/New_York")
        f=pd.DataFrame(dict(high=100.,low=100.,close=100.,volume=1000.),index=idx)
        trade=dict(symbol="A",entry_time=str(idx[1]),exit_time=str(idx[7]),signal=str(idx[1]),
                   entry=100.05,exit=99.95,shares=100,reason="rule")
        r=evidence.execution(dict(trades=[trade]),evidence.benchmarks({"A":f}),5)
        self.assertAlmostEqual(r["entry"]["shortfall_bp"],10.0025)
        self.assertAlmostEqual(r["exit"]["shortfall_bp"],9.9975)
        self.assertEqual(r["entry"]["vwap_bp"],r["entry"]["shortfall_bp"])
        self.assertEqual(r["exit"]["twap_bp"],r["exit"]["shortfall_bp"])
        trade["reason"]="stop"
        r=evidence.execution(dict(trades=[trade]),evidence.benchmarks({"A":f.drop(idx[3])}),5)
        self.assertIsNone(r["entry"]["vwap_bp"])
        self.assertIsNone(r["exit"]["shortfall_bp"])
        self.assertEqual(r["exit"]["omitted"],1)
        self.assertIsNone(r["unfilled_opportunity_cost"])

    def test_capped_minimum_variance_no_future_and_singular(self):
        cov=np.diag([1.,3.,8.,9.])
        w=evidence._weights(cov)
        self.assertAlmostEqual(w.sum(),1)
        self.assertAlmostEqual(w[0],.4)
        self.assertLess(w@cov@w,cov.sum()/16)
        self.assertIsNone(evidence._weights(np.ones((4,4))))
        self.assertIsNone(evidence._weights(np.eye(2)))
        panel=self.market()
        before,_=evidence.allocation(panel)
        panel["close"].iloc[64:]*=[1.,.2,3,1]
        after,_=evidence.allocation(panel)
        self.assertEqual(before["rebalances"][0]["weights"],after["rebalances"][0]["weights"])
        self.assertNotEqual(before["rebalances"][0]["realized"],after["rebalances"][0]["realized"])

    @staticmethod
    def market():
        r=inputs()[0].iloc[:145].fillna(0)
        return dict(close=100*np.exp(r.cumsum()),amount=r*0+1e8)

    def test_independent_coint_critical_surface_portfolio_and_path(self):
        panel=self.market()
        x=np.log(panel["close"])
        other=daily._other(x)
        stats=pd.DataFrame({k:estimators.stationarity(x[k].to_numpy(),other[k].to_numpy())[2] for k in x},
                           index=x.index)
        data=panel["close"]["A"]
        outcome=dict(curve=list(zip(data.index,data)),trades=[])
        outcome["metrics"]=dict(return_pct=data.iloc[-1]-100)
        net=audit.net(outcome,100)
        r=audit.diagnostic(outcome,panel,100)
        r["evidence"]=evidence.confidence(net,r["hac"],.001)
        r.update(trade_totals=[40,20,20,200,100],quarter_kelly=.0625)
        market=(panel,dict(coint=stats),*evidence.allocation(panel))
        fn=lambda:evidence.verification({"a":net},{"a":r},market=market)
        result=fn()
        self.assertTrue(result["passed"],result)
        self.assertGreater(result["allocations"],0)
        self.assertEqual(result["coint"]["n"],12)
        np.testing.assert_allclose(result["coint"]["critical"],[-4.078726898463089,-3.434834787100025,
                                                                  -3.1124559460821364],atol=1e-12,rtol=0)
        self.assertFalse(np.isfinite(estimators.stationarity(x.A.to_numpy(),x.A.to_numpy())[2]).any())
        r["evidence"]["lo_t"]+=.01
        r["quarter_kelly"]=.2
        stats.iloc[-1,0]+=1
        market[3][0]["matrix"][0,0]*=1.1
        bad=fn()
        self.assertFalse(bad["passed"])
        self.assertTrue({"a.lo_t","a.kelly","covariance.0","Engle-Granger.2"}<=set(bad["mismatches"]))

    def test_numerical_or_simulation_failures_fence_off_unseen_samples(self):
        for issue in ("simulation","numerical"):
            item=dict(train=dict(trades=20),index=1,dev_reasons=[])
            doc=dict(model_audit=dict(statistics={},advice={"V2":dict(issue=issue)},
                    crosscheck=dict(passed=issue!="numerical"),
                    simulation=dict(versions={"V2":dict(passed=issue!="simulation")})))
            self.assertEqual(audit.admission(doc,[item]),[])
            self.assertEqual(item["model_failure"],issue)

    def test_budget_decisions_distinguish_shortfall_from_no_finite_horizon(self):
        candidate=dict(train=dict(trades=99,return_pct=6.),index=2)
        info=dict(n=330,remaining=29,lo_t=3,minimum=359,benchmark=.1)
        def action():
            return audit.advise(candidate,dict(evidence=info),{},dict(passed=True,active=9,tests=[]),dict(passed=True))["action"]
        self.assertEqual(action(),"more_data")
        info.update(remaining=None,minimum=None)
        self.assertEqual(action(),"redesign")
        info.update(remaining=0,minimum=121)
        self.assertEqual(action(),"continue")
        candidate["duplicate"]=True
        self.assertEqual(action(),"retire")


class Artificial(TestCase):
    def test_identical_seed_identical_path_jump_and_real_session_clock(self):
        first,parts=stress.generate(487,warmup=40)
        again,same=stress.generate(487,warmup=40)
        second,other=stress.generate(488,reverse=True,warmup=40)
        self.assertEqual(parts,same)
        self.assertEqual(list(parts),list(other)[::-1])
        p=daily.panel(first)
        self.assertFalse(p["close"].isna().any().any())
        self.assertEqual(len(p["close"]),40+len(parts)*stress.DAYS)
        for k,f in first.items():
            pd.testing.assert_frame_equal(f,again[k])
            self.assertFalse(f.equals(second[k]))
            self.assertTrue((f.low<=f[["close","open"]].min(axis=1)).all())
            self.assertTrue((f.high>=f[["close","open"]].max(axis=1)).all())
            pos=parts["gap"]
            self.assertLess((f.open/f.close.shift(1)-1).iloc[pos].min(),-.07)

    def test_simulation_rebases_only_last_known_estimates_without_mutating_training(self):
        base=dict(history={"2022-06-01":1,"2022-03-05":2},asof="2022-06-01",
                  fits=dict(history={"2022-05-01":3,"2022-02-01":4},asof="2022-06-01"))
        copy=deepcopy(base)
        result=stress._frozen(base)
        self.assertEqual(list(result["history"].values()),[1])
        self.assertEqual(list(result["fits"]["history"].values()),[3])
        self.assertEqual(base,copy)


class Library(Fixture):
    def test_guides_preserve_old_names_implementation_and_distinct_lookbacks(self):
        from winter_agents import factor_guide
        guides=factor_guide.guides()
        factors=catalog.zoo()
        with store.connect(True) as db:
            rows={r["key"]:r for r in catalog.inventory(db,removed={"qlib158_sump5"}) if r["key"] in factors}
        self.assertEqual(len(rows),478)
        windows={}
        for key,row in rows.items():
            meta=factors[key]
            guide=guides[key]
            self.assertTrue(row["title"]==guide.title and row["family"])
            self.assertEqual(row["guide"],dict(measure=guide.measure,reading=guide.reading,caution=guide.caution))
            self.assertEqual(row["version"],meta["source_sha256"])
            self.assertEqual(row["formula"],meta["formula_latex"])
            self.assertEqual(len(row["aliases"]),len(set(row["aliases"])))
            names={s for s in (meta["name_zh"],meta["nickname"]) if s}
            self.assertTrue(names<={key,row["title"],*row["aliases"]},key)
            if "window" in row:
                windows.setdefault(row["family"],[]).append(row["window"])
        self.assertEqual(len(windows),29)
        self.assertTrue(all(seq==[5,10,20,30,60] for seq in windows.values()))
        self.assertEqual(rows["qlib158_sump5"]["warmup"],6)
        self.assertEqual(rows["qlib158_sump5"]["status"],"已停用")
        self.assertFalse(rows["qlib158_sump5"]["eligible"])
        self.assertTrue(rows["qlib158_sump10"]["eligible"])

    def test_custom_aliases_are_read_only_and_never_become_research_inputs(self):
        from winter_agents import strategy_library as lib
        with patch.object(lib.a1,"PRIVATE",self.tmp),patch.object(lib,"custom_scores",side_effect=AssertionError):
            for key,title,op,n in (("user_a","甲","momentum",10),("user_b","乙","momentum",10),
                                   ("user_c","丙","momentum",20),("user_d","丁","mean_gap",10)):
                lib.add_factor(key,title,op,n)
            lib.set_available("factor","user_a",False)
            lib.set_available("factor","user_c",False)
            before=lib.custom_catalog()
            with store.connect(True) as db:
                rows={r["key"]:r for r in catalog.inventory(db) if r["uid"].startswith("custom.")}
            self.assertEqual(lib.custom_catalog(),before)
            self.assertEqual(set(rows),{"user_b","user_c","user_d"})
            self.assertEqual(set(rows["user_b"]["aliases"]),{"甲","user_a"})
            self.assertEqual(set(rows["user_b"]["sources"]),{"user_a","user_b"})
            self.assertEqual([t["level"] for t in rows["user_b"]["records"]],["自訂，僅查閱","已停用"])
            self.assertEqual(rows["user_c"]["status"],"已停用")
            self.assertFalse(any(r["eligible"] for r in rows.values()))
            self.assertFalse(set(rows)&(set(catalog.zoo())|set(catalog.DEFS)))
            with self.assertRaises(ValueError):
                algebra.describe("user_b",set(catalog.zoo())|set(catalog.DEFS))

    def test_same_expression_many_sources_different_clocks_are_distinct(self):
        with store.connect(True) as db:
            for number in (1,2):
                card=papers.parse_feed(FEED)[0]
                card["id"]=f"2001.0000{number}v2"
                card["url"]="https://arxiv.org/abs/"+card["id"]
                card["math"]=[dict(formula="flow(peer,ret)" if number==1 else "flow(peer, ret)",
                                   label="1",math="x",level="test",assumptions="test")]
                db.execute("INSERT INTO cr_papers VALUES(?,?,?,?,?)",
                           (card["id"],store.now(),card["source"],store.encode(card),catalog.fingerprint(card)))
            before=db.total_changes
            rows=catalog.inventory(db,removed=set())
            self.assertEqual(before,db.total_changes)
        self.assertEqual(len(rows),len(set(x["uid"] for x in rows)))
        self.assertEqual(sum(r["section"]=="原有策略" for r in rows),len(planner.FEATURES))
        self.assertEqual(sum(r["section"]=="原生模型" for r in rows),len(catalog.DEFS))
        self.assertEqual(sum(r["section"]=="因子目錄" for r in rows),len(catalog.zoo()))
        self.assertEqual(sum(r["section"]=="風險與驗證" for r in rows),len(catalog.AUX))
        self.assertEqual({r["key"] for r in rows if r["family"]=="隔夜跳空"},{"gap","bar.gap"})
        self.assertEqual({r["variant"] for r in rows if r["family"]=="GARCH"},{"固定基準","自主估計"})
        eq,=[r for r in rows if r["formula"]=="flow(peer, ret)"]
        self.assertEqual(len(eq["sources"]),2)
        self.assertEqual(len(eq["records"]),2)

    def test_reuse_requires_two_disjoint_full_periods_and_forward_evidence_per_implementation(self):
        # Isolate the registration policy. The complete, undisclosed-sample run is exercised in
        # test_science_workflow. Overlapping passes and renamed runs must not create new evidence.
        spec=algebra.describe("ret",catalog.DEFS)
        def study(run,start,end,version="a",passed=True):
            item=dict(index=0,model=dict(**spec,implementation=version),formula=spec["formula"],
                      score=0.,train={"trades":15},outcome="shortlist")
            return dict(id=run,attempts=[item],science={"fields":["ret"]},execution_authorized=False,
                        plan=dict(max_dd=10),final=dict(index=0,passed=passed,multiplicity=dict(passed=passed)),
                        periods=dict(train=dict(start=start,end=start),final=dict(end=end)),
                        robustness=dict(passed=True),development_seal="fixture",opened=True,
                        decision=dict(status="passed" if passed else "rejected"))
        first=study("a","2001-01-01","2002-12-31")
        overlap=study("overlap","2002-12-31","2004-01-01")
        second=study("b","2005-01-01","2006-12-31")
        forward=dict(metrics=dict(return_pct=1,drawdown_pct=2,trades=10,missing_held=0,unresolved=0),
                     span=["2007-01-01","2007-04-02"])
        with store.connect(True) as db:
            def current(doc):
                return ledger._read(db,ledger._key(doc["attempts"][0]["model"]))
            for d in (first,first,overlap):
                ledger.record(db,d)
            self.assertEqual(current(first)["state"],"validated")
            self.assertEqual([e["counts"] for e in current(first)["evidence"]],[True,False])
            ledger.record(db,second)
            self.assertEqual(current(first)["state"],"replicated")
            ledger.observe(db,second,forward)
            self.assertEqual(current(first)["state"],"observed")
            newer=study("different","2008-01-01","2009-12-31",version="b")
            ledger.record(db,newer)
            self.assertEqual(current(newer)["state"],"validated")
            self.assertFalse(current(newer)["execution_authorized"])
            ledger.record(db,study("lost","2010-01-01","2011-12-31",passed=False))
            self.assertEqual(current(first)["state"],"quarantined")
            self.assertEqual(current(newer)["state"],"validated")
            self.assertEqual(sum(r["key"]=="ret" for r in catalog.inventory(db)),1)

    def test_resource_allocation_memory_does_not_use_later_or_sealed_evidence(self):
        with store.connect(True) as db:
            for i,decision in enumerate(("continue","more_data","redesign","retire")):
                model=algebra.describe(["ret","mom","gap","volume"][i],catalog.DEFS)
                test=dict(model=dict(**model,implementation="test"),index=i,formula=model["formula"],score=1,
                          train={"trades":1},outcome="inconclusive")
                record=dict(id="stage"+str(i),attempts=[test],science={"fields":["ret"]},decision={"status":"rejected"},
                     periods=dict(train=dict(start="2002-03-04",end="2003-02-01"),final=dict(end="2005-07-01")),
                     model_audit=dict(advice={f"V{i+1}":dict(action=decision)}))
                ledger.record(db,record)
            future=ledger.development(db,"2004-04-01")
            self.assertEqual([r["formula"] for r in future["replay"]],["ret","mom"])
            self.assertEqual(len(future["avoid"]),2)
            self.assertFalse(ledger.development(db,"2003-02-01")["replay"])
            self.assertNotIn("rejected",json.dumps(future))
