"""Real sector runner, native budget channel and due-only isolation; no network."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'tests'), str(ROOT), str(ROOT/'modules/news')]
import test_investment_advice as fixtures
from early_winter.sector_advice import run_investment_cycle
from early_winter.sector_opportunities import OpportunityStore
from early_winter.sector_service import SectorModel
from early_winter.workbench.research_api import Budget, BudgetExceeded


class InvestmentTrackingBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT/'tests')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = OpportunityStore(self.folder/'ledger.sqlite3')
        self.addCleanup(self.store.close)
        guard = patch('socket.socket.connect',side_effect=AssertionError('No network in budget tests'))
        guard.start(); self.addCleanup(guard.stop)
        self.item = fixtures.candidate(action='wait',action_reason='Await changed conditions')
        initial = self.run_cycle(model=Mock(return_value=fixtures.output(self.item)))
        self.assertEqual(initial['status'],'completed',initial)
        self.case = initial['candidates'][0]
        self.due = [{'case_id':self.case['case_id'],'version':1,'sector':self.case['sector'],
            'topic_key':self.case['topic_key'],'pending_check_ids':['check-one'],'as_of':'2022-03-02T00:00:00Z'}]

    def run_cycle(self, **changes):
        kwargs = dict(news=[fixtures.source()],as_of=fixtures.ASOF,method_context=fixtures.METHODS,
            store=self.store,pricing=fixtures.instrument_price_context(fixtures.prices(),fixtures.ASOF,fixtures.CATALOG),
            instrument_catalog=fixtures.CATALOG,observations=fixtures.price_observations(fixtures.prices(),fixtures.ASOF,fixtures.CATALOG),
            method_validator=lambda context:context==fixtures.METHODS)
        kwargs.update(changes)
        if isinstance(kwargs['model'],Mock):
            kwargs['model'].research_profile='investment_v2'
            kwargs['model'].configuration_receipt={}
            kwargs['model'].prepare_request=None
            kwargs['model'].budget=None
        return run_investment_cycle(**kwargs)

    def tracked(self, model, **changes):
        return self.run_cycle(model=model,as_of=changes.pop('as_of','2022-03-02T00:00:00Z'),
            due_reviews=changes.pop('due_reviews',deepcopy(self.due)),tracking_only=True,**changes)

    def native(self, name, *, usd=2, requests=3, result=None):
        result = result or fixtures.output(self.item)
        transport = Mock(return_value={'status':'completed','usage':{'input_tokens':100,'output_tokens':100},
            'output':[{'type':'function_call','name':'submit_sector_research','arguments':json.dumps(result)}]})
        budget = Budget(self.folder/(name+'.json'),max_usd=usd,max_requests=requests)
        model = SectorModel('fixture-only-key',budget,self.folder/'native-requests',profile='investment_v2',transport=transport)
        return model,budget,transport

    def test_native_pre_submission_defers_same_period_and_next_period_saves_revision(self):
        first,budget,transport = self.native('day-one',usd=0.000001)
        deferred = self.tracked(first)
        self.assertEqual(deferred['status'],'deferred_budget',deferred)
        self.assertEqual(deferred['model_calls'],0)
        self.assertEqual(budget.summary()['requests'],0)
        transport.assert_not_called()
        receipt_path = next((self.folder/'native-requests').glob('*.json'))
        frozen = receipt_path.read_bytes()
        later_due=deepcopy(self.due); later_due[0]['pending_check_ids'].append('changed-check')
        repeat=self.tracked(first,as_of='2022-03-03T00:00:00Z',due_reviews=later_due)
        self.assertEqual(repeat['status'],'deferred_budget')
        self.assertEqual(len(list((self.folder/'native-requests').glob('*.json'))),1)
        next_model,next_budget,next_transport=self.native('day-two')
        completed=self.tracked(next_model,as_of='2022-03-03T00:00:00Z',due_reviews=later_due)
        self.assertEqual(completed['status'],'completed',completed)
        self.assertEqual(completed['candidates'][0]['version'],2)
        self.assertEqual(next_budget.summary()['requests'],1)
        next_transport.assert_called_once()
        self.assertEqual(receipt_path.read_bytes(),frozen)
        stale=self.tracked(next_model,as_of='2022-03-03T00:00:00Z',due_reviews=later_due)
        self.assertEqual(stale['status'],'no_due_sector_reviews')
        self.assertEqual(stale['model_calls'],0)
        next_transport.assert_called_once()

    def test_tracking_only_excludes_other_cases_outcomes_and_process_corrections(self):
        unrelated=fixtures.candidate(topic_key='other-topic',hypothesis='Unrelated private case prose')
        other=self.run_cycle(model=Mock(return_value=fixtures.output(unrelated)))['candidates'][0]
        cycle='old-correction'
        self.store._reserve(cycle,fixtures.ASOF,{})
        self.store._finish(cycle,{'cycle_id':cycle,'as_of':fixtures.ASOF,'status':'completed',
            'mode':'fixture','research_profile':'investment_v2','postmortems':[{'process_correction':'unrelated private correction'}]},[],{},{})
        model=Mock(return_value=fixtures.output(self.item))
        with patch('early_winter.investment_learning.collect_outcome_context',side_effect=AssertionError('Do not retrieve unrelated outcomes')):
            result=self.tracked(model,monthly_review=True)
        self.assertEqual(result['status'],'completed',result)
        payload=model.call_args.kwargs['payload']
        self.assertEqual([c['case_id'] for c in payload['previous_hypotheses']],[self.case['case_id']])
        self.assertEqual(payload['recent_outcomes'],[])
        self.assertEqual(payload['prior_process_corrections'],[])
        self.assertFalse(payload['monthly_review'])
        self.assertNotIn('Unrelated private',json.dumps(payload))
        self.assertEqual(self.store.get_case(other['case_id'])['version'],1)
        scope=payload['evaluation_scope']
        self.assertEqual(scope['case_ids'],[self.case['case_id']])
        self.assertEqual(scope['symbols'],['XLI'])
        self.assertTrue(scope['other_cases_not_reassessed'])
        self.assertFalse(scope['omitted_data_implies_system_absence'])
        self.assertEqual(scope['ranking_scope'],'this_review_only')
        self.assertNotIn(other['case_id'],json.dumps(scope))
        self.assertEqual(result['evaluation_scope'],scope)
        self.assertEqual(result['summary'],fixtures.output(self.item)['summary'])
        self.assertEqual(result['final_discovery'],fixtures.output(self.item))
        self.assertIn('其他案例本輪未重評',result['scope_notice'])
        self.assertEqual(result['candidates'][0]['scope_notice'],result['scope_notice'])
        self.assertEqual(self.store.get_case(self.case['case_id'])['evaluation_scope'],scope)

    def test_scope_exception_is_in_native_system_message(self):
        model,budget,transport=self.native('scoped-native')
        result=self.tracked(model)
        self.assertEqual(result['status'],'completed',result)
        request=transport.call_args.args[1]
        system=request['input'][0]['content']
        self.assertIn('Scope exception: when tracking_only is true',system)
        self.assertIn('does not establish that the system lacks it',' '.join(system.split()))
        body=json.loads(request['input'][1]['content'])
        self.assertTrue(body['tracking_only'])
        self.assertEqual(body['evaluation_scope']['case_ids'],[self.case['case_id']])

    def test_tracking_only_rejects_new_topic_without_changing_any_case(self):
        value=fixtures.output(self.item)
        value['opportunities'].append(fixtures.candidate(topic_key='unrequested-topic',rank=2))
        result=self.tracked(Mock(return_value=value))
        self.assertEqual(result['status'],'failed',result)
        self.assertEqual(result['errors'],[{'code':'tracking_requires_exact_due_cases'}])
        self.assertEqual(self.store.get_case(self.case['case_id'])['version'],1)
        self.assertIsNone(self.store.get_case('sector:industrials:unrequested-topic'))

    def test_pre_submission_followup_deferral_preserves_completed_call_count(self):
        draft=fixtures.output(fixtures.candidate(evidence_questions=[{'question':'Check an additional public report','purpose':'counter'}]))
        model,budget,transport=self.native('one-request-period',requests=1,result=draft)
        result=self.tracked(model,evidence_search=lambda **kwargs:[fixtures.source('S2')])
        self.assertEqual(result['status'],'deferred_budget',result)
        self.assertEqual(result['model_calls'],1)
        self.assertTrue(result['provider_request_submitted'])
        self.assertFalse(result['deferred_request_submitted'])
        self.assertEqual(budget.summary()['requests'],1)
        transport.assert_called_once()
        self.assertEqual(self.store.get_case(self.case['case_id'])['version'],1)
        statuses=[json.loads(p.read_text(encoding='utf-8'))['status'] for p in (self.folder/'native-requests').glob('*.json')]
        self.assertCountEqual(statuses,['completed','not_submitted'])

    def test_unproven_budget_error_remains_a_failed_cycle(self):
        result=self.tracked(Mock(side_effect=BudgetExceeded('No proof of submission state')))
        self.assertEqual(result['status'],'failed')
        self.assertEqual(self.store.get_case(self.case['case_id'])['version'],1)


if __name__=='__main__':
    unittest.main()
