import math
from copy import deepcopy
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock
from winter_agents import blend_backtest as b

D="2026-11-27"; P="2026-11-25"
def daybars():
    rows={s:{D:{}} for s in b.SYMBOLS}
    for s in b.SYMBOLS:
        for m in range(570,780,5):
            op=80 if m==570 else 110 if m==775 else 100
            cl=120 if m==775 else 95 if m==620 else op
            rows[s][D][b._hm(m)]=dict(open=op,close=cl,low=min(op,cl),high=max(op,cl),volume=100)
    return rows,dict(session_last={D:"13:00"}),[D],[dict(trade_date=D,signal_date=P,selected=list(b.SYMBOLS[:3]))]

class BlendTests(unittest.TestCase):
    def test_direction_average_ties_and_weights(self):
        symbols=b.SYMBOLS
        a={s:float(i) for i,s in enumerate(symbols)}
        a[symbols[-2]]=a[symbols[-1]]
        z={s:-i for i,s in enumerate(symbols)}
        factors=[dict(id='a',weight_pct=60,direction='strongest'),dict(id='b',weight_pct=40,direction='weakest')]
        rows,selected=b._combine(factors,{'a':{P:a},'b':{P:z}},P,2)
        self.assertEqual(selected,[symbols[-1],symbols[-2]])
        self.assertAlmostEqual(rows[0]['components']['a']['directed_rank'],.95)
        self.assertAlmostEqual(rows[0]['score'],.95*.6+.4)
        a[symbols[0]]=math.nan
        with self.assertRaisesRegex(ValueError,"Missing factor scores"):b._combine(factors,{'a':{P:a},'b':{P:z}},P,2)

    def test_regular_halfday_prior_close_and_round_trip_both_costs(self):
        bars,source,days,sigs=daybars()
        b._intraday_calendar(bars,source,days)
        for rate in (5,10):
            book=b._day_book(bars,source,days,sigs,'open_plus_5m','close_minus_5m',rate)
            cost=rate/10000
            expected=100000*(110/100)*((1-cost)/(1+cost))**2
            self.assertAlmostEqual(book['metrics']['ending_nav'],expected)
            self.assertEqual(book['metrics']['trade_count'],6)
            self.assertEqual([x['time'] for x in book['fills']],['09:35']*3+['12:55']*3)
            self.assertEqual(book['nav'][0]['cash'],book['nav'][0]['nav'])
            self.assertEqual(book['nav'][0]['holdings'],{})
            self.assertEqual(book['holdings'],{})
            self.assertTrue(all(x["signal_date"]==P for x in book["fills"]))
            self.assertEqual(book['metrics']['eod_max_drawdown_pct'],0)
            self.assertGreater(book['metrics']['max_drawdown_pct'],5)
            self.assertTrue(all(x['price_field']=='open' for x in book['fills']))
        book=b._day_book(bars,source,days,sigs,'session_open','session_close',5)
        self.assertEqual(set((x['time'],x['price_field'],x['reference_price']) for x in book['fills']),
                         {('09:30','open',80),('13:00','close',120)})

    def test_mathematically_equal_blends_break_ties_by_ticker(self):
        # With binary-only weights the (4,1) pair can be 0.279999..., while (0,7) is 0.28.
        a=dict(zip(b.SYMBOLS,[4,0,1,2,3,5,6,7,8,9,10],strict=True))
        z=dict(zip(b.SYMBOLS,[1,7,0,2,3,4,5,6,8,9,10],strict=True))
        fs=[dict(id='a',direction='strongest',weight_pct=60.),dict(id='z',direction='strongest',weight_pct=40.)]
        ranks,_=b._combine(fs,{'a':{P:a},'z':{P:z}},P,3)
        tied=[r['symbol'] for r in ranks if r['score']==.28]
        self.assertEqual(tied,sorted(tied))
        self.assertTrue(set(b.SYMBOLS[:2])<=set(tied))

    def test_untraded_bar_and_missing_grid_fail_closed(self):
        bars,s,days,r=daybars()
        bars[b.SYMBOLS[0]][D]['09:35']['volume']=0
        with self.assertRaisesRegex(ValueError,"No observed volume"):b._day_book(bars,s,days,r,'open_plus_5m','close_minus_5m',5)
        bars[b.SYMBOLS[-1]][D].pop('09:40')
        with self.assertRaisesRegex(ValueError,"Missing regular session bar"):b._intraday_calendar(bars,s,days)

    def test_trade_day_values_do_not_enter_rank_or_previous_close_composite(self):
        from datetime import date,timedelta
        dates=[str(date(2026,1,1)+timedelta(days=i)) for i in range(26)]
        sig,trade=dates[-2:]
        raw={'a':{sig:{s:i for i,s in enumerate(b.SYMBOLS)}}}
        factors=[dict(id='a',direction='strongest',weight_pct=100.)]
        rows={s:{d:{'close':100+i*(j+1)} for j,d in enumerate(dates)} for i,s in enumerate(b.SYMBOLS)}
        orig=b._group(factors,raw,rows,dates,[(sig,trade)],3)
        for s in b.SYMBOLS:rows[s][trade]['close']=1e9;raw['a'][trade]={s:100 for s in b.SYMBOLS}
        self.assertEqual(orig,b._group(factors,raw,rows,dates,[(sig,trade)],3))

    def test_first_allocation_then_regular_schedule_uses_same_dates(self):
        from winter_agents import sector_history_archive as daily
        bars,_=daily.load_verified();dates=sorted(bars[b.SYMBOLS[0]])
        for freq in ('daily','weekly','monthly'):
            plans=b._calendar_plan(dates,'rotation',freq)
            self.assertEqual(len(plans),6)
            self.assertEqual(plans[0][3][0],'2020-01-06')
            self.assertEqual(plans[0][4][0],('2020-01-03','2020-01-06'))
            self.assertTrue(all(b._due(prev,day,freq) for prev,day in plans[0][4][1:]))
        self.assertEqual(len(b._calendar_plan(dates,'day_trade','daily')[0][3]),20)

    def test_requires_confirmation_before_loading_prices(self):
        from winter_agents import factor_idea_drafts as draft
        with patch.object(draft,"require_confirmed",side_effect=ValueError("confirmation required"),create=True),patch.object(b,"_inputs") as market,patch.object(b,"_save") as write:
            with self.assertRaisesRegex(ValueError,"confirmation required"):b.run('FD-test')
        market.assert_not_called();write.assert_not_called()

    def test_qlib_daily_and_monthly_worker_with_nondefault_basket(self):
        # Pure developer fixture in isolated Qlib process. No draft, account or report writes.
        dates=['2026-10-28','2026-10-29','2026-10-30','2026-11-02','2026-11-03']
        bars={s:{dt:dict(date=dt,open=100+i,close=101+i,volume=10000,dividend=0.) for i,dt in enumerate(dates)} for s in b.SYMBOLS}
        for freq,count in [('daily',4),('monthly',2)]:
            pairs=[(prev,dt) for i,(prev,dt) in enumerate(zip(dates,dates[1:])) if not i or b._due(prev,dt,freq)]
            self.assertEqual(len(pairs),count)
            rows=[dict(signal_date=prev,trade_date=dt,selected=list(b.SYMBOLS[i:i+5])) for i,(prev,dt) in enumerate(pairs)]
            payload=dict(bars=bars,start=dates[1],end=dates[-1],frequency=freq,top_k=5,schedules=dict(blend=rows,momentum=rows))
            result=b.run_worker(Path(b.__file__).with_name('blend_rotation_worker.py'),payload,isolated=True)
            for c in ('base','double'):
                books=result['scenarios'][c]['books']
                self.assertEqual(books['blend']['metrics']['rebalance_count'],count)
                self.assertEqual(books['momentum'],books['blend'])
                self.assertEqual(books['equal']['metrics']['rebalance_count'],1)
                self.assertEqual(len(books['blend']['nav']),4)
                self.assertEqual(books['blend']['rebalances'][0]['selected'],list(b.SYMBOLS[:5]))

    def test_source_changed_no_publication(self):
        with patch.object(b.daily_archive,"load_verified",return_value=({},{"sha256":"later"})):
            with self.assertRaisesRegex(ValueError,"Source digest differs"):b._inputs(dict(mode='rotation',sources={"daily":"old"}))

    def test_read_idempotency_and_failure_on_corrupted_report(self):
        with TemporaryDirectory() as td,patch.object(b,'_db',return_value=Path(td)/'test.db'):
            base=dict(version=b.VERSION,research_only=True,draft_id='FD-fixture',confirmation_id='DC-fixture',spec=dict(mode='day_trade'),source={'daily':'x'},periods=[dict(start=D,end=D)])
            s=b._save(base);self.assertEqual(s,b._save(base));self.assertEqual(b.history(),[s])
            self.assertEqual(b.load(s['id'])['draft_id'],base['draft_id'])
            with closing(sqlite3.connect(b._db())) as c,c:c.execute("UPDATE results SET evidence=?",(b'broken',))
            with self.assertRaisesRegex(ValueError,"Corrupt historical"):b.load(s['id'])
