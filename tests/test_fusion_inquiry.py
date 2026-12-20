"""No live data, subprocess, network or reserved sample is required for these method tests."""
from __future__ import annotations
import os,json,sqlite3,unittest,tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
import pandas as pd
from winter_agents.alpha_lab import protocol
from winter_agents.fusion_research import (diagnostic as dg,learning_memory as lm,method_trial as mt,
    execution_lab as ex,guarded,goals_lab as goals,retest,crosswalk,wide_retest as wr,notebook,
    research_design as rd,laboratory as lab,schedule_probe as schedule,probe_core as core)
from winter_agents.strategy_rsi import sources

GROUP=('price','quality')
def block(i):
    day=str(2010+i)
    cash={}
    for k in mt.menu(GROUP):
        lift=.02 if k.startswith('quality/') else 0.
        if k.endswith('turnover'):lift+=.004
        cash[k]=dict(net=.005+lift,double=lift-.002,fee=.002,exposure=.25,turnover=2.,drawdown=.09-lift)
    return dict(begin=day+'-01-03',end=day+'-12-21',cash=cash,
       signals={'price':mt.summarize_signal([0.]*7),'quality':mt.summarize_signal([.0005]*7)})
def grade(delta=.002,usable=True,cost=.02):
    q=dict(pairs=24,average_delta=delta)
    cash=dict(performance_usable=usable,net=-.01 if usable else None,gross=-.01+cost if usable else None,
               first_gap=None if usable else '2019-04-01')
    checks=dict(confidence=True,cross_years=True,admissible=True,neutral=True,alternative=True,
                  concentration=True,gross_dd=True,parity=True,stress=False)
    return dg.axes(q,cash,dict(deleted_best=delta),{},checks)
class Separation(unittest.TestCase):
    def test_gain_does_not_disappear_on_negative_cash(self):
        r=grade()
        self.assertIn('gain',r['kept'])
        self.assertIn('losing',r['failed'])
        self.assertIn('rank_to_cash',r['unresolved'])
        self.assertIn('fee_flip',r['failed'])
        self.assertEqual(r['tier'],'L2')
        self.assertFalse(r['independent'])
    def test_unknown_is_not_a_loss(self):
        r=grade(usable=False)
        self.assertEqual(r['account'],'unknown')
        self.assertIn('settlement',r['unresolved'])
        self.assertNotIn('losing',r['flags'])
    def test_negative_and_fee_drag_are_different(self):
        self.assertIn('underwater',grade(cost=.001)['flags'])
        self.assertEqual(grade(delta=-.001)['tier'],'L1')
    def test_exit_conservation(self):
        x=dg.attribution([dict(reason='stop',origin='A',profit=-5,holding_days=2,paid=20),
                          dict(reason='stop',origin='B',profit=3,holding_days=6,paid=20)])
        self.assertEqual(x['net_closed'],-2)
        self.assertEqual(x['exits']['stop']['weighted_days'],4)
    def test_cost_only_comparison_is_not_counted_twice(self):
        a=dict(complete=True,first='a',last='c',net=.1,drawdown=.08,fee=.03,exposure=.2,turnover=2.)
        self.assertAlmostEqual(ex.diff(a,dict(a,net=.04))['net'],.06)
        for fault in (dict(complete=False),dict(first='b'),dict(last='z')):
            self.assertIsNone(ex.diff(dict(a,**fault),a)['net'])
    def test_stress_hold_never_reopens_unknown(self):
        for k in ex.VARIANTS:
            cap,buy,_=ex.bracket(k,{'regime':'unknown'},dict(valid=True,drawdown=0.),{},
                dict(nav=100.,step=0,net=0.),{})
            self.assertEqual((cap,buy),(0.,False))
    def test_stress_retains_old_names_only(self):
        cap,buy,reason=ex.bracket('stress_hold',{'regime':'down_stress'},dict(valid=True,drawdown=0.),
             {'A':.1},dict(nav=100.,step=0,net=0.),{})
        self.assertEqual((cap,buy,reason),(.25,False,'stress_no_add'))
    def test_unknown_rules_blocked(self):
        with self.assertRaises(ValueError):ex.check_rule('sell_short')
        self.assertEqual(core.LIMITS['usd'],0)
        self.assertFalse(core.LIMITS['network'] or core.LIMITS['independent'] or core.LIMITS['order'])
    def test_matched_offsets_only(self):
        base=dict(complete=True,first='a',last='b',net=.1,drawdown=.1,fee=.01,exposure=.3,turnover=1.)
        r=schedule.compare([(dict(base,net=.15),base),(dict(base,net=None,complete=False),base)])
        self.assertEqual((r['complete'],r['wins']),(1,1))
        self.assertAlmostEqual(r['mean'],.05)
        self.assertFalse(schedule.success(r))

