"""Revisioned book memory editing and learning; isolated databases, no network."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from memory_training import memory_agent as memory
from memory_training.knowledge_store import KnowledgeStore


class KnowledgeEditingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.path = Path(self.temp.name) / 'editing.db'
        self.store = KnowledgeStore(self.path)
        self.book = self.store.import_source('book.txt', '原文第一段。\n\n原文第二段。'.encode(), '一本書')
        self.note = self.store.source_detail(self.book['id'])['memories'][0]

    def tearDown(self):
        self.temp.cleanup()

    def learn(self, note_id, label='understanding'):
        ticket = self.store.begin_memory_learning(note_id)
        self.store.complete_memory_learning(ticket, {'summary': label, 'source_quote': ticket['text']}, {'provider': 'mock', 'model': 'mock-model'})
        return ticket

    def summarize(self, book_id=None, text='book understanding'):
        ticket = self.store.begin_source_summary(book_id or self.book['id'])
        self.store.complete_source_summary(ticket, {'summary': text})
        return ticket

    def test_edit_preserves_original_and_file_but_changes_current_search(self):
        before = self.store.source_detail(self.book['id'])
        changed = self.store.update_memory(self.note['id'], '使用者改寫的最新記憶', '我的標題', self.note['revision'])
        after = self.store.source_detail(self.book['id'])
        self.assertEqual(before['sections'], after['sections'])
        self.assertEqual(changed['revision'], 2)
        self.assertTrue(changed['edited'])
        self.assertEqual(changed['title'], '我的標題')
        self.assertEqual(self.store.list_memories('我的標題')[0]['id'], self.note['id'])
        self.assertEqual(self.store.list_memories('原文第一段'), [])
        with closing(memory.connect(self.path)) as db:
            self.assertIn('原文第一段', db.execute('SELECT content FROM knowledge_sources WHERE id=?', (self.book['id'],)).fetchone()[0].decode())
            values = {v['id']: v['raw'] for v in memory.snapshot(db)}
            self.assertEqual(values[self.note['id']], changed['text'])

    def test_additions_belong_to_book_and_follow_original_order(self):
        added = self.store.add_memory(self.book['id'], '使用者補充', '補充標題')
        detail = self.store.source_detail(self.book['id'])
        self.assertEqual(added['kind'], 'user_added')
        self.assertEqual(added['source_ids'], [self.book['id']])
        self.assertEqual(added['learning']['status'], 'pending')
        self.assertEqual(detail['memories'][-1]['id'], added['id'])
        self.assertEqual(len(detail['sections']), 2)
        self.assertEqual(detail['source']['learning']['total_count'], 3)
        ticket = self.store.begin_memory_learning(added['id'])
        self.assertEqual(ticket['kind'], 'user_added')

    def test_optimistic_revision_conflict_does_not_overwrite_or_delete(self):
        self.store.update_memory(self.note['id'], 'first edit', expected_revision=1)
        with self.assertRaisesRegex(ValueError, '其他操作'):
            self.store.update_memory(self.note['id'], 'stale edit', expected_revision=1)
        with self.assertRaisesRegex(ValueError, '其他操作'):
            self.store.delete_memory(self.note['id'], expected_revision=1)
        self.assertEqual(self.store.memory_detail(self.note['id'])['memory']['text'], 'first edit')

    def test_unchanged_save_is_noop_and_preserves_ready_learning(self):
        self.learn(self.note['id'])
        result = self.store.update_memory(self.note['id'], self.note['text'], '', 1)
        self.assertEqual(result['revision'], 1)
        self.assertEqual(result['learning']['status'], 'ready')

    def test_edit_marks_understanding_and_book_summary_stale(self):
        self.learn(self.note['id'])
        self.summarize()
        item = self.store.update_memory(self.note['id'], 'new text', expected_revision=1)
        self.assertEqual(item['learning']['status'], 'stale')
        self.assertEqual(item['learning']['revision'], 1)
        self.assertEqual(item['learning']['body']['summary'], 'understanding')
        source = self.store.source_detail(self.book['id'])['source']
        self.assertEqual(source['learning']['status'], 'stale')
        self.assertEqual(source['learning']['ready_count'], 0)
        self.assertEqual(self.store.list_memories('understanding'), [])
        ticket = self.store.begin_memory_learning(self.note['id'])
        self.assertTrue(ticket['edited'])

    def test_late_memory_result_after_edit_is_discarded(self):
        ticket = self.store.begin_memory_learning(self.note['id'])
        self.store.update_memory(self.note['id'], 'changed meanwhile', expected_revision=1)
        with self.assertRaisesRegex(ValueError, '作廢'):
            self.store.complete_memory_learning(ticket, {'summary': 'obsolete'})
        self.assertFalse(self.store.fail_memory_learning(ticket, 'stale error'))
        self.assertNotIn('obsolete', str(self.store.memory_detail(self.note['id'])))

    def test_duplicate_learning_start_invalidates_earlier_request(self):
        earlier = self.store.begin_memory_learning(self.note['id'])
        latest = self.store.begin_memory_learning(self.note['id'])
        with self.assertRaises(ValueError):
            self.store.complete_memory_learning(earlier, {'summary': 'late'})
        self.store.complete_memory_learning(latest, {'summary': 'latest'})
        self.assertEqual(self.store.memory_detail(self.note['id'])['memory']['learning']['body']['summary'], 'latest')

    def test_failed_learning_preserves_saved_edit_and_can_retry(self):
        self.store.update_memory(self.note['id'], 'saved without model', expected_revision=1)
        ticket = self.store.begin_memory_learning(self.note['id'])
        self.assertTrue(self.store.fail_memory_learning(ticket, 'API 暫時無法完成'))
        item = self.store.memory_detail(self.note['id'])['memory']
        self.assertEqual(item['text'], 'saved without model')
        self.assertEqual(item['learning']['status'], 'error')
        self.learn(self.note['id'])
        self.assertEqual(self.store.memory_detail(self.note['id'])['memory']['learning']['status'], 'ready')

    def test_summary_only_receives_current_ready_memories_and_coverage(self):
        self.learn(self.note['id'])
        ticket = self.store.begin_source_summary(self.book['id'])
        self.assertEqual((ticket['ready_count'], ticket['total_count']), (1, 2))
        self.assertEqual([n['id'] for n in ticket['memories']], [self.note['id']])
        self.store.complete_source_summary(ticket, {'summary': 'partial'})
        state = self.store.source_detail(self.book['id'])['source']['learning']
        self.assertEqual((state['status'], state['ready_count'], state['total_count']), ('ready', 1, 2))

    def test_zero_ready_summary_remains_pending(self):
        self.summarize(text='尚未生成理解')
        state = self.store.source_detail(self.book['id'])['source']['learning']
        self.assertEqual(state['status'], 'pending')
        self.assertEqual(state['ready_count'], 0)

    def test_summary_ticket_is_invalidated_by_add_edit_delete_and_relearning(self):
        self.learn(self.note['id'])
        for mutate in (
            lambda: self.store.add_memory(self.book['id'], 'new memory'),
            lambda: self.store.update_memory(self.note['id'], 'changed'),
            lambda: self.store.begin_memory_learning(self.note['id']),
            lambda: self.store.delete_memory(self.note['id']),
        ):
            ticket = self.store.begin_source_summary(self.book['id'])
            mutate()
            with self.assertRaises(ValueError):
                self.store.complete_source_summary(ticket, {'summary': 'stale summary'})
            self.assertFalse(self.store.fail_source_summary(ticket, 'obsolete error'))

    def test_summary_update_does_not_invalidate_independent_memory_ticket(self):
        ticket = self.store.begin_memory_learning(self.note['id'])
        self.summarize()
        self.assertTrue(self.store.validate_learning_ticket(ticket))
        self.store.complete_memory_learning(ticket, {'summary': 'still current'})

    def test_unrelated_book_change_does_not_invalidate_memory_or_summary(self):
        second = self.store.import_source('second.txt', b'unrelated original')
        ticket = self.store.begin_memory_learning(self.note['id'])
        summary = self.store.begin_source_summary(self.book['id'])
        self.store.delete_source(second['id'])
        self.assertTrue(self.store.validate_learning_ticket(ticket))
        self.assertTrue(self.store.validate_learning_ticket(summary, 'source'))

    def test_delete_memory_preserves_original_but_cannot_be_reimported_or_learned(self):
        ticket = self.store.begin_memory_learning(self.note['id'])
        self.store.delete_memory(self.note['id'], 1)
        detail = self.store.source_detail(self.book['id'])
        self.assertEqual(detail['sections'][0]['text'], self.note['text'])
        self.assertEqual(detail['memories'][0]['status'], 'deleted')
        self.assertEqual(detail['source']['memory_count'], 1)
        duplicate = self.store.import_source('again.txt', '原文第一段。\n\n原文第二段。'.encode())
        self.assertTrue(duplicate['duplicate'])
        reopened = KnowledgeStore(self.path)
        self.assertNotIn(self.note['id'], [m['id'] for m in reopened.list_memories()])
        with self.assertRaises(ValueError):
            self.store.complete_memory_learning(ticket, {'summary': 'resurrect'})

    def test_parent_edit_invalidates_descendants_and_legacy_job(self):
        derived = self.store.add_derived_memory('derived from old', parent_memory_ids=[self.note['id']])
        child = self.store.add_derived_memory('child', parent_memory_ids=[derived['id']])
        job = self.store.begin_job(memory_ids=[child['id']])
        self.learn(child['id'])
        self.store.update_memory(self.note['id'], 'new parent', expected_revision=1)
        self.assertEqual(self.store.memory_detail(derived['id'])['memory']['status'], 'stale')
        self.assertEqual(self.store.memory_detail(child['id'])['memory']['status'], 'stale')
        with closing(memory.connect(self.path)) as db:
            self.assertNotIn(child['id'], [m['id'] for m in memory.snapshot(db)])
            with patch.object(memory, 'ask_json') as model, self.assertRaises(ValueError):
                memory.distill(db, child['id'])
            model.assert_not_called()
        with self.assertRaisesRegex(ValueError, '作廢'):
            self.store.complete_job(job['id'], 'late old derivation')

    def test_source_only_legacy_job_is_cancelled_when_a_memory_changes(self):
        job = self.store.begin_job(source_ids=[self.book['id']])
        self.store.update_memory(self.note['id'], 'book knowledge changed')
        with self.assertRaisesRegex(ValueError, '作廢'):
            self.store.complete_job(job['id'], 'old whole-book understanding')

    def test_deleted_parent_clears_derived_understanding_and_mixed_book_summary(self):
        second = self.store.import_source('second.txt', b'independent text')
        other = self.store.source_detail(second['id'])['memories'][0]
        derived = self.store.add_derived_memory('combined', parent_memory_ids=[self.note['id'], other['id']])
        self.learn(derived['id'], 'private combined understanding')
        self.summarize(second['id'], 'private combined understanding')
        result = self.store.delete_memory(self.note['id'])
        self.assertEqual(set(result['affected_sources']), {self.book['id'], second['id']})
        self.assertEqual(self.store.memory_detail(derived['id'])['memory']['learning']['body'], {})
        self.assertEqual(self.store.source_detail(second['id'])['source']['learning']['body'], {})
        self.assertEqual(self.store.memory_detail(other['id'])['memory']['status'], 'active')

    def test_full_source_delete_scrubs_new_tables_and_late_results(self):
        secret = 'source-secret-593429'
        book = self.store.import_source('secret.txt', secret.encode(), secret)
        note = self.store.source_detail(book['id'])['memories'][0]
        self.store.update_memory(note['id'], secret + ' revised', secret)
        self.learn(note['id'], secret)
        self.summarize(book['id'], secret)
        ticket = self.store.begin_memory_learning(note['id'])
        self.store.delete_source(book['id'])
        with closing(memory.connect(self.path)) as db:
            self.assertNotIn(secret, '\n'.join(db.iterdump()))
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.store.complete_memory_learning(ticket, {'summary': secret})
        with self.assertRaises(ValueError):
            self.store.add_memory(book['id'], 'cannot add')

    def test_edited_card_cannot_be_reapproved_and_as_of_excludes_new_text(self):
        old_time = memory.utc_now()
        body = {**dict.fromkeys(memory.FIELDS, ''), 'source_quote': self.note['text']}
        with closing(memory.connect(self.path)) as db, patch.object(memory, 'ask_json', return_value=(body, None)):
            card = memory.distill(db, self.note['id'])['card_id']
            memory.approve(db, card)
        self.store.update_memory(self.note['id'], 'new knowledge after cutoff', expected_revision=1)
        with closing(memory.connect(self.path)) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                memory.approve(db, card)
            self.assertNotIn(self.note['id'], [m['id'] for m in memory.snapshot(db, old_time)])
            self.assertEqual(next(m for m in memory.snapshot(db) if m['id'] == self.note['id'])['card'], {})

    def test_historical_manual_evidence_keeps_revision_and_is_marked_changed(self):
        self.store.add_evidence(self.note['id'], 'saved-experiment', 'support', 'original observation')
        self.store.update_memory(self.note['id'], 'revised hypothesis', expected_revision=1)
        evidence = self.store.memory_detail(self.note['id'])['evidence'][0]
        self.assertEqual(evidence['summary'], 'original observation')
        self.assertEqual(evidence['memory_revision'], 1)
        self.assertTrue(evidence['memory_changed'])

    def test_invalid_learning_body_does_not_replace_prior_result(self):
        ticket = self.store.begin_memory_learning(self.note['id'])
        for body in ([], {'bad': float('nan')}, {'too_long': 'x' * 25000}):
            with self.assertRaises(ValueError):
                self.store.complete_memory_learning(ticket, body)
        self.assertTrue(self.store.validate_learning_ticket(ticket))
        self.store.complete_memory_learning(ticket, {'summary': 'valid'})

    def test_legacy_api_rejects_stale_working_payload_before_network(self):
        stale = {'note_id': self.note['id'], 'raw': self.note['text']}
        self.store.update_memory(self.note['id'], 'different current text')
        with closing(memory.connect(self.path)) as db, patch.object(memory, 'urlopen') as api:
            with self.assertRaisesRegex(ValueError, 'changed'):
                memory.ask_json(db, 'test', stale)
            api.assert_not_called()
        self.store.delete_memory(self.note['id'])
        with closing(memory.connect(self.path)) as db, patch.object(memory, 'urlopen') as api:
            with self.assertRaisesRegex(ValueError, 'deleted'):
                memory.ask_json(db, 'test', {'note_id': self.note['id']})
            api.assert_not_called()


if __name__ == '__main__':
    unittest.main()
