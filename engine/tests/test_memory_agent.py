import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('agent', ROOT / 'memory_training/memory_agent.py')
agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.folder = Path(self.temp.name)
        self.path = self.folder / 'test.db'
        self.db = agent.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def file(self, name, value):
        path = self.folder / name
        path.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return path

    def add(self, raw, hypothesis=None):
        ident = agent.add_note(self.db, self.file('note.txt', raw))['note_id']
        if hypothesis is not None:
            body = dict.fromkeys(agent.FIELDS, '')
            body.update(hypothesis=hypothesis, source_quote=raw[:2])
            with self.db:
                self.db.execute('INSERT INTO cards(note_id,body,approved) VALUES(?,?,1)',
                                (ident, agent.dump(body)))
        return ident

    def test_unicode_roundtrip_and_reopen(self):
        raw = '原文："換股"\nO\'Brien；支持與反例。'
        ident = self.add(raw)
        self.db.close()
        self.db = agent.connect(self.path)
        self.assertEqual(agent.snapshot(self.db)[0]['raw'], raw)
        self.assertEqual(agent.search(agent.snapshot(self.db), '換股', .5)[0]['id'], ident)

    def test_empty_and_no_match(self):
        self.add('我在換股之後等待。')
        for query in ['', '   ', '火星探測器']:
            self.assertEqual(agent.search(agent.snapshot(self.db), query, .5), [])

    def test_approval_and_versioned_cards(self):
        ident = self.add('原始經驗不能覆寫。')
        card = dict.fromkeys(agent.FIELDS, '')
        card.update(hypothesis='換股成本', source_quote='原始經驗')
        with patch.object(agent, 'ask_json', return_value=(card, None)):
            result = agent.distill(self.db, ident)
        self.assertEqual(agent.snapshot(self.db)[0]['card'], {})
        agent.approve(self.db, result['card_id'])
        self.assertEqual(agent.snapshot(self.db)[0]['card']['hypothesis'], '換股成本')
        with patch.object(agent, 'ask_json', return_value=({**card, 'hypothesis': '新推測'}, None)):
            second = agent.distill(self.db, ident)
        self.assertEqual(agent.snapshot(self.db)[0]['card']['hypothesis'], '換股成本')
        agent.approve(self.db, second['card_id'])
        self.assertEqual(agent.snapshot(self.db)[0]['card']['hypothesis'], '新推測')
        self.assertEqual(self.db.execute('SELECT count(*) FROM cards').fetchone()[0], 2)

    def test_invalid_distillation_does_not_save_card(self):
        ident = self.add('真實原文')
        cases = [{}, dict.fromkeys(agent.FIELDS, 123),
                 {**dict.fromkeys(agent.FIELDS, ''), 'source_quote': '捏造的引文'}]
        for value in cases:
            with patch.object(agent, 'ask_json', return_value=(value, None)), self.assertRaises(ValueError):
                agent.distill(self.db, ident)
        self.assertEqual(self.db.execute('SELECT count(*) FROM cards').fetchone()[0], 0)

    def test_feedback_keeps_contradictory_evidence_and_sources(self):
        self.add('原始紀錄', '待驗證假設')
        for verdict in ['support', 'counter']:
            agent.feedback(self.db, self.file('evidence.json', {
                'card_id': 1, 'verdict': verdict, 'source': 'test-only', 'summary': '實驗證據'}))
        item = agent.snapshot(self.db)[0]
        self.assertEqual(item['raw'], '原始紀錄')
        self.assertEqual([e['verdict'] for e in item['evidence']], ['support', 'counter'])
        with self.assertRaises(ValueError):
            agent.feedback(self.db, self.file('bad.json', {
                'card_id': 999, 'verdict': 'support', 'source': 'test', 'summary': 'bad'}))

    def test_provider_payloads_without_network_or_keys(self):
        for provider, endpoint in agent.PROVIDERS.items():
            seen = []
            def fake_http(request, timeout):
                seen.append(request)
                return io.BytesIO(json.dumps({'choices': [{'finish_reason': 'stop',
                     'message': {'content': '{"ok": true}'}}], 'usage': {'total_tokens': 7}}).encode())
            with patch.dict(os.environ, {'EW_PROVIDER': provider, 'EW_MODEL': 'mock-model',
                                         'EW_API_KEY': 'test-not-a-real-secret'}, clear=True), \
                    patch.object(agent, 'urlopen', side_effect=fake_http):
                value, run_id = agent.ask_json(self.db, 'JSON only', {'input': '測試'})
                self.assertEqual(value, {'ok': True})
                self.assertIsInstance(run_id, int)
            self.assertEqual(seen[0].full_url, endpoint + '/chat/completions')
            body = json.loads(seen[0].data)
            field = 'max_completion_tokens' if provider == 'openai' else 'max_tokens'
            self.assertEqual(body[field], 2048)
            logs = self.db.execute('SELECT body FROM runs').fetchall()
            self.assertNotIn('test-not-a-real-secret', str([tuple(r) for r in logs]))

    def test_model_bad_json_and_truncation(self):
        for content, finish in [('not json', 'stop'), ('{}', 'length'), ('', 'stop')]:
            response = {'choices': [{'finish_reason': finish, 'message': {'content': content}}]}
            with patch.dict(os.environ, {'EW_PROVIDER': 'openai', 'EW_MODEL': 'mock',
                                         'EW_API_KEY': 'fake'}, clear=True), \
                 patch.object(agent, 'urlopen', return_value=io.BytesIO(json.dumps(response).encode())), \
                 self.assertRaises(ValueError):
                agent.ask_json(self.db, 'Return JSON', {})

    def make_eval(self, holdout_improves):
        dev_words = ['alpha', 'bravo', 'charlie']
        test_words = ['delta', 'echo', 'foxtrot']
        self.add(' '.join(dev_words + (test_words if holdout_improves else [])), 'unrelated')
        dev, test = [], []
        filler = ' '.join('filler' + str(i) for i in range(50))
        for i in range(3):
            raw = '原文' if holdout_improves else '原文 ' + test_words[i]
            card = dev_words[i] + ' ' + filler + (' ' + test_words[i] if holdout_improves else '')
            ident = self.add(raw, card)
            dev.append({'query': dev_words[i], 'relevant_ids': [ident]})
            test.append({'query': test_words[i], 'relevant_ids': [ident]})
        return self.file('dev.json', dev), self.file('test.json', test)

    def test_improvement_promotes_and_blocks_reused_holdout(self):
        dev, test = self.make_eval(True)
        sent = []
        def propose(db, instruction, data):
            sent.append(data)
            return {'raw_weight': 0.0, 'reason': 'test policy'}, None
        with patch.object(agent, 'ask_json', side_effect=propose):
            result = agent.improve(self.db, dev, test)
        self.assertTrue(result['promoted'])
        self.assertEqual(agent.get_state(self.db, 'raw_weight'), 0.0)
        self.assertEqual(set(sent[0]), {'current_raw_weight', 'development', 'memories'})
        self.assertEqual([c['query'] for c in sent[0]['development']['cases']], ['alpha', 'bravo', 'charlie'])
        cases = agent.read_json(test)
        self.file('test.json', list(reversed(cases)))
        with patch.object(agent, 'ask_json') as api, self.assertRaises(ValueError):
            agent.improve(self.db, dev, test)
        api.assert_not_called()

    def test_holdout_failure_keeps_baseline(self):
        dev, test = self.make_eval(False)
        with patch.object(agent, 'ask_json', return_value=({'raw_weight': 0.0, 'reason': 'test'}, None)):
            result = agent.improve(self.db, dev, test)
        self.assertFalse(result['promoted'])
        self.assertEqual(agent.get_state(self.db, 'raw_weight', .5), .5)
        self.assertGreater(result['before_test']['mrr_at_3'], result['after_test']['mrr_at_3'])

    def test_development_failure_does_not_use_holdout(self):
        dev, test = self.make_eval(True)
        with patch.object(agent, 'ask_json', return_value=({'raw_weight': 1.0, 'reason': 'test'}, None)):
            result = agent.improve(self.db, dev, test)
        self.assertNotIn('before_test', result)
        self.assertEqual(self.db.execute("SELECT count(*) FROM state WHERE key LIKE 'test_query:%'").fetchone()[0], 0)

    def test_overlap_rejected_before_api(self):
        dev, test = self.make_eval(True)
        with patch.object(agent, 'ask_json') as api, self.assertRaises(ValueError):
            agent.improve(self.db, dev, dev)
        api.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
