"""Behavioral integration of generated formulas, combination search and feedback."""
from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_research_loop as fixtures
from memory_training import research_loop as loop
from memory_training.research_client import _check_schema, _matches, _dump


def strategy(window=5):
    return {'factors': [
        {'name': 'momentum', 'expression': [
            {'op': 'feature', 'name': 'benchmark_close'},
            {'op': 'lag', 'input': 0, 'window': window},
            {'op': 'div', 'left': 0, 'right': 1}], 'weight': 1},
        {'name': 'risk', 'expression': [
            {'op': 'feature', 'name': 'benchmark_vol20'}], 'weight': -.5}],
        'lower_threshold': -.5, 'upper_threshold': .5, 'confirmation_sessions': 2}


class FactorClient(fixtures.FakeClient):
    def request(self, purpose, instruction, data, schema):
        if purpose == 'distill':
            return super().request(purpose, instruction, data, schema)
        self.calls.append({'purpose': purpose, 'data': deepcopy(data), 'schema': schema})
        proposal = {'strategy': strategy(5 if data['round'] == 1 else 10),
                    'memory_ids': [m['memory_id'] for m in data['memories'][:1]],
                    'hypothesis': '待驗證的因子組合', 'expected_effect': '可能改善',
                    'failure_conditions': '未達門檻'}
        values = self.proposals(data, proposal) if self.proposals else [proposal]
        return {'request_id': 'request-' + str(len(self.calls)), 'value': {'proposals': values}}


class FactorEvaluator(fixtures.FakeEvaluator):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.verified = []

    def evaluate_strategy(self, spec, candidate_id):
        self.calls.append((candidate_id, deepcopy(spec)))
        if candidate_id == self.failing_once:
            self.failing_once = None
            raise RuntimeError('fixture interruption')
        metrics = {**fixtures.METRICS, 'sharpe': 1.2 if '-r01-' in candidate_id else 1.4}
        return {'candidate_id': candidate_id, 'strategy': deepcopy(spec), 'metrics': metrics,
                'artifact_dir': str(self.output / candidate_id),
                'factor_diagnostics': {'coverage': .98, 'meaning': 'joint development only'}}

    def verify_saved(self, evaluation):
        self.verified.append(evaluation['candidate_id'])


class FactorResearchLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=fixtures.ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.root, self.output = self.folder / 'source', self.folder / 'result'
        loop.write_json(self.root / 'runs/stage4-diagnosed-20261025/models/latest-primary.json',
                        {'parameters': fixtures.PARAMETERS})
        self.events = self.folder / 'events.json'
        loop.write_json(self.events, [fixtures.event('source', 'ORIGINAL_SOURCE 研究觀察，歸因未明。')])
        self.config = {'arms': ['raw'], 'rounds': 2, 'candidates_per_round': 1,
                       'memory_limit': 1, 'candidate_mode': 'factor_strategy'}
        self.client = FactorClient()
        self.evaluator = FactorEvaluator(self.output / 'evaluations')
        extractor = patch.object(loop, 'build_events', side_effect=lambda path, worst_days: [
            fixtures.event(path.name, 'JOINT_OUTCOME ' + path.name)])
        extractor.start()
        self.addCleanup(extractor.stop)

    def run_loop(self, **config):
        return loop.run_loop(self.root, self.output, self.events,
                             {**self.config, **config}, self.client, self.evaluator)

    def test_formulas_diagnostics_and_promoted_parent_flow_into_second_round(self):
        state = self.run_loop()
        first, second = [c['data'] for c in self.client.calls]
        self.assertIn('parameters', first['parent'])
        self.assertIn('strategy', second['parent'])
        self.assertEqual(second['parent']['strategy'], strategy())
        self.assertIn('raw-r01-c01', second['memories'][0]['raw'])
        self.assertIn('factor_diagnostics', second['memories'][0]['raw'])
        self.assertEqual(second['prior_attempts'][0]['strategy'], strategy())
        self.assertEqual(second['prior_attempts'][0]['factor_diagnostics']['coverage'], .98)
        self.assertEqual(state['arms']['raw']['parent']['candidate_id'], 'raw-r02-c01')
        self.assertEqual(len(state['arms']['raw']['factor_catalog']), 3)
        self.assertFalse(state['protocol']['holdout_used'])
        self.assertIn('factor_strategy.py', state['protocol']['code_sha256'])
        report = (self.output / 'report.html').read_text(encoding='utf-8')
        self.assertIn('factor_diagnostics', report)

    def test_distilled_and_no_memory_keep_their_contract(self):
        state = self.run_loop(arms=['no_memory', 'distilled'])
        for call in self.client.calls:
            if call['purpose'] != 'propose':
                continue
            data = call['data']
            if data['arm'] == 'no_memory':
                self.assertEqual(data['memories'], [])
                self.assertNotIn('ORIGINAL_SOURCE', json.dumps(data))
            else:
                self.assertEqual(data['memories'][0]['status'], 'unapproved_hypothesis')
                if data['round'] == 2:
                    self.assertIn('strategy', data['prior_attempts'][0])
        self.assertEqual(state['status'], 'complete')

    def test_cosmetic_duplicate_and_forward_reference_rejected_without_replay(self):
        def proposals(data, original):
            duplicate = deepcopy(original)
            duplicate['strategy']['factors'][0]['name'] = 'renamed'
            invalid = deepcopy(original)
            invalid['strategy']['factors'][0]['expression'][1]['input'] = 9
            return [original, duplicate, invalid]
        self.client.proposals = proposals
        state = self.run_loop(rounds=1, candidates_per_round=3)
        records = state['arms']['raw']['rounds'][0]['records']
        self.assertEqual([r['status'] for r in records], ['eligible', 'rejected', 'rejected'])
        self.assertEqual(len(self.evaluator.calls), 2)  # initial plus one strategy

    def test_interruption_reuses_proposal_and_completed_resume_only_verifies(self):
        self.evaluator.failing_once = 'raw-r01-c01'
        with self.assertRaises(RuntimeError):
            self.run_loop()
        self.assertEqual(len(self.client.calls), 1)
        self.run_loop()
        self.assertEqual(len(self.client.calls), 2)
        before = len(self.evaluator.calls)
        self.evaluator.verified.clear()
        state = self.run_loop()
        self.assertEqual(len(self.evaluator.calls), before)
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(self.evaluator.verified, ['initial-h006', 'raw-r01-c01', 'raw-r02-c01'])
        self.assertEqual(state['status'], 'complete')
        with patch.object(self.evaluator, 'verify_saved', side_effect=ValueError('artifact changed')):
            with self.assertRaisesRegex(ValueError, 'artifact changed'):
                self.run_loop()

    def test_interrupted_resume_checks_completed_artifacts_before_more_research(self):
        self.evaluator.failing_once = 'raw-r02-c01'
        with self.assertRaises(RuntimeError):
            self.run_loop()
        saved = json.loads((self.output / 'research_state.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['arms']['raw']['rounds'][0]['status'], 'complete')
        self.assertEqual(saved['arms']['raw']['rounds'][1]['records'][0]['status'], 'pending')
        before = len(self.evaluator.calls), len(self.client.calls)
        with patch.object(self.evaluator, 'verify_saved', side_effect=ValueError('artifact changed')):
            with self.assertRaisesRegex(ValueError, 'artifact changed'):
                self.run_loop()
        self.assertEqual((len(self.evaluator.calls), len(self.client.calls)), before)

    def test_unqualified_strategies_keep_initial_parent_but_feed_next_search(self):
        original = self.evaluator.evaluate_strategy
        def unqualified(spec, candidate_id):
            result = original(spec, candidate_id)
            result['metrics'] = deepcopy(fixtures.METRICS)
            return result
        with patch.object(self.evaluator, 'evaluate_strategy', side_effect=unqualified):
            state = self.run_loop()
        first, second = state['arms']['raw']['rounds']
        self.assertEqual(first['records'][0]['status'], 'not_eligible')
        self.assertEqual(second['records'][0]['status'], 'not_eligible')
        self.assertEqual(first['next_parent'], 'initial-h006')
        self.assertEqual(second['next_parent'], 'initial-h006')
        prompt = self.client.calls[1]['data']
        self.assertEqual(prompt['parent']['parameters'], fixtures.PARAMETERS)
        self.assertNotIn('strategy', prompt['parent'])
        self.assertEqual(prompt['prior_attempts'][0]['strategy'], strategy())
        self.assertFalse(prompt['prior_attempts'][0]['assessment']['eligible'])
        self.assertIn('raw-r01-c01', prompt['memories'][0]['raw'])

    def test_interrupted_feedback_import_is_idempotent_and_catalog_is_not_duplicated(self):
        original = loop.feedback_note
        attempts = []
        def interrupt_once(db, record):
            attempts.append(record['candidate_id'])
            imported = original(db, record)
            if len(attempts) == 1:
                raise RuntimeError('interruption after feedback import')
            return imported
        with patch.object(loop, 'feedback_note', side_effect=interrupt_once):
            with self.assertRaisesRegex(RuntimeError, 'after feedback import'):
                self.run_loop(rounds=1)
            state = self.run_loop(rounds=1)
        self.assertEqual(len(self.client.calls), 1)
        catalog = state['arms']['raw']['factor_catalog']
        self.assertEqual(len(catalog), 2)
        self.assertTrue(all(len(item['joint_evaluations']) == 1 for item in catalog.values()))
        record = state['arms']['raw']['rounds'][0]['records'][0]
        self.assertEqual(record['status'], 'eligible')
        import sqlite3
        with closing(sqlite3.connect(self.output / 'raw/memory.db')) as db:
            notes = db.execute('SELECT raw FROM notes').fetchall()
        feedback = [text for (text,) in notes if 'factor_diagnostics' in text]
        self.assertEqual(len(feedback), 1)

    def test_mode_and_schema_freeze_and_invalid_envelope_cannot_expand_budget(self):
        self.run_loop(rounds=1)
        with self.assertRaisesRegex(ValueError, 'Resume refused'):
            self.run_loop(rounds=1, candidate_mode='parameters')
        with self.assertRaisesRegex(ValueError, 'Unknown candidate mode'):
            self.run_loop(candidate_mode='arbitrary_code')
        schema = loop.proposal_schema(1, 'factor_strategy')
        _check_schema(schema)
        valid = {'strategy': strategy(), 'memory_ids': [], 'hypothesis': 'x',
                 'expected_effect': 'y', 'failure_conditions': 'z'}
        self.assertTrue(_matches({'proposals': [valid]}, schema))
        self.assertFalse(_matches({'proposals': [valid, valid]}, schema))
        self.output = self.folder / 'malformed'
        self.client.proposals = lambda data, original: []
        with self.assertRaisesRegex(ValueError, 'Invalid proposal envelope'):
            self.run_loop(rounds=1)

    def test_maximum_bounded_program_history_fits_factor_request_cap(self):
        features = ('benchmark_close', 'benchmark_ma60', 'benchmark_vol20', 'benchmark_drawdown63')
        large = strategy()
        large['factors'] = [
            {'name': 'factor_' + str(number) + '_' * 32,
             'expression': [{'op': 'feature', 'name': feature}] + [
                 {'op': 'lag', 'input': index, 'window': 1} for index in range(11)],
             'weight': 1}
            for number, feature in enumerate(features)]
        large['upper_threshold'] = 2.
        def proposals(data, original):
            result = []
            for index in range(3):
                proposal = deepcopy(original)
                proposal['strategy'] = deepcopy(large)
                proposal['strategy']['lower_threshold'] = -2. + (data['round'] * 3 + index) / 10
                proposal['hypothesis'] = '待' * 1200
                proposal['expected_effect'] = '驗' * 800
                proposal['failure_conditions'] = '證' * 800
                result.append(proposal)
            return result
        self.client.proposals = proposals
        original = self.evaluator.evaluate_strategy
        def realistic_diagnostics(spec, candidate_id):
            result = original(spec, candidate_id)
            summary = {'finite_rows': 310, 'total_rows': 315, 'coverage': 310 / 315, 'std': .923456789}
            result['factor_diagnostics'] = {
                'strategy_signature': 'a' * 64, 'normalization_window': 63,
                'factors': {factor['name']: {'raw': summary, 'normalized': summary} for factor in spec['factors']},
                'combination_score': summary, 'start': '2024-01-01', 'end': '2025-02-01',
                'scope': 'retrospective development; descriptive signal diagnostics only'}
            return result
        with patch.object(self.evaluator, 'evaluate_strategy', side_effect=realistic_diagnostics):
            state = self.run_loop(rounds=3, candidates_per_round=3, memory_limit=3)
        self.assertEqual(state['status'], 'complete')
        self.assertEqual(len(self.evaluator.calls), 10)
        self.prompt_sizes = [len(_dump({'kind': call['purpose'], 'instruction': 'x' * 1500,
                                      'data': call['data'], 'schema': call['schema']}))
                             for call in self.client.calls]
        self.assertGreater(max(self.prompt_sizes), 12000)
        self.assertLessEqual(max(self.prompt_sizes), 131072)


if __name__ == '__main__':
    unittest.main()
