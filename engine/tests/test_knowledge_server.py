"""API integration without sockets, so the offline suite remains offline."""
import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory_training.knowledge_server import APIError, KnowledgeApplication, validate_request


ROOT = Path(__file__).resolve().parents[1]


class KnowledgeAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = KnowledgeApplication(ROOT, Path(self.temp.name) / 'knowledge.db')

    def tearDown(self):
        self.temp.cleanup()

    def upload(self, raw='來源原文：換手會產生成本。'):
        return self.app.dispatch('POST', '/api/sources', {
            'filename': '經驗.txt', 'title': '交易經驗', 'kind': 'experience',
            'data_base64': base64.b64encode(raw.encode('utf-8')).decode('ascii')})['source']

    def test_upload_search_delete_and_reimport(self):
        source = self.upload()
        detail = self.app.dispatch('GET', '/api/sources/' + source['id'])
        self.assertTrue(detail['sections'])
        memories = self.app.dispatch('GET', '/api/memories?q=換手')['memories']
        self.assertTrue(memories)
        memory = self.app.dispatch('GET', '/api/memories/' + str(memories[0]['id']))
        self.assertTrue(memory['sources'])
        self.app.dispatch('GET', '/api/sources/' + source['id'] + '/deletion-preview')
        self.app.dispatch('DELETE', '/api/sources/' + source['id'])
        self.assertEqual(self.app.dispatch('GET', '/api/memories?q=換手')['memories'], [])
        deleted = self.app.dispatch('GET', '/api/sources/' + source['id'])
        self.assertEqual(deleted['source']['status'], 'deleted')
        self.assertNotEqual(self.upload()['id'], source['id'])

    def test_duplicate_does_not_add_memories(self):
        first = self.upload()
        count = len(self.app.dispatch('GET', '/api/memories')['memories'])
        second = self.upload()
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(count, len(self.app.dispatch('GET', '/api/memories')['memories']))

    def test_untrusted_inputs_are_rejected_before_storage(self):
        for body in ([], {'data_base64': '*invalid*'}, {'data_base64': 'YQ==', 'kind': 'command'},
                     {'data_base64': 'YQ==', 'title': ['bad']}):
            with self.subTest(body=body), self.assertRaises(APIError):
                self.app.dispatch('POST', '/api/sources', body)
        self.assertEqual(self.app.dispatch('GET', '/api/sources')['sources'], [])

    def test_unknown_paths_and_memory_ids(self):
        with self.assertRaises(APIError):
            self.app.dispatch('GET', '/api/not-a-route')
        with self.assertRaises(APIError):
            self.app.dispatch('GET', '/api/memories/not-an-id')
        with self.assertRaises((ValueError, KeyError)):
            self.app.dispatch('GET', '/api/experiments/..%2F..%2Fprivate')

    def test_evidence_requires_real_catalog_account(self):
        self.upload()
        memory_id = self.app.dispatch('GET', '/api/memories')['memories'][0]['id']
        with self.assertRaises((ValueError, KeyError)):
            self.app.dispatch('POST', f'/api/memories/{memory_id}/evidence', {
                'experiment_id': '../invented', 'verdict': 'support', 'summary': 'fake'})
        self.assertEqual(self.app.dispatch('GET', f'/api/memories/{memory_id}')['evidence'], [])

    def test_real_experiment_annotation_and_deleted_source_tombstone(self):
        source = self.upload()
        memory_id = self.app.dispatch('GET', '/api/memories')['memories'][0]['id']
        experiment = self.app.dispatch('GET', '/api/experiments')['experiments'][0]
        result = self.app.dispatch('POST', f'/api/memories/{memory_id}/evidence', {
            'experiment_id': experiment['id'], 'verdict': 'inconclusive', 'summary': '只有歷史觀察，尚無法判定。'})
        self.assertTrue(result)
        from urllib.parse import quote
        route = '/api/experiments/' + quote(experiment['id'], safe='')
        before = self.app.dispatch('GET', route)
        self.assertTrue(before['knowledge_evidence'])
        self.app.dispatch('DELETE', '/api/sources/' + source['id'])
        after = self.app.dispatch('GET', route)
        self.assertEqual(before['curve'], after['curve'])
        self.assertEqual(before['metrics'], after['metrics'])
        self.assertNotIn('只有歷史觀察', str(after['knowledge_evidence']))
        self.assertNotIn('換手會產生成本', str(after['knowledge_evidence']))


class LocalTransportTests(unittest.TestCase):
    def test_cross_origin_and_rebinding_are_rejected(self):
        for headers in ({'Host': 'evil.example:8765'},
                        {'Host': '127.0.0.1:8765', 'Origin': 'https://evil.example'},
                        {'Host': 'localhost:8765', 'Origin': 'null'}):
            with self.subTest(headers=headers), self.assertRaises(APIError) as caught:
                validate_request(headers, 8765, 'GET', 'secret')
            self.assertEqual(caught.exception.status, 403)

    def test_mutations_require_matching_token_and_json(self):
        headers = {'Host': '127.0.0.1:8765', 'Origin': 'http://127.0.0.1:8765'}
        for method in ('POST', 'DELETE'):
            with self.assertRaises(APIError):
                validate_request(headers, 8765, method, 'secret')
            with self.assertRaises(APIError):
                validate_request({**headers, 'X-EW-CSRF': 'secret'}, 8765, method, 'secret')
            validate_request({**headers, 'X-EW-CSRF': 'secret', 'Content-Type': 'application/json'},
                             8765, method, 'secret')

    def test_same_origin_get_is_allowed(self):
        validate_request({'Host': '127.0.0.1:8765'}, 8765, 'GET', 'secret')


if __name__ == '__main__':
    unittest.main()
