"""Paper fills are rebuilt from signals and per-session bars, including forward gates."""
import copy
from datetime import date, datetime, timezone
import json
import math
import statistics
import unittest

from winter_agents import vibe_paper_book as b


def bars(day, o=10., c=10., div=0.):
    return {s:dict(date=day,open=o,close=c,dividend=div) for s in b.SYMBOLS}


def decision(prev,day,names):
    return dict(signal_date=prev,trade_date=day,selected=list(names))


def tiny():
    dates=["2026-09-04","2026-09-08","2026-09-09","2026-09-10"]
    data={s:{} for s in b.SYMBOLS}
    for d in dates:
        for s,v in bars(d).items():
            data[s][d]=v
    data["XLK"][dates[2]].update(open=15.,close=15.,dividend=1.0)
    data["XLE"][dates[2]].update(open=12.,close=10.,dividend=2.0)
    report=dict(id="VF-toy",factor_id="toy",strategy=dict(top_k=1),direction="strongest",
                start=dates[1],end=dates[-1],sessions=3,source_sha256={s:"a"*64 for s in b.SYMBOLS},
                protocol=dict(capital=1000.,commission_bps=0.,slippage_bps=0.))
    prepared=dict(days=dates,data=data,symbols=list(b.SYMBOLS),decisions=[
        decision(dates[0],dates[1],["XLK"]),decision(dates[1],dates[2],["XLE"])])
    return report,prepared


class LocalPaperBook(unittest.TestCase):
    def test_no_lookahead_cash_or_source_mutation(self):
        report,p=tiny()
        plan=b.prepare(report,p)
        snapshot=copy.deepcopy(plan)
        start=b.initial(plan)
        a,ja=b.step(plan,start)
        self.assertFalse(start["holdings"])
        self.assertEqual(ja["holdings"],{"XLK":100.})
        self.assertEqual(a["cash"],0)
        next_,j=b.step(plan,a)
        self.assertEqual([x["side"] for x in j["fills"]],["sell","buy"])
        self.assertEqual(j["selected"],["XLE"])
        self.assertEqual(j["dividends"][0]["symbol"],"XLK")
        self.assertEqual(len(j["dividends"]),1)
        self.assertEqual(next_["dividend_receivable"],100.)
        self.assertAlmostEqual(next_["holdings"]["XLE"],125.)
        self.assertEqual(j["opening_nav"],1600.)
        self.assertAlmostEqual(next_["nav"],1350.)
        final,j2=b.step(plan,next_)
        self.assertFalse(j2["fills"])
        self.assertIsNone(j2["signal_date"])
        self.assertEqual(final["nav"],next_["nav"])
        self.assertEqual(snapshot,plan)
        with self.assertRaises(ValueError):
            b.step(plan,final)

    def test_bad_state_plan_and_malformed_signals_fail_closed(self):
        r,p=tiny()
        plan=b.prepare(r,p)
        st=b.initial(plan)
        for changed in (dict(st, cash=900.),dict(st,mode="forward_paper"),dict(st,plan_sha256="x")):
            with self.assertRaises(ValueError):
                b.step(plan,changed)
        changed=copy.deepcopy(plan)
        changed["bars"][r["start"]]["XLK"]["open"]=1
        with self.assertRaises(ValueError):
            b.step(changed,st)
        for field,val in (("signal_date",r["start"]),("selected",["XYZ"]),("selected",["XLK","XLK"])):
            broken=copy.deepcopy(p)
            broken["decisions"][0][field]=val
            with self.assertRaises(ValueError):
                b.prepare(r,broken)
        broken=copy.deepcopy(p)
        broken["data"]["XLK"][r["start"]]["dividend"]=float("nan")
        with self.assertRaises(ValueError):
            b.prepare(r,broken)

    def test_forward_is_separate_and_no_implicit_fill(self):
        r,p=tiny()
        plan=b.prepare(r,p)
        day=plan["days"][0]
        previous=plan["previous_day"]
        kwargs=dict(previous_day=previous,commission_bps=5,slippage_bps=5)
        forward=b.initial_forward(1000,strategy_id="P-1",previous_day=previous)
        with self.assertRaises(ValueError):
            b.step(plan,forward)
        with self.assertRaises(ValueError):
            b.apply_bar(b.initial(plan),day,plan["bars"][day],None,**kwargs)
        state,j=b.apply_bar(forward,day,plan["bars"][day],None,**kwargs)
        self.assertEqual((state["cash"],state["trade_count"],j["fills"]),(1000.,0,[]))
        with self.assertRaises(ValueError):
            b.apply_bar(state,day,plan["bars"][day],None,**kwargs)
        filled,j=b.apply_bar(forward,day,plan["bars"][day],plan["decisions"][day],**kwargs)
        self.assertAlmostEqual(filled["holdings"]["XLK"],1000/(10*1.0005*1.0005))
        self.assertEqual(j["signal_date"],previous)
        self.assertLess(filled["nav"],1000.)
        self.assertEqual(filled["mode"],"forward_paper")

    def test_closing_price_does_not_affect_opening_controls_or_selection(self):
        r,p=tiny()
        plan=b.prepare(r,p)
        s,j=b.step(plan,b.initial(plan))
        p["data"]["XLK"][r["start"]]["close"]*=4.
        changed=b.prepare(r,p)
        t,k=b.step(changed,b.initial(changed))
        self.assertEqual(s["holdings"],t["holdings"])
        self.assertEqual(j["fills"],k["fills"])
        for tag in ("opening_nav","opening_nav_after_cost","open_target_weights","turnover_pct"):
            self.assertEqual(j[tag],k[tag])
        self.assertNotEqual(j["nav"],k["nav"])

    def test_opening_risk_veto_keeps_previous_shares_and_marks_current_day(self):
        r,p=tiny()
        plan=b.prepare(r,p)
        s,_=b.step(plan,b.initial(plan))
        st,j=b.step(plan,s,skip_rebalance=True)
        self.assertEqual(st["cursor"],2)
        self.assertEqual((st["holdings"],st["trade_count"]),(s["holdings"],1))
        self.assertEqual(j["fills"],[])
        self.assertAlmostEqual(j["dividend_receivable"],100.)
        self.assertAlmostEqual(j["nav"],1600.)
        with self.assertRaises(ValueError):
            b.step(plan,s,skip_rebalance="false")


