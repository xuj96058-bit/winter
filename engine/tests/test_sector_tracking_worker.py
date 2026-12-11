"""Public tracking refreshes, bounded worker budgets and actual evidence transitions."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from early_winter.sector_conditions import evaluate_conditions,condition_history
from early_winter.sector_opportunities import OpportunityStore
from early_winter.sector_service import (bounded_worker_budget,tracked_instrument_symbols,
    refresh_tracked_fundamentals,price_metric_evidence,_tracking_metric_catalog,
    run_public_chat_tracking_check,dispatch_investment_inbox,_chat_review_evidence,
    tracked_instrument_catalog,refresh_tracked_news,_public_market_source,run_all_tracking_check)
from early_winter.workbench.research_api import BudgetExceeded
from test_sector_conditions import case,condition,observation,freeze
from test_sector_opportunities import source


def instrument(symbol,kind='stock',unit='USD'):
    return dict(symbol=symbol,asset_type=kind,quote_unit=unit,
        sector='multi_asset' if kind in {'index','future'} else 'information_technology',
        scope={'stock':'company','etf':'theme','index':'index','future':'future'}[kind],
        name=symbol,theme='test',exposure_description='Test instrument',currency='USD',
        source_url='https://finance.yahoo.com/quote/'+symbol.replace('^','%5E'),
        verified_at='2022-01-01T00:00:00Z',available_at='2022-01-01T00:00:00Z')


def public_source(ident='F1',stamp='2022-03-03T00:00:00Z',semantic='same'):
    return dict(id=ident,title='Dated public vendor snapshot',text='NVDA forward PE is 30.',
        url='https://finance.yahoo.com/quote/NVDA/',published_at=stamp,available_at=stamp,
        retrieved_at=stamp,kind='estimates',scope='company',entities=['NVDA'],
        provenance_status='market_data',provenance={'provider':'Yahoo Finance via MCP',
            'semantic_data_sha256':semantic})


class TrackingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.store=OpportunityStore(self.folder/'ledger.db');self.addCleanup(self.store.close)

    def test_multiasset_symbols_are_public_exact_and_historical_refresh_does_not_fetch(self):
        freeze(self.store,case(proxy='^GSPC',conditions=[condition(subject='CL=F'),condition(id='secret',subject='My private investment notes')],origin={'kind':'agent_chat'}))
        self.assertEqual(tracked_instrument_symbols(self.store,as_of='2022-03-02T00:00:00Z',chat_only=True),['CL=F','^GSPC'])
        result=refresh_tracked_fundamentals(self.store,as_of='2022-03-02T00:00:00Z',fetcher=lambda *a,**k:self.fail('Historical fetch'))
        self.assertEqual(result['status'],'disabled_historical')

    def test_fundamental_batch_rotation_bounds_etfs_and_does_not_starve_assets(self):
        symbols=['AAA','BBB','CCC','DDD','NVDA','^GSPC','CL=F','GC=F']
        catalog=[instrument(s,'etf' if i<4 else 'stock' if i==4 else 'index' if i==5 else 'future') for i,s in enumerate(symbols)]
        calls=[]
        def fetcher(selected,**kwargs):
            calls.append(selected)
            self.assertLessEqual(len(selected),6)
            self.assertLessEqual(len(set(selected)&set(symbols[:4])),3)
            return {'status':'ok','sources':[],'observations':[],'metric_catalog':[]}
        first=refresh_tracked_fundamentals(self.store,symbols=symbols,cache_dir=self.folder/'cache',catalog=catalog,fetcher=fetcher)
        second=refresh_tracked_fundamentals(self.store,symbols=symbols,cache_dir=self.folder/'cache',catalog=catalog,fetcher=fetcher)
        self.assertEqual(set(calls[0])|set(calls[1]),set(symbols))
        self.assertTrue(first['deferred_symbols'])
        self.assertNotEqual(first['requested_symbols'],second['requested_symbols'])

    def test_price_returns_and_index_units_survive_worker_and_missing_values_stay_absent(self):
        pricing={'^GSPC':dict(id='P-index',proxy='^GSPC',as_of='2022-03-03T00:00:00Z',
            price_context={'close':5000,'quote_unit':'points','prior_calendar_day_price_returns_pct':{'30':3.5,'90':None,'180':12}})}
        observations,catalog=price_metric_evidence(pricing)
        self.assertEqual({o['metric']:o['value'] for o in observations},{'close':5000,'price_return_30d_pct':3.5,'price_return_180d_pct':12})
        self.assertEqual(observations[0]['unit'],'points')
        self.assertIn('price_return_90d_pct',{m['metric'] for m in catalog})
        freeze(self.store,case(proxy='^GSPC',conditions=[],origin={'kind':'agent_chat'}))
        definitions=_tracking_metric_catalog(self.store,'2022-03-03T00:00:00Z',{},[],[instrument('^GSPC','index','points')],chat_only=True)
        self.assertTrue(any(m['metric']=='close' and m['unit']=='points' for m in definitions))
        self.assertTrue(any(m['metric']=='price_return_90d_pct' for m in definitions))
        self.assertFalse(any('value' in m for m in definitions))

    def test_verified_nonbundled_instrument_survives_worker_collection_catalogue(self):
        row=case(proxy='AAPL',conditions=[],origin={'kind':'agent_chat'},instrument_snapshot=instrument('AAPL'))
        freeze(self.store,row)
        merged=tracked_instrument_catalog(self.store,as_of='2022-03-03T00:00:00Z',catalog=[instrument('NVDA')],chat_only=True)
        self.assertEqual({r['symbol'] for r in merged},{'AAPL','NVDA'})
        catalogue=_tracking_metric_catalog(self.store,'2022-03-03T00:00:00Z',{},[],[instrument('NVDA')],chat_only=True)
        self.assertTrue(any(m['metric']=='close' and 'AAPL' in m['subjects'] for m in catalogue))
        future=case(case_id='chat:future-entry',proxy='MSFT',conditions=[],origin={'kind':'agent_chat'},
            instrument_snapshot=instrument('MSFT')|{'available_at':'2022-04-01T00:00:00Z'})
        freeze(self.store,future)
        self.assertNotIn('MSFT',{r['symbol'] for r in tracked_instrument_catalog(self.store,as_of='2022-03-03T00:00:00Z',catalog=[],chat_only=True)})

    def test_news_refresh_is_bounded_rotated_yahoo_only_and_never_exports_private_gap_text(self):
        for symbol in ('NVDA','AVGO','AAPL'):
            freeze(self.store,case(case_id='chat:'+symbol,proxy=symbol,conditions=[],origin={'kind':'agent_chat'},
                unmonitorable_conditions=[{'description':'PRIVATE_ALPHA_NOTE','missing_data':'PRIVATE_HOLDINGS'}]))
        calls=[]
        def fetcher(query,**kwargs):
            calls.append((query,kwargs))
            self.assertLessEqual(len(kwargs['symbols']),2)
            self.assertEqual(kwargs['limit'],12)
            self.assertEqual(kwargs['providers'],('archive','yahoo'))
            self.assertNotIn('PRIVATE',query)
            return {'status':'ok','sources':[],'live_fetch_performed':True}
        first=refresh_tracked_news(self.store,symbols=('AVGO','AAPL'),cache_dir=self.folder/'news',fetcher=fetcher)
        second=refresh_tracked_news(self.store,symbols=('AVGO','AAPL'),cache_dir=self.folder/'news',fetcher=fetcher)
        self.assertEqual(set(first['requested_symbols'])|set(second['requested_symbols']),{'NVDA','AVGO','AAPL'})
        self.assertFalse(first['paid_search_enabled'])
        historical=refresh_tracked_news(self.store,as_of='2022-03-03T00:00:00Z',fetcher=lambda *a,**k:self.fail('Historical news fetch'))
        self.assertEqual(historical['status'],'disabled_historical')

    def test_new_news_requests_qualitative_review_and_unchanged_recapture_is_inert(self):
        row=case(case_id='chat:news',proxy='NVDA',conditions=[condition(metric='forward_pe',subject='NVDA',unit='multiple')],
            origin={'kind':'agent_chat'},unmonitorable_conditions=[{'description':'Official EPS comparability evidence',
                'missing_data':'Original company disclosure','role':'entry','required_for_entry':True}])
        row['condition_results']=evaluate_conditions(row,[],row['as_of'])
        freeze(self.store,row)
        news=public_source('NEWS-1')|{'kind':'news','text':'NVDA disclosed a change in its earnings presentation.',
            'provenance_status':'attributed_summary','entities_basis':'queried_symbol_not_verified_article_mentions'}
        calls=[]
        def refresh(store,due,**kwargs):
            calls.append(deepcopy(due))
            self.assertEqual(due[0]['due_reasons'],['new_public_news_available'])
            self.assertEqual(due[0]['condition_results'][0]['status'],'unknown')
            self.assertFalse(due[0]['qualitative_conditions_automatically_satisfied'])
            current=store.get_case(row['case_id'])
            freeze(store,{**current,'version':current['version']+1,'as_of':kwargs['as_of'],
                'condition_results':due[0]['condition_results']})
            return {'status':'completed','model_calls':1,'candidates':[]}
        options=dict(store=self.store,model=object(),instrument_catalog=[instrument('NVDA')],chat_refresher=refresh)
        first=run_public_chat_tracking_check(as_of='2022-03-03T00:00:00Z',news_evidence={'sources':[news]},**options)
        self.assertEqual(first['status'],'completed')
        recaptured={**news,'id':'NEWS-2','available_at':'2022-03-04T00:00:00Z','retrieved_at':'2022-03-04T00:00:00Z'}
        same=run_public_chat_tracking_check(as_of='2022-03-04T00:00:00Z',news_evidence={'sources':[recaptured]},**options)
        self.assertEqual(same['model_calls'],0)
        changed={**recaptured,'id':'NEWS-3','text':'NVDA lowered guidance; the earnings presentation changed materially.'}
        run_public_chat_tracking_check(as_of='2022-03-04T01:00:00Z',news_evidence={'sources':[changed]},**options)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.store.connection.execute('SELECT COUNT(*) FROM sector_news_checks').fetchone()[0],2)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.connection.execute('DELETE FROM sector_news_checks')

    def test_news_receipt_stays_pending_without_model_revision_but_does_not_duplicate(self):
        freeze(self.store,case(case_id='chat:pending-news',proxy='NVDA',conditions=[],origin={'kind':'agent_chat'},
            unmonitorable_conditions=[{'description':'Official source still needed','role':'entry'}]))
        news=public_source('NEWS-1')|{'kind':'news'}
        calls=[]
        def refresh(store,due,**kwargs):
            calls.append(due)
            return {'status':'blocked_previous_failure','model_calls':0,'candidates':[]}
        for cutoff in ('2022-03-03T00:00:00Z','2022-03-04T00:00:00Z'):
            run_public_chat_tracking_check(self.store,model=object(),as_of=cutoff,news_evidence={'sources':[news]},
                instrument_catalog=[instrument('NVDA')],chat_refresher=refresh)
        self.assertEqual(calls[0][0]['pending_check_ids'],calls[1][0]['pending_check_ids'])
        self.assertEqual(self.store.connection.execute('SELECT COUNT(*) FROM sector_news_checks').fetchone()[0],1)

    def test_primary_issuer_report_is_allowed_only_from_verified_public_host_and_requests_review(self):
        issuer=public_source('ISSUER-1')|{'kind':'report','url':'https://investors.broadcom.com/news/disclosure',
            'entities':['AVGO'],'text':'Issuer reconciliation discloses the treatment of stock-based compensation.',
            'provenance_status':'attributed_summary','provenance':{'kind':'primary_issuer_verified_paraphrase',
                'primary_issuer_source':True,'source_locators':['Non-GAAP reconciliation table'],
                'exact_extracted_text':False}}
        self.assertTrue(_public_market_source(issuer))
        self.assertFalse(_public_market_source({**issuer,'url':'https://unverified.example/report'}))
        self.assertFalse(_public_market_source({**issuer,'url':'https://secret@investors.broadcom.com/report'}))
        freeze(self.store,case(case_id='chat:issuer',proxy='AVGO',conditions=[],origin={'kind':'agent_chat'},
            unmonitorable_conditions=[{'description':'Need EPS basis comparison','role':'entry'}]))
        freeze(self.store,case(case_id='chat:no-gap',proxy='AVGO',conditions=[],origin={'kind':'agent_chat'}))
        def refresh(store,due,**kwargs):
            self.assertEqual([r['case_id'] for r in due],['chat:issuer'])
            self.assertEqual(kwargs['sources'][0]['provenance_status'],'attributed_summary')
            self.assertEqual(due[0]['condition_results'],[])
            return {'status':'completed','model_calls':1,'candidates':[]}
        result=run_public_chat_tracking_check(self.store,model=object(),as_of='2022-03-03T00:00:00Z',
            news_evidence={'sources':[issuer]},instrument_catalog=[instrument('AVGO')],chat_refresher=refresh)
        self.assertEqual(result['public_evidence_checks'][0]['source_ids'],['ISSUER-1'])
        self.assertFalse(result['public_evidence_checks'][0]['qualitative_conditions_automatically_satisfied'])

    def test_public_only_unknown_to_real_data_reassesses_once_and_preserves_unfetched_definitions(self):
        entry=condition(metric='forward_pe',subject='NVDA',unit='multiple',threshold=35,comparator='lte')
        row=case(case_id='chat:nvda',proxy='NVDA',conditions=[entry],origin={'kind':'agent_chat'})
        row['condition_results']=evaluate_conditions(row,[],row['as_of'])
        freeze(self.store,row)
        freeze(self.store,case(case_id='chat:index',proxy='^GSPC',conditions=[],origin={'kind':'agent_chat'}))
        freeze(self.store,case(case_id='sector:unrelated'))
        public=public_source();actual=observation(metric='forward_pe',subject='NVDA',unit='multiple',value=30,source_id='F1')
        batch={'sources':[public,{'id':'private','text':'PRIVATE_NOTE','provenance':{'provider':'local knowledge'}}],
            'observations':[actual],'metric_catalog':[]}
        calls=[]
        def refresh(store,due,**kwargs):
            calls.append(deepcopy(kwargs))
            self.assertEqual([d['case_id'] for d in due],['chat:nvda'])
            self.assertEqual({s['id'] for s in kwargs['sources']},{'F1'})
            self.assertNotIn('PRIVATE_NOTE',json.dumps(kwargs,default=str))
            self.assertTrue(any(m['metric']=='price_return_30d_pct' and '^GSPC' in m['subjects'] for m in kwargs['metric_catalog']))
            newer={**row,'version':2,'as_of':kwargs['as_of'],'condition_results':due[0]['condition_results']}
            freeze(store,newer)
            return {'status':'completed','candidates':[newer],'model_calls':1}
        options=dict(store=self.store,model=object(),fundamental_evidence=batch,
            instrument_catalog=[instrument('NVDA'),instrument('^GSPC','index','points')],chat_refresher=refresh)
        with patch('early_winter.sector_knowledge.build_method_context',side_effect=AssertionError('Private methods opened')):
            result=run_public_chat_tracking_check(as_of='2022-03-03T00:00:00Z',**options)
            repeated=run_public_chat_tracking_check(as_of='2022-03-04T00:00:00Z',**options)
        self.assertEqual(result['status'],'completed')
        self.assertEqual(repeated['status'],'no_due_chat_reviews')
        self.assertEqual(repeated['model_calls'],0)
        self.assertEqual(repeated['evaluated_case_count'],2)
        self.assertEqual(repeated['evaluated_condition_count'],1)
        self.assertEqual(repeated['due_review_count'],0)
        self.assertEqual(len(calls),1)
        self.assertEqual(condition_history(self.store,'sector:unrelated'),[])

    def test_recaptured_same_fundamentals_do_not_make_sector_batch_new(self):
        stamp=(datetime.now(timezone.utc)-timedelta(seconds=20)).isoformat()
        rows=[public_source('F-old',stamp),public_source('F-new',stamp)]
        archive=self.folder/'archive';archive.mkdir()
        (archive/'batch.json').write_text(json.dumps({'sources':rows}),encoding='utf-8')
        completed={'status':'completed','research_profile':'investment_v2','as_of':stamp,
            'initial_source_ids':['F-old'],'processed_source_ids':['F-old'],'sector_reviews':[{}]*11}
        self.store._reserve('previous',stamp,{'profile':'investment_v2'})
        self.store._finish('previous',completed,[],{}, {})
        options=dict(news_db=self.folder/'missing.db',knowledge_db='private.db',store=self.store,
            model=lambda **k:self.fail('Unchanged semantic data must not call model'),
            as_of=datetime.now(timezone.utc).isoformat(),pricing={},research_archive=archive)
        with patch('early_winter.sector_knowledge.build_method_context',side_effect=AssertionError('No new model prep')):
            self.assertEqual(dispatch_investment_inbox(**options)['status'],'no_new_evidence')
        rows[1]['provenance']['semantic_data_sha256']='changed-real-data'
        (archive/'batch.json').write_text(json.dumps({'sources':rows}),encoding='utf-8')
        with patch('early_winter.sector_knowledge.build_method_context',return_value={}),patch('early_winter.sector_advice.run_investment_cycle',return_value={'status':'dispatched'}) as cycle:
            self.assertEqual(dispatch_investment_inbox(**options)['status'],'dispatched')
            cycle.assert_called_once()

    def test_prior_private_snapshot_cannot_be_restored_into_public_worker_model(self):
        row=case(case_id='chat:private',proxy='NVDA',conditions=[],origin={'kind':'agent_chat'},
            source_ids=['private'],source_snapshots={'private':{'id':'private','text':'PRIVATE_NOTE',
                'provenance':{'provider':'local knowledge'}}})
        freeze(self.store,row)
        result=run_public_chat_tracking_check(self.store,model=object(),as_of='2022-03-07T00:00:00Z',
            chat_refresher=lambda *a,**k:self.fail('Nonpublic snapshot would be restored by hook'))
        self.assertEqual(result['status'],'blocked_nonpublic_source')
        self.assertEqual(result['model_calls'],0)
        self.assertNotIn('PRIVATE_NOTE',json.dumps(result))

    def test_reassessment_context_does_not_accumulate_old_metrics_or_hide_newest_conflicts(self):
        row=case(case_id='chat:nvda',proxy='NVDA',source_ids=['F-cited'],conditions=[condition(metric='forward_pe',subject='NVDA')])
        rows={};observations=[]
        for i in range(60):
            stamp=(datetime(2022,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat()
            sid='F-'+str(i);rows[sid]=public_source(sid,stamp)
            observations.append(observation(metric='forward_pe',subject='NVDA',unit='multiple',value=30,
                as_of=stamp,available_at=stamp,source_id=sid))
        conflict={**observations[-1],'value':40,'source_id':'F-conflict'}
        rows['F-conflict']=public_source('F-conflict',conflict['as_of'])
        rows['F-cited']=public_source('F-cited',observations[0]['as_of'])
        observations.append(conflict)
        due=[{'case_id':'chat:nvda','source_ids':['F-1'],'trigger_evidence':[observations[1]]}]
        selected,current=_chat_review_evidence({'chat:nvda':row},due,rows,observations)
        self.assertEqual({r['id'] for r in selected},{'F-59','F-conflict','F-cited','F-1'})
        self.assertEqual({o['source_id'] for o in current},{'F-59','F-conflict','F-1'})
        self.assertEqual(len(rows),62) # Full immutable archive data remains unchanged.


class WorkerBudgetTests(unittest.TestCase):
    def test_explicit_daily_budget_rolls_after_settlement_and_retains_same_day_cost(self):
        with tempfile.TemporaryDirectory() as folder:
            first=bounded_worker_budget(folder,as_of='2022-03-01T23:00:00Z',period='day')
            request=first.reserve({'model':'gpt-6.1-sol','service_tier':'default','max_output_tokens':16},'test')
            first.settle(request,{'input_tokens':20,'output_tokens':5})
            same=bounded_worker_budget(folder,as_of='2022-03-01T23:59:00Z',period='day')
            next_day=bounded_worker_budget(folder,as_of='2022-03-02T00:00:00Z',period='day')
            self.assertEqual(same.summary()['requests'],1)
            self.assertNotEqual(same.path,next_day.path)
            self.assertEqual(next_day.summary()['requests'],0)

    def test_unknown_previous_day_cannot_be_silently_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            first=bounded_worker_budget(folder,as_of='2022-03-01T23:00:00Z',period='day')
            request=first.reserve({'model':'gpt-6.1-sol','service_tier':'default','max_output_tokens':16},'test')
            first.settle(request,None,failed=True)
            with self.assertRaisesRegex(BudgetExceeded,'Unresolved'):
                bounded_worker_budget(folder,as_of='2022-03-02T00:00:00Z',period='day')


class UnifiedTrackingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.store=OpportunityStore(self.folder/'all.db');self.addCleanup(self.store.close)
        self.sources=[];self.observations=[]
        for symbol in ('SMH','XLU','NVDA','AVGO'):
            row=public_source('F-'+symbol)|{'entities':[symbol]}
            self.sources.append(row)
            self.observations.append(observation(subject=symbol,value=53,source_id=row['id']))
        for origin,symbol,count in (('sector','SMH',4),('sector','XLU',2),('sector','NVDA',2),('sector','AVGO',2),('chat','NVDA',5),('chat','AVGO',5)):
            conditions=[condition(id=symbol.lower()+'-'+str(i),subject=symbol) for i in range(count)]
            row=case(case_id=origin+':'+symbol,topic_key=symbol.lower()+'-tracked',proxy=symbol,
                as_of='2022-03-03T00:00:00Z',conditions=conditions,source_ids=['F-'+symbol],
                source_snapshots={'F-'+symbol:next(r for r in self.sources if r['id']=='F-'+symbol)},
                origin={'kind':'agent_chat'} if origin=='chat' else {'kind':'sector_board'})
            row['condition_results']=evaluate_conditions(row,self.observations,row['as_of'])
            freeze(self.store,row)
        self.catalog=[instrument(s,'etf' if s in {'SMH','XLU'} else 'stock') for s in ('SMH','XLU','NVDA','AVGO')]

    def test_all_six_cases_twenty_conditions_checked_without_discovery_or_models(self):
        with patch('early_winter.sector_knowledge.build_method_context',side_effect=AssertionError('No due sector method retrieval')), \
             patch('early_winter.sector_service.read_news_inbox',side_effect=AssertionError('Tracking is not discovery')):
            result=run_all_tracking_check(self.store,model=lambda **k:self.fail('Unchanged model request'),
                as_of='2022-03-04T00:00:00Z',fundamental_evidence={'sources':self.sources,'observations':self.observations},
                instrument_catalog=self.catalog)
        self.assertEqual(result['status'],'no_due_reviews')
        self.assertEqual(result['model_calls'],0)
        self.assertEqual((result['evaluated_case_count'],result['evaluated_condition_count'],result['due_review_count']),(6,20,0))
        self.assertEqual({r['kind']:r['evaluated_case_count'] for r in result['tracking_results']},{'sector':4,'chat':2})
        self.assertEqual(len(condition_history(self.store,'sector:SMH')),1)

    def test_changed_smh_is_routed_to_existing_sector_cycle_and_same_revision_not_repeated(self):
        latest={**self.observations[0],'value':49,'source_id':'F-SMH-new',
            'as_of':'2022-03-04T12:00:00Z','available_at':'2022-03-04T13:00:00Z'}
        newer=public_source('F-SMH-new','2022-03-04T13:00:00Z')|{'entities':['SMH']}
        packet={'sources':[*self.sources,newer],'observations':[latest,*self.observations[1:]]}
        calls=[];model=object()
        def sector_refresh(sources,as_of,passed_model,methods,store,**options):
            calls.append(options)
            self.assertIs(passed_model,model)
            self.assertTrue(options['tracking_only'])
            self.assertFalse(options['monthly_review'])
            self.assertEqual(options['max_followups'],0)
            self.assertIsNone(options['evidence_search'])
            self.assertEqual([r['case_id'] for r in options['due_reviews']],['sector:SMH'])
            current=store.get_case('sector:SMH')
            freeze(store,{**current,'version':2,'as_of':as_of,'condition_results':options['due_reviews'][0]['condition_results']})
            return {'status':'completed','model_calls':1,'candidates':[store.get_case('sector:SMH')],
                'condition_checks':options['due_reviews']}
        options=dict(model=model,fundamental_evidence=packet,instrument_catalog=self.catalog,
            sector_refresher=sector_refresh,chat_refresher=lambda *a,**k:self.fail('Unchanged chat was reassessed'))
        with patch('early_winter.sector_knowledge.build_method_context',return_value={}) as methods:
            result=run_all_tracking_check(self.store,as_of='2022-03-05T00:00:00Z',**options)
            repeated=run_all_tracking_check(self.store,as_of='2022-03-05T01:00:00Z',**options)
        self.assertEqual(result['status'],'completed')
        self.assertEqual((result['evaluated_case_count'],result['evaluated_condition_count'],result['due_review_count']),(6,20,1))
        self.assertEqual(result['model_calls'],1)
        self.assertEqual(repeated['status'],'no_due_reviews')
        self.assertEqual(repeated['model_calls'],0)
        self.assertEqual(len(calls),1)
        self.assertEqual(methods.call_count,1)


if __name__=='__main__':
    unittest.main()
