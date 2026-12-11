import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from early_winter.investment_agent import (InvestmentResearchTools, run_investment_research,
    load_public_result, search_investment_memory, fit_model_messages)


STAMP = '2026-11-15T01:00:00+00:00'
FUTURE = '2099-01-01T00:00:00+00:00'


def memories(query, **kwargs):
    return {'status': 'ok', 'memories': [{'id': 'K575', 'role': 'methods',
        'title': 'Expectation gap', 'text': 'Compare expectations with observed changes.'}], 'receipts': []}


class Yahoo:
    def __init__(self):
        self.calls = []

    def call(self, tool, args):
        self.calls.append((tool, args))
        data = {'symbol': args.get('symbol'), 'price': 100, 'regularMarketPrice': 100}
        if tool == 'get_market':
            data = {'summary': 'A and B are candidates; full market not covered.'}
        if tool == 'get_news':
            data = {'articles': [{'title': 'A loses a major customer', 'summary': 'Contradicts initial A demand thesis.'}]}
        if tool == 'get_company_info':
            data = {'symbol': args['symbol'], 'forward_pe': 15, 'revenue_growth': 0.2}
        return {'status': 'ok', 'data': data, 'captured_at': STAMP,
                'source_url': 'https://finance.yahoo.com/', 'provider': 'Yahoo MCP'}


def recommendation(action='wait', instrument='BBB'):
    return {'rank': 1, 'direction': 'Direction B', 'instrument': instrument, 'action': action,
        'reason': 'B has improving earnings; A lost a customer.', 'comparison': 'B is preferred to A after contradictory evidence.',
        'key_evidence': ['E1', 'E2'], 'counterargument': 'B demand may weaken.',
        'invalidation': 'Revenue falls in the next report.', 'entry_condition': 'Next reported revenue grows by at least 10%.',
        'review_at': FUTURE}


def conclusion():
    return {'summary': 'Prefer B after checking the evidence.', 'scope': 'Compared A and B in the US.',
        'horizon': '1–6 months', 'recommendations': [recommendation()], 'no_opportunity_reason': '',
        'evidence_ids': ['E1', 'E2'],
        'applied_skills': [{'skill_id': name, 'finding': 'B survives the customer-loss counterexample better.',
                            'evidence_ids': ['E2']} for name in ['compare', 'scenario-analyzer', 'market-news-analyst']],
        'memory_application': {'memory_ids': ['K575'], 'finding': 'Check the expectations gap before preferring a candidate.'}}


class InvestmentAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def runtime(self, yahoo=None):
        result = InvestmentResearchTools(yahoo=yahoo or Yahoo(), knowledge_db=None,
            records_dir=self.path, memory_search=memories)
        result.search_memory('expectations')
        return result

    def populated(self):
        result = self.runtime()
        result.execute('query_yahoo', {'tool': 'get_market', 'arguments_json': '{"key":"US"}'})
        result.execute('query_yahoo', {'tool': 'get_news', 'arguments_json': '{"symbol":"AAA","limit":3}'})
        result.execute('prepare_conclusion', {'memory_query': 'Compare A and B after customer loss', 'skill_ids': []})
        return result

    def test_counterevidence_changes_queries_and_final_choice(self):
        inputs, memory_queries = [], []
        yahoo = Yahoo()
        def memory(query, **kwargs):
            memory_queries.append(query)
            return memories(query)
        def model(**kwargs):
            inputs.append(kwargs)
            index = len(inputs)
            if index == 1:
                name, args = 'query_yahoo', {'tool': 'get_market', 'arguments_json': '{"key":"US"}'}
            elif index == 2:
                name, args = 'query_yahoo', {'tool': 'get_news', 'arguments_json': '{"symbol":"AAA","limit":3}'}
            elif index == 3:
                self.assertIn('loses a major customer', json.dumps(kwargs['messages']))
                name, args = 'query_yahoo', {'tool': 'get_company_info', 'arguments_json': '{"symbol":"BBB"}'}
            elif index == 4:
                name, args = 'update_candidates', {'candidates': [{'direction': 'B preferred', 'instrument': 'BBB',
                    'thesis': 'Earnings improve', 'counterargument': 'Demand slows', 'missing': [], 'evidence_ids': ['E2','E3']}]}
            elif index == 5:
                name, args = 'prepare_conclusion', {'memory_query': 'Compare B with rejected A after customer loss', 'skill_ids': ['estimate-analysis']}
            else:
                self.assertIn('estimate-analysis', kwargs['messages'][0]['content'])
                self.assertIn('K575', kwargs['messages'][1]['content'])
                name, args = 'submit_conclusion', conclusion()
                args['recommendations'][0]['key_evidence'] = ['E2', 'E3']
                args['evidence_ids'].append('E3')
                args['applied_skills'].append({'skill_id':'company-valuation',
                    'finding':'B has a supported valuation and earnings basis.', 'evidence_ids':['E3']})
            return {'calls': [{'name': name, 'arguments': args, 'call_id': 'call_' + str(index)}]}
        result = run_investment_research('Find investment directions', model=model, yahoo=yahoo,
            records_dir=self.path, memory_search=memory)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['answer']['recommendations'][0]['instrument'], 'BBB')
        self.assertEqual([c[1].get('symbol') for c in yahoo.calls], [None,'AAA','BBB'])
        self.assertEqual(len(memory_queries), 2)
        self.assertNotIn('skill_receipt', result)
        self.assertNotIn('applied_skills', result['answer'])
        self.assertNotIn('Compare expectations with observed changes.', (self.path/'result.json').read_text(encoding='utf-8'))
        self.assertEqual(load_public_result(self.path/'result.json')['status'], 'completed')

    def test_final_preparation_and_new_evidence_invalidation(self):
        runtime = self.runtime()
        self.assertNotIn('submit_conclusion', [d['name'] for d in runtime.definitions()])
        runtime = self.populated()
        self.assertIn('submit_conclusion', [d['name'] for d in runtime.definitions()])
        runtime.execute('query_yahoo', {'tool': 'get_quote', 'arguments_json': '{"symbol":"BBB"}'})
        self.assertNotIn('submit_conclusion', [d['name'] for d in runtime.definitions()])

    def test_final_checks_require_truthful_memory_and_real_references(self):
        runtime = self.populated()
        for field, value, message in [
            ('memory_application', {'memory_ids': ['invented'], 'finding': 'claimed'}, 'retrieved_memory'),
            ('evidence_ids', ['missing'], 'unknown_market')]:
            args = conclusion()
            args[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                runtime.execute('submit_conclusion', args)
        args = conclusion()
        args['recommendations'][0]['entry_condition'] = ''
        with self.assertRaisesRegex(ValueError, 'wait_requires'):
            runtime.execute('submit_conclusion', args)

    def test_no_opportunity_requires_completed_research_and_reason(self):
        runtime = self.populated()
        args = conclusion()
        args['recommendations'] = []
        with self.assertRaisesRegex(ValueError, 'no_opportunity_requires'):
            runtime.execute('submit_conclusion', args)
        args['no_opportunity_reason'] = 'Both candidates have unsupported earnings assumptions at current prices.'
        self.assertEqual(runtime.execute('submit_conclusion', args)['status'], 'completed')

    def test_duplicate_query_reuses_result_and_pagination_preserves_tail(self):
        yahoo = Yahoo()
        runtime = self.runtime(yahoo)
        with patch.object(yahoo, 'call', return_value={'status':'ok','data':{'text':'x'*7000+'TAIL'},'captured_at':STAMP}):
            args = {'tool': 'get_market', 'arguments_json':'{"key":"US"}'}
            first = runtime.execute('query_yahoo', args)
            self.assertTrue(first['truncated'])
            self.assertTrue(runtime.execute('query_yahoo', args)['cached'])
            tail = runtime.execute('read_evidence', {'evidence_id':'E1','offset':6800,'max_chars':1000})
            self.assertIn('TAIL', tail['content'])
            self.assertIn('TAIL', json.loads((self.path/'evidence/E1.json').read_text())['data']['text'])

    def test_unavailable_optional_memory_does_not_cancel_market_evidence(self):
        runtime = self.populated()
        runtime.memory_search = lambda *a, **k: {'status':'unavailable','memories':[],'receipts':[]}
        result = runtime.execute('prepare_conclusion', {'memory_query':'missing','skill_ids':[]})
        self.assertTrue(result['ready'])
        args = conclusion()
        args['memory_application'] = {'memory_ids': [], 'finding': 'No historical memory used.'}
        self.assertEqual(runtime.execute('submit_conclusion', args)['status'], 'completed')

    def test_failed_model_stops_once_without_false_recommendation(self):
        calls = []
        def model(**kwargs):
            calls.append(1)
            raise RuntimeError('remote error sk-' + 'x' * 32)
        result = run_investment_research('Research', model=model, records_dir=self.path, memory_search=memories)
        self.assertEqual(calls, [1])
        self.assertEqual(result['status'], 'incomplete')
        self.assertIsNone(result['answer'])
        self.assertNotIn('sk-', (self.path/'result.json').read_text(encoding='utf-8'))

    def test_asof_rejects_later_snapshot(self):
        runtime = self.runtime()
        runtime.as_of = '2020-01-01T00:00:00+00:00'
        with self.assertRaisesRegex(ValueError, 'outside_time_scope'):
            runtime.execute('query_yahoo', {'tool':'get_market','arguments_json':'{"key":"US"}'})

    def test_real_memory_search_and_revocation(self):
        from memory_training.knowledge_store import KnowledgeStore
        path = self.path/'knowledge.db'
        store = KnowledgeStore(path)
        store.import_source('method.txt', b'Compare earnings expectations with the evidence before making an investment.', 'Earnings expectations')
        result = search_investment_memory('earnings expectations', knowledge_db=path, as_of=FUTURE)
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(result['memories'])
        self.assertTrue(result['receipts'])
        saved = self.path/'result.json'
        saved.write_text(json.dumps({'status':'completed','answer':{'summary':'answer'},'knowledge_receipts':result['receipts']}))
        self.assertIsNotNone(load_public_result(saved,knowledge_db=path))
        with closing(store._open()) as db:
            db.execute("UPDATE knowledge_sources SET status='deleted'")
            db.commit()
        self.assertIsNone(load_public_result(saved,knowledge_db=path))

    def test_large_final_context_fits_without_losing_procedures_or_evidence(self):
        from early_winter.investment_agent_model import ResponsesInvestmentAgentModel, MAX_REQUEST_BYTES
        from early_winter.workbench.research_api import Budget
        runtime = self.populated()
        runtime.memory['memories'] = [{'id': 'K'+str(i), 'text': '盈利預期估值反證' * 200} for i in range(8)]
        runtime.candidates = [{'direction':'電力', 'instrument':'AAA', 'thesis':'盈利'*120,
            'counterargument':'反證'*120, 'missing':[], 'evidence_ids':['E1']} for _ in range(3)]
        rounds = []
        for i in range(3):
            rounds.append([{'type':'function_call','name':'read_evidence','call_id':'call_'+str(i),
                'arguments':json.dumps({'evidence_id':'E1','offset':0,'max_chars':6000})},
                {'type':'function_call_output','call_id':'call_'+str(i),'output':'資料'*3000}])
        original = runtime.messages('投資研究', rounds, steps_left=2, tools_left=5)
        budget = Budget(self.path/'budget.json',max_usd=1,max_requests=2,timeout_seconds=60)
        model = ResponsesInvestmentAgentModel('fake-key-for-test',budget,self.path/'requests')
        fitted = fit_model_messages(model, original, runtime.definitions())
        request = model.prepare_request(messages=fitted,tools=runtime.definitions())
        self.assertLessEqual(len(json.dumps(request,ensure_ascii=False,separators=(',',':')).encode()),MAX_REQUEST_BYTES)
        self.assertEqual(fitted[:2], original[:2])
        self.assertLessEqual(len(fitted),len(original))
        self.assertEqual(len(original), 4)  # one paired replay; older facts live in state
        self.assertIn('E2',fitted[1]['content'])
        self.assertIn('market-news-analyst',fitted[0]['content'])
        self.assertEqual(budget.summary()['requests'],0)


if __name__ == '__main__':
    unittest.main()