def _real_signals(r,pre):
    """Independent source-only reconstruction for the three installed acceptance studies."""
    from winter_agents import a1
    raw={}
    for s in b.SYMBOLS:
        chart=json.loads((a1.PRIVATE/"sector_price_cache"/(s+".json")).read_bytes())["chart"]["result"][0]
        quotes=chart["indicators"]["quote"][0]
        raw[s]={datetime.fromtimestamp(ts,timezone.utc).date().isoformat():
                {k:quotes[k][j] for k in ("open","high","low","close")}
                for j,ts in enumerate(chart["timestamp"])}
    common=sorted(set.intersection(*(set(v) for v in raw.values())))
    factor=r["factor_id"]
    out=[]
    for i,trade in enumerate(common):
        if not i or not r["start"]<=trade<=r["end"]:
            continue
        signal=common[i-1]
        if date.fromisoformat(signal).isocalendar()[:2]==date.fromisoformat(trade).isocalendar()[:2]:
            continue
        scores={}
        for s,v in raw.items():
            bar=v[signal]
            if factor=="academic_high52w":
                scores[s]=bar["close"]/(max(v[d]["close"] for d in common[i-252:i])+1e-12)
            elif factor=="qlib158_roc20":
                scores[s]=v[common[i-21]]["close"]/(bar["close"]+1e-12)
            else:
                scores[s]=(bar["close"]-bar["open"])/(bar["high"]-bar["low"]+0.001+1e-12)
        if factor=="academic_high52w":
            avg,std=statistics.mean(scores.values()),statistics.stdev(scores.values())
            scores={s:(v-avg)/std for s,v in scores.items()}
        sign=-1 if r["direction"]=="strongest" else 1
        ranked=sorted(scores,key=lambda s:(sign*scores[s],s))
        out.append(dict(trade_date=trade,signal_date=signal,selected=ranked[:r["strategy"]["top_k"]],
                        ranking=[dict(symbol=s,score=scores[s]) for s in ranked]))
    return out


class InstalledReports(unittest.TestCase):
    def test_three_archived_cashbooks_match_qlib(self):
        from winter_agents import vibe_reports,vibe_review
        examples={"academic_high52w":"VF-ab9af83f","qlib158_roc20":"VF-5541963d","alpha101_101":"VF-13e72b42"}
        records={x["factor_id"]:x["id"] for x in vibe_reports.history() if x["factor_id"] in examples
                 and x["id"].startswith(examples[x["factor_id"]])}
        if len(records)!=len(examples):
            self.skipTest("Local acceptance archives are not installed")
        for f,key in records.items():
            with self.subTest(factor=f):
                r=vibe_reports.load(key)
                pre=vibe_review.prepared_book(r)
                pre["decisions"]=_real_signals(r,pre)
                state_plan=b.prepare(r,pre)
                state=b.initial(state_plan)
                fills,dividends=[],[]
                for expected in r["factor"]["nav"]:
                    state,j=b.step(state_plan,state)
                    self.assertEqual(j["date"],expected["date"])
                    for k in ("nav","cash","dividend_receivable","drawdown_pct"):
                        self.assertAlmostEqual(j[k],expected[k],places=6)
                    fills.extend(j["fills"])
                    dividends.extend(j["dividends"])
                ref=r["factor"]
                for actual,original in ((fills,ref["fills"]),(dividends,ref["dividends"])):
                    self.assertEqual(len(actual),len(original))
                    for x,y in zip(actual,original,strict=True):
                        for k,val in y.items():
                            if type(val) in (float,int):
                                self.assertAlmostEqual(x[k],val,places=6)
                            else:
                                self.assertEqual(x[k],val)
                self.assertAlmostEqual(state["max_drawdown_pct"],ref["metrics"]["max_drawdown_pct"],places=7)
                self.assertAlmostEqual(state["nav"],ref["metrics"]["ending_nav"],places=6)
                self.assertEqual(state["trade_count"],ref["metrics"]["trade_count"])