class TestGoals(unittest.TestCase):
    def test_midranks_do_not_use_tomorrow(self):
        a=np.array([1.,2.,3.,4.,2.,1.])
        b=goals.midrank(a,3)
        a[3:]=np.nan
        np.testing.assert_array_equal(goals.midrank(a,3)[:3],b[:3])
        self.assertTrue(np.isnan(goals.midrank(a,3)[3:]).all())
    def test_blend_constituent_missing(self):
        y=goals.blend(np.array([1.,2.,3.]),np.array([3.,2.,np.nan]),3)
        self.assertTrue(np.isnan(y[-1]))
        self.assertAlmostEqual(y[0],0.)
        self.assertAlmostEqual(y[1],0.)
    def test_rank_has_no_future_or_singleton(self):
        f=pd.DataFrame(dict(day=[1,1,1,1,2,2],formula=[1.,1.,1.,-1.,1.,1.],eligible=[True]*6))
        target=pd.DataFrame(dict(target=[.01,.03,.03,.51,.33,None],label_end=pd.to_datetime(['2020-01-05']*4+['2020-01-06',None])))
        q=retest.relative_label(target,f)
        self.assertEqual(int(q.target.count()),3)
        self.assertAlmostEqual(q.target.sum(),0.)
        self.assertTrue(q.label_end.iloc[3:].isna().all())
        target.loc[1,'label_end']=pd.Timestamp('2020-01-10')
        with self.assertRaises(ValueError):retest.relative_label(target,f)
    def test_up_probability_preserves_nulls(self):
        frame=pd.DataFrame(dict(target=[.01,-.01,None],label_end=pd.to_datetime(['2020-01-05','2020-01-05',None])))
        out=goals.target(frame,frame,'probability')
        self.assertEqual(list(out.target[:2]),[1.,0.])
        self.assertTrue(pd.isna(out.target.iloc[2]))
        with self.assertRaises(ValueError):goals.target(frame,frame,'next_trade')
    def test_invalid_horizon(self):
        for h in (0,-1,True,500):
            with self.assertRaises(ValueError):goals.horizon(None,h)
    def test_permutation(self):
        data={'day1':{'A':.1,'B':.4,'C':-.3}}
        shuffle=crosswalk.permute(data,1)
        self.assertEqual(shuffle,crosswalk.permute(data,1))
        self.assertEqual(sorted(shuffle['day1'].values()),[-.3,.1,.4])
        self.assertEqual(data['day1']['A'],.1)
    def test_future_vol_does_not_repair_past(self):
        raw=np.random.default_rng(4).normal(size=171)*.01
        earlier=wr.regimes(raw)
        raw[146:]=-.2
        self.assertEqual(earlier[:146],wr.regimes(raw)[:146])
        self.assertEqual(earlier[:82],['unknown']*82)
class Methods(unittest.TestCase):
    def test_tied_result_not_winner(self):
        p=block(0)
        values=mt.choose([p],GROUP,block(1)['begin'])
        self.assertEqual(values['selected']['A'],'quality/base')
        self.assertEqual(values['selected']['fixed'],'price/base')
        self.assertEqual(values['selected']['C'],'quality/turnover')
    def test_overlap_guard(self):
        with self.assertRaises(ValueError):mt.choose([block(0)],GROUP,block(0)['end'])
        with self.assertRaises(ValueError):mt.choose([block(1),block(0)],GROUP,block(2)['begin'])
    def test_corrupt_precommit(self):
        rows=[block(0)]
        future=block(1)
        plan=mt.choose(rows,GROUP,future['begin'])
        report=dict(plan=plan,signature=protocol.digest(plan))
        mt.observe(report,future,rows)
        plan['selected']['fixed']='price/equal'
        with self.assertRaises(ValueError):mt.observe(report,future,rows)
    def test_no_future_outcome_read(self):
        old=[block(0)]
        future=block(1)
        before=guarded.choose(old,GROUP,future['begin'],'policy')
        future['cash']['quality/age10']['net']=.8
        self.assertEqual(before,guarded.choose(old,GROUP,future['begin'],'policy'))
        self.assertEqual(before['revised'],'price/base')
    def test_switch_needs_a_matched_component(self):
        past=[block(i) for i in range(4)]
        self.assertEqual(guarded.choose(past,GROUP,block(5)['begin'],'policy')['revised'],'quality/turnover')
        past[-1]['cash']['quality/base']['net']=None
        r=guarded.check(past,'quality/base','price/base',2)
        self.assertFalse(r['accept'])
        self.assertEqual(r['reason'],'gap')
    def test_missing_cannot_prove_progress(self):
        rows=[block(0)]
        trials=[]
        for i in (1,2):
            future=block(i)
            plan=guarded.choose(rows,GROUP,future['begin'],'policy')
            future['cash'][plan['revised']]['net']=None
            trials.append(guarded.outcome(plan,future))
            rows.append(future)
        self.assertFalse(any(z['support'] for z in guarded.grade(trials).values()))
    def test_exact_comparison(self):
        self.assertAlmostEqual(mt.sign_flip([.1,.1,.1]),.25)
        self.assertEqual(mt.sign_flip([0.,0.]),1.)
        self.assertIsNone(mt.sign_flip([]))
    def test_factorial_identity(self):
        x=block(0)
        row={'begin':x['begin'],'actions':{'C':dict(pair='quality/turnover',net=x['cash']['quality/turnover']['net']),
            'fixed':dict(net=x['cash']['price/base']['net'])}}
        m=lm.isolate([x],[row])['means']
        self.assertAlmostEqual(m['model']+m['policy'],m['observed'])
        self.assertAlmostEqual(m['model'],.02)
    def test_proposals_stopped_at_limit(self):
        with patch.object(rd,'proposals',return_value=[dict(available=True,key='other')]):
            self.assertIsNone(rd.choose({}, {},[{}]*rd.OPERATING['max_probes'])[0])

