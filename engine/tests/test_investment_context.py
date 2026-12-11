"""Balanced comparison evidence survives a bounded model context."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from early_winter.sector_advice import _bounded_view,_fit_model_context,_model_methods
from early_winter.sector_opportunities import _sources
from test_sector_opportunities import source


def restore_provider_rows(value):
    """Independent reader for the documented provider table representation."""
    if not isinstance(value, dict) or value.get('encoding') not in {'columns_and_rows', 'shared_columns_and_rows'}:
        return value
    groups = value['groups']
    restored = [None] * sum(len(group['rows']) for group in groups)
    for group in groups:
        nested = {name:restore_provider_rows(table) for name,table in group.get('nested_columns',{}).items()}
        for position, (index, cells) in enumerate(zip(group['row_indices'], group['rows'])):
            row = deepcopy(group.get('shared_values', {}))
            row.update({name:deepcopy(values[position]) for name,values in nested.items()})
            for column, cell in zip(group['columns'], cells):
                dictionary = group.get('value_dictionaries', {}).get(column)
                row[column] = deepcopy(dictionary[cell] if dictionary is not None else cell)
            restored[index] = row
    return restored


class InvestmentContextTests(unittest.TestCase):
    def test_unique_nested_metadata_preserves_original_provenance_and_missing_values(self):
        from early_winter.sector_service import _shared_provider_rows
        rows = [{'id':str(i), 'text':'Unchanged evidence '+str(i), 'provenance':{
            'snapshot':str(i), 'notice':'Complete financial qualifications. '*80,
            'provider':'Test provider', 'nested':{'index':i,'basis':'Exact nested basis. '*50}}}
            for i in range(20)]
        rows[7]['provenance']['optional'] = None
        rows[9]['provenance']['nested'] = {}
        original = deepcopy(rows)
        packed = _shared_provider_rows(rows)
        self.assertTrue(any(group.get('nested_columns') for group in packed['groups']))
        self.assertEqual(restore_provider_rows(packed), original)
        self.assertEqual(rows, original)
        self.assertLess(len(json.dumps(packed)), len(json.dumps(rows)) // 2)

    def test_shared_provider_rows_preserve_exact_text_types_order_and_absent_fields(self):
        from early_winter.sector_service import _shared_provider_rows
        rows = [{'id':str(i), 'text':'原文逐字保留；Source '+str(i), 'known':True, 'empty':None,
            'basis':{'notice':'Current vendor snapshot, not historical evidence. '*20},
            'alternating':'Long unchanged evidence detail. '*30 + str(i % 2),
            'nested':[i, None, False], 'number':1.0 if i % 2 else 1} for i in range(24)]
        rows.insert(7, {'id':'missing-fields', 'text':'Do not turn absent fields into null.'})
        original = deepcopy(rows)
        packed = _shared_provider_rows(rows)
        self.assertEqual(packed['encoding'], 'shared_columns_and_rows')
        self.assertTrue(any(group.get('value_dictionaries') for group in packed['groups']))
        restored = restore_provider_rows(packed)
        self.assertEqual(restored, original)
        self.assertEqual(rows, original)
        self.assertNotIn('empty', restored[7])
        self.assertIs(type(restored[0]['number']), int)
        self.assertIs(type(restored[1]['number']), float)
        self.assertLess(len(json.dumps(packed,ensure_ascii=False)),len(json.dumps(rows,ensure_ascii=False)))

    def test_many_mandatory_sources_fit_without_dropping_due_cases_or_financial_text(self):
        from early_winter.sector_service import SectorModel
        from early_winter.workbench.research_api import Budget
        repeated_notice = 'Covered positive valuation observations only; missing data remain unknown. '*25
        rows = [source('FIN-'+str(i), kind='estimates', provenance_status='market_data',
            text='Source '+str(i)+' complete financial basis. '+('Long financial qualification. '*35)+' END',
            provenance={'kind':'vendor_snapshot','notice':repeated_notice}) for i in range(36)]
        source_map,_ = _sources(rows,'2022-03-01T00:00:00Z')
        source_rows = list(_bounded_view(source_map,list(source_map)).values())
        observations = [{'source_id':row['id'],'subject':'TEST','metric':'close','value':index+1,
            'unit':'USD','available_at':'2022-02-28T00:00:00Z','as_of':'2022-02-28T00:00:00Z'}
            for index,row in enumerate(source_rows)]
        due = [{'case_id':'case-'+str(i),'source_ids':list(source_map),'reason':repeated_notice} for i in range(4)]
        payload = {'sources':source_rows,'observations':observations,'due_reviews':due,
            'metric_catalog':[{'subject':'TEST','metric':'metric-'+str(i),'unit':'USD',
                'notice':repeated_notice} for i in range(36)]}
        original = deepcopy(payload)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            model = SectorModel('offline-only-placeholder',Budget(root/'budget.json',max_usd=1),root/'requests',
                profile='investment_v2',transport=lambda *args: self.fail('No provider request is authorized in this test'))
            schema={'type':'object','properties':{},'required':[],'additionalProperties':False}
            with patch('early_winter.sector_service._shared_provider_rows',side_effect=lambda value:value):
                oversized = model.prepare_request(stage='discover',payload=payload,schema=schema)
            self.assertGreater(len(json.dumps(oversized,ensure_ascii=False).encode())*2+8192,245000)
            shown = _fit_model_context(model,'discover',payload,schema,list(source_map))
            request = model.prepare_request(stage='discover',payload=payload,schema=schema)
            self.assertLessEqual(len(json.dumps(request,ensure_ascii=False).encode())*2+8192,250000)
            body=json.loads(request['input'][1]['content'])
            for field in ('sources','observations','due_reviews','metric_catalog'):
                self.assertEqual(restore_provider_rows(body[field]),original[field])
            self.assertEqual(set(shown),set(source_map))
            self.assertEqual(payload['sources'],original['sources'])
            self.assertEqual(model.budget.summary()['requests'],0)

    def test_model_projection_preserves_complete_financial_basis_and_method_procedures(self):
        text='Actual weighted valuation and coverage. '+('Important basis limitation. '*180)+'END OF COVERAGE LIMITATIONS'
        rows=[source('FUND',kind='estimates',provenance_status='market_data',text=text,
            provenance={'kind':'current_vendor_snapshot','provider':'Yahoo Finance','component_snapshot_hashes':['x'*64]*50,
                'historical_point_in_time':False,'holdings_report_date':None,'notice':'Covered positive PE holdings only.'}),
            source('ISSUER',kind='report',text=text,provenance={'primary_issuer_source':True,'source_locators':['Reconciliation table']})]
        sources,_=_sources(rows,'2022-03-01T00:00:00Z')
        original=deepcopy(sources)
        shown=_bounded_view(sources,['FUND','ISSUER'])
        self.assertEqual(shown['FUND']['text'],text)
        self.assertEqual(shown['ISSUER']['text'],text)
        self.assertNotIn('component_snapshot_hashes',shown['FUND']['provenance'])
        self.assertEqual(shown['FUND']['provenance']['notice'],'Covered positive PE holdings only.')
        self.assertFalse(shown['FUND']['provenance']['historical_point_in_time'])
        self.assertEqual(sources,original)
        method={'id':'K575','title':'Procedure','question':'What changed?', 'steps':['Compare demand','Check capture'],
            'falsification':['Find contradictory evidence'],'text':'Duplicated rendered procedure',
            'extraction':{'line_receipts':['hash']*100},'method_available_at':'2022-01-01T00:00:00Z',
            'future_method_transfer':False,'attribution':'User-provided research procedure'}
        projection=_model_methods([method])[0]
        for field in ('question','steps','falsification','method_available_at','future_method_transfer','attribution'):
            self.assertEqual(projection[field],method[field])
        self.assertNotIn('extraction',projection)
        self.assertNotIn('text',projection)
        self.assertEqual(_model_methods([{'id':'legacy','text':'Only available procedure'}])[0]['text'],'Only available procedure')

    def test_mandatory_financial_text_is_not_truncated_to_force_a_budget_fit(self):
        source_map,_=_sources([source('FUND',kind='estimates',provenance_status='market_data',text='x'*4000)],'2022-03-01T00:00:00Z')
        view=_bounded_view(source_map,['FUND'])
        payload={'sources':list(view.values()),'observations':[]}
        class Oversize:
            def prepare_request(self,**kwargs):
                return {'fixed_context':'x'*130000}
        with self.assertRaisesRegex(ValueError,'required_investment_context_exceeds_budget'):
            _fit_model_context(Oversize(),'discover',payload,{},['FUND'])
        self.assertEqual(len(payload['sources'][0]['text']),4000)

    def test_tail_compaction_keeps_all_requested_feeds_and_required_evidence(self):
        rows=[]
        symbols=('SMH','XLU','NVDA','AVGO','CEG','NEE')
        for feed,symbol in enumerate(symbols):
            for index in range(6):
                stamp=f'2022-02-28T10:{feed:02}:00Z'
                rows.append(source(f'{symbol}-{index}',scope='unknown',sectors=[],sector='unclassified',
                    entities=[symbol],entities_basis='queried_symbol_not_verified_article_mentions',
                    published_at=f'2022-02-27T{10+index:02}:00:00Z',available_at=stamp,retrieved_at=stamp,
                    text=('Demand weakened and costs rose.' if index==5 else 'Industry demand update.')+' '+symbol))
        mandatory=[source('PRICE',kind='pricing'),source('TRIGGER',kind='news'),source('OUTCOME',kind='outcome')]
        sources,_=_sources([*rows,*mandatory],'2022-03-01T00:00:00Z')
        original=deepcopy(sources)
        required=['PRICE','TRIGGER','OUTCOME']
        view=_bounded_view(sources,required)
        payload={'sources':list(view.values()),'observations':[]}
        class SizeOnlyModel:
            def prepare_request(self,**kwargs):
                # A controlled envelope forces tail trimming to nine records.
                return {'overhead':'x'*108000,'sources':'x'*(1000*len(kwargs['payload']['sources']))}
        shown=_fit_model_context(SizeOnlyModel(),'discover',payload,{},required)
        self.assertEqual(len(shown),10)
        self.assertTrue(set(required)<=set(shown))
        self.assertEqual({s['entities'][0] for s in shown.values() if s.get('entities_basis')},set(symbols))
        self.assertTrue(any('weakened' in s['text'] for s in shown.values()))
        self.assertEqual(sources,original)

    def test_required_sources_are_not_silently_lost_at_the_view_count_limit(self):
        rows=[source('REQUIRED-'+str(i)) for i in range(38)]
        sources,_=_sources(rows,'2022-03-01T00:00:00Z')
        self.assertEqual(set(_bounded_view(sources,list(sources))),set(sources))


if __name__=='__main__':
    unittest.main()
