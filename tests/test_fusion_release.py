"""Small, offline adversarial clocks and transaction checks. No local market files."""
import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import os
import numpy as np
import pandas as pd
from winter_agents.fusion_research import (availability as av, targets, comparison, boundary,decisions,
                                         event_policy,reconcile,models,balanced,learning,bridge)
from winter_agents.alpha_lab.phase10.ten_exec_cost import Liquidity
from winter_agents.phase11 import portfolio_risk as risk

class Release(unittest.TestCase):
    def test_not_same_day_or_stale(self):
        obs=np.array(['2021-01-01','2021-01-04'],dtype='datetime64[D]')
        days=np.array(['2021-01-01','2021-01-04','2021-01-05','2021-01-15'],dtype='datetime64[D]')
        got=av.carry(days,obs+1,obs,[12,15],5)
        np.testing.assert_allclose(got,[np.nan,12.,15.,np.nan],equal_nan=True)

    def test_duplicate_releases_are_unknown(self):
        d=np.array(['2020-05-01','2020-05-01'],dtype='datetime64[D]')
        self.assertTrue(np.isnan(av.carry(d+1,d,d,[1,2],4)).all())

    def test_release_clock_after_later_time_and_reject_revisions(self):
        raw=pd.DataFrame(dict(day=['2021-01-02']*4,source_asof_utc=['2021-01-05T02:00:00Z']*4,
             period=['2020-12-31']*3+['2021-03-31'],period_after_asof=[False,False,True,False],
             subsequent_update=[False,True,False,False]))
        out=av.ready_dates('macro',raw)
        self.assertEqual(str(out[0]),'2021-01-06')
        self.assertTrue(np.isnat(out[1:]).all())

    def test_future_mutation_cannot_change_earlier_values(self):
        days=np.arange('2023-05-01','2023-05-08',dtype='datetime64[D]')
        new=np.array([1.,2.,3.])
        release=days[[1,4,6]]
        x=av.carry(days,release,release-1,new,6)
        new[-1]=1000.
        y=av.carry(days,release,release-1,new,6)
        np.testing.assert_array_equal(x[:-1],y[:-1])
        self.assertNotEqual(x[-1],y[-1])

    def test_expired_report_does_not_fill_later_date(self):
        d=np.arange('2023-05-01','2023-05-08',dtype='datetime64[D]')
        result=av.carry(d,d[1:2],d[1:2],[4],12,d[3:4])
        self.assertTrue(np.isnan(result[4:]).all())
        self.assertEqual(result[3],4.)

    def test_no_unknown_inputs_or_premature_release(self):
        for f in ('f_earnings_e','f_macro_cpi','f_rates_10','f_industry_x','f_future','target','f_cost_fake'):
            with self.assertRaises(ValueError):av.authorize([f],[],[f] if f!='f_cost_fake' else [],exploratory=False)
        av.authorize(['f_rates_10'],[],['f_rates_10'],exploratory=True)
        with self.assertRaises(ValueError):av.authorize(['f_ret','f_ret'],['f_ret'],[],exploratory=False)

    def test_authorised_statement_never_backfills(self):
        self.assertTrue(all(not event_policy.veto(n['notice'],n['symbol']) for n in event_policy.NOTICES))
        self.assertFalse(event_policy.veto('2021-05-17','DISCK'))
        self.assertTrue(event_policy.veto('2021-05-18','DISCK'))
        self.assertFalse(event_policy.veto('2025-03-07','WBAA'))

    def test_test_interpreter_refuses_live_bridge(self):
        with patch.object(bridge,'db_file',return_value=None),patch.dict(os.environ,WINTER_ISOLATED_TEST='1'):
            with self.assertRaises(ValueError):bridge.fetch('primary',[])
    def test_invalid_universe_refused_before_open(self):
        with self.assertRaises(ValueError):boundary.baseline('held_out')