class Persistent(unittest.TestCase):
    def setUp(self):
        space=tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        root=Path(space.name).resolve()/'sandbox'
        for mocker in (patch.object(sources,'root',return_value=root),
                patch.dict(os.environ,{'WINTER_ISOLATED_TEST':'1','WINTER_TEST_ROOT':str(root.parent)})):
            mocker.start()
            self.addCleanup(mocker.stop)
    def test_immutable_observations(self):
        q=dict(design=dict(family='test'),question='合成測試')
        q['key']=protocol.digest(q['design'])
        d=dict(id='a',signature='s1',campaign='f',iteration=0,history=[],next=q,memory=[],snapshot=dict(limit=1))
        record=dict(id='b',signature='s2',decision='a',decision_signature='s1',campaign='f',iteration=0,lesson={'short':'實驗'},plan=q,findings=[])
        with patch.object(dg,'verified'):
            notebook.post_decision(d)
            notebook.post_decision(d)
            self.assertEqual(notebook.inspect()['pending']['proof'],'a')
            with self.assertRaises(ValueError):notebook.post_outcome(dict(record,decision_signature='forged'))
            notebook.post_outcome(record)
            notebook.post_outcome(record)
            self.assertIsNone(notebook.inspect()['pending'])
            self.assertEqual(len(notebook.inspect()['completed']),1)
            with self.assertRaises(ValueError):notebook.post_outcome(dict(record,lesson={'fake':True}))
            with self.assertRaises(ValueError):notebook.post_decision(dict(d,signature='changed'))
    def test_signed_memory(self):
        items=[]
        lm.put(items,'open',dict(id='d',signature='z'),'quality','legacy','test','check','signal')
        db=sqlite3.connect(':memory:')
        with db:
            db.executescript(notebook.SCHEMA)
            notebook.add_claims(db,'x',0,items)
            notebook.add_claims(db,'x',1,items)
            self.assertEqual(db.execute('SELECT count(*) FROM cr_fusion_lessons').fetchone()[0],1)
            items[0]['observation']='changed'
            with self.assertRaises(ValueError):notebook.add_claims(db,'x',2,items)
        db.close()
    def test_cannot_elevate(self):
        with self.assertRaises(ValueError):lm.put([],'keep',{},'m','a','b','c','signal',level='L4')
        with self.assertRaises(ValueError):lab.can_launch({},'a')
        with self.assertRaises(ValueError):dg.verified(dict(state='completed',research_only=False))
    def test_stop_scope(self):
        with patch.object(lab,'busy',return_value=dict(id='active',kind='fusion_probe',campaign='one')),patch.object(lab.registry,'stop') as stop:
            with self.assertRaises(ValueError):lab.stop('other','one')
            with self.assertRaises(ValueError):lab.stop('active','two')
            stop.assert_not_called()
            lab.stop('active','one')
            stop.assert_called_once_with(expected='active')
    def test_old_result_preserved(self):
        from winter_agents.fusion_research import standing
        old={'classification':'no_prediction','qualified':False}
        new=standing.project_lesson(old,grade())
        self.assertEqual(old['classification'],new['classification'])
        self.assertEqual(new['planning_cue'],'insufficient')
        history=[dict(registered='r',lesson=old)]
        view=standing.contextualize(history,{'r':['gain']})
        self.assertEqual(view[0]['lesson']['classification'],'insufficient')
        self.assertEqual(history[0]['lesson']['classification'],'no_prediction')
        self.assertFalse(view[0]['lesson']['qualified'])
    def test_method_priority_changes_from_failures(self):
        from winter_agents.fusion_research import standing
        old={'classification':'no_prediction','qualified':False}
        self.assertEqual(standing.project_lesson(old,grade(usable=False))['planning_cue'],'data_gap')
        self.assertEqual(standing.project_lesson(old,grade(delta=-.02,cost=0))['planning_cue'],'no_prediction')
    def test_bad_cue_cannot_enter(self):
        from winter_agents.fusion_research import standing
        with self.assertRaises(ValueError):standing.contextualize([dict(lesson={'planning_cue':'buy'})],{})
    def test_missing_decision_journal_is_empty(self):
        self.assertIsNone(notebook.inspect())
        notebook.initialize()
        self.assertIsNone(notebook.inspect())