class Accounting(unittest.TestCase):
    def test_cost_matches_cash_fills_and_never_trades_missing(self):
        a=pd.DataFrame(dict(close=np.ones(32)*102.,_quote=np.ones(32)*102.,volume=np.ones(32)*1.e5,
                           high=np.ones(32)*104.,low=np.ones(32)*101.))
        q=Liquidity(a,list(range(32)))
        first=(8.1e6,.033,13.)
        last=(25.e6,.018,19.)
        for scenario,friction,liquidity in [('base',1.,1.),('double',2.,1.),('thin',1.,.25)]:
            one=q.settle(scenario,100.,targets.SIZE,0.,first,0.)
            two=q.settle(scenario,120.,0.,one['filled'],last,0.)
            y,hold,gross,shares,ok=targets.legs(100.,120.,first,last,q.rates,friction=friction,liquidity=liquidity)
            self.assertTrue(ok)
            self.assertAlmostEqual(shares,one['filled'])
            self.assertAlmostEqual(y,(20.*shares-sum(one['fees'].values())-sum(two['fees'].values()))/targets.SIZE)
            self.assertGreater(hold,y)
        self.assertFalse(targets.legs(100.,120.,first,(10.,.01,12.),q.rates)[4])
        self.assertFalse(targets.legs(np.nan,120.,first,last,q.rates)[4])

    def test_equal_aggregate_risk_budget(self):
        left=np.arange(0,4);right=np.arange(4,8)
        v=np.array([.1,.1,.2,.1,.5,.7,1.,1.])
        beta=np.array([-1.,-2.,-3.,.9,2.,1.,1.,.2])
        w=comparison.match_budget(left,right,v,beta)
        for idx in (left,right):
            self.assertLessEqual(float(w*v[idx].sum()),risk.VOL_LIMIT+1.e-12)
            self.assertLessEqual(float(w*np.abs(beta[idx]).sum()),risk.BETA_LIMIT+1.e-12)
        self.assertEqual(4*w,len(right)*w)

    def test_rank_comparison_removes_sector_and_beta(self):
        g=np.array(['A','B']*9)
        z=np.where(g=='A',1.,2.)
        ic,partial,n=comparison.ranks(z,z,np.arange(18),g)
        self.assertAlmostEqual(ic,1.)
        self.assertIsNone(partial)
        self.assertEqual(n,18)
    def test_lottery_and_confidence_are_reproducible(self):
        mask=np.ones(30,bool)
        mask[0]=False
        chosen=balanced.choose([],5,mask,None,'2022-03-04')
        self.assertNotIn(0,chosen)
        np.testing.assert_equal(chosen,balanced.choose([],5,mask,None,'2022-03-04'))
        self.assertEqual(comparison.interval(list(range(12))),comparison.interval(list(range(12))))
        self.assertIsNone(comparison.interval([.1,.3]))
    def test_no_count_after_first_gap(self):
        z=dict(valid=True,held=False,reason='unknown_market',regime='unknown',rebalance=True,buy_fills=0,
                 target=0,gross=0,net=0,repaired='up_calm')
        original={1:z,2:z}
        new={1:dict(z,target=.3),2:dict(z,valid=False,held=True,buy_fills=2)}
        rows,details=reconcile.compare(original,new)
        self.assertEqual(details['returned_to_hold'],0)
        self.assertEqual(details['eligible_decisions'],1)
        self.assertEqual(details['next_day_filled'],0)
        self.assertIsNone(rows[1]['held'])
        self.assertIsNone(rows[0]['buy_fills_next'])
    def test_positive_hold_not_confused_with_new_buy(self):
        ranks,weight,own,fresh=decisions.forecast({'weights':{'A':.06}}, {'A':-.1,'B':.002}, {'A':.02},{'B':.003})
        self.assertEqual(weight['A'],.5)
        self.assertAlmostEqual(ranks['B'],.001)
        self.assertNotIn('A',fresh)
        self.assertIn('A',own)
    def test_model_does_not_retain_failure(self):
        self.assertEqual(models.catalog_stats({'state':'insufficient'},{}),'資料不足')
    def test_future_method_observation_is_not_shared(self):
        d=[dict(screen=[{'method':'Y','pass':False,'status':'cost','utility':2.}],audit={'net':.7},test_until='tomorrow')]
        self.assertEqual(learning.project(d),[{'screen':[{'method':'Y','pass':False,'status':'cost'}]}])
        self.assertNotIn('tomorrow',str(learning.project(d)))
        self.assertEqual(learning.propose('2023-H1',learning.project(d),False),learning.propose('2023-H1',[],True))
