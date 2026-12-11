"""Managed source deletion, lineage and races; no API/network use."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from memory_training import memory_agent as memory
from memory_training.knowledge_store import KnowledgeStore


class KnowledgeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.path = Path(self.temp.name) / 'managed.db'
        self.store = KnowledgeStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def source(self, text='第一段經驗：突破之後觀察成交。\n\n第二段：保持不確定性。', name='book.txt'):
        return self.store.import_source(name, text.encode('utf-8'), title=name)

    def first_memory(self, source):
        return self.store.source_detail(source['id'])['memories'][0]

    def test_upload_extracts_located_raw_memories_and_legacy_search_sees_them(self):
        source = self.source()
        self.assertEqual((source['section_count'], source['memory_count']), (2, 2))
        detail = self.store.source_detail(source['id'])
        self.assertIn('段落 1', detail['sections'][0]['locator'])
        self.assertEqual(detail['memories'][0]['kind'], 'source_excerpt')
        self.assertFalse(detail['memories'][0]['approved'])
        with closing(memory.connect(self.path)) as db:
            items = memory.search(memory.snapshot(db), '突破', .5)
            self.assertTrue(items)
            self.assertEqual(items[0]['source_ids'], [source['id']])

    def test_duplicate_does_not_duplicate_notes_but_deleted_reupload_gets_new_ids(self):
        first = self.source('unique original')
        duplicate = self.source('unique original', 'another.txt')
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(first['id'], duplicate['id'])
        old_note = self.first_memory(first)['id']
        self.store.delete_source(first['id'])
        new = self.source('unique original')
        self.assertFalse(new['duplicate'])
        self.assertNotEqual(first['id'], new['id'])
        self.assertGreater(self.first_memory(new)['id'], old_note)

    def test_large_book_groups_located_memories_and_deletion_keeps_history(self):
        text = '\n\n'.join(f'原文 {i}：大型書籍測試。' for i in range(4455))
        source = self.source(text)
        detail = self.store.source_detail(source['id'])
        self.assertEqual('\n\n'.join(s['text'] for s in detail['sections']), text)
        self.assertLess(source['memory_count'], 4000)
        self.assertEqual(source['memory_count'], source['section_count'])
        note = detail['memories'][-1]
        self.assertTrue(note['locator'].endswith('4455'))
        self.assertEqual(note['source_ids'], [source['id']])
        with closing(memory.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT content FROM knowledge_sources WHERE id=?', (source['id'],)).fetchone()[0], text.encode())
        self.assertTrue(self.source(text)['duplicate'])
        self.store.add_evidence(note['id'], 'historical-experiment', 'counter', 'test evidence')
        self.store.delete_source(source['id'])
        self.assertEqual(self.store.list_memories(), [])
        tombstones = self.store.source_detail(source['id'])['sections']
        self.assertTrue(all(s['text'] == '' and s['locator'] == '來源已刪除' for s in tombstones))
        evidence = self.store.experiment_evidence('historical-experiment')[0]
        self.assertEqual(evidence['experiment_id'], 'historical-experiment')
        self.assertEqual(evidence['memory']['status'], 'deleted')

    def test_unmergeable_book_does_not_leave_partial_source_or_memories(self):
        with patch('memory_training.knowledge_import.MAX_SECTIONS', 1):
            with self.assertRaisesRegex(ValueError, '整理後仍超過'):
                self.source('字' * 4001)
        self.assertEqual(self.store.list_sources(), [])
        self.assertEqual(self.store.list_memories(), [])

    def test_transitive_mixed_memory_is_removed_but_other_book_survives(self):
        a, b = self.source('secret alpha text'), self.source('independent beta text', 'beta.txt')
        a_note, b_note = self.first_memory(a), self.first_memory(b)
        mixed = self.store.add_derived_memory('secret combined conclusion', parent_memory_ids=[a_note['id'], b_note['id']])
        descendant = self.store.add_derived_memory('secret child summary', parent_memory_ids=[mixed['id']])
        self.assertEqual(set(descendant['source_ids']), {a['id'], b['id']})
        preview = self.store.deletion_preview(a['id'])
        self.assertEqual((preview['memory_count'], preview['mixed_memory_count']), (3, 2))
        self.store.delete_source(a['id'])
        self.assertEqual([m['id'] for m in self.store.list_memories()], [b_note['id']])
        for old_id in (a_note['id'], mixed['id'], descendant['id']):
            old = self.store.memory_detail(old_id)['memory']
            self.assertEqual((old['raw'], old['status']), ('', 'deleted'))
        self.assertEqual(self.store.source_detail(b['id'])['source']['status'], 'ready')
        with self.assertRaises(ValueError):
            self.store.add_derived_memory('stale', parent_memory_ids=[mixed['id']])
        # The second source can still be deleted even though their shared
        # descendants were already tombstoned by the first deletion.
        self.store.delete_source(b['id'])
        self.assertEqual(self.store.list_memories(), [])

    def test_deleted_book_bytes_sections_cards_and_api_copies_are_removed(self):
        secret = 'unique-sensitive-string-39281'
        source = self.source(secret)
        note = self.first_memory(source)
        card = dict.fromkeys(memory.FIELDS, '')
        card.update(source_quote=secret, hypothesis='derived ' + secret)
        with closing(memory.connect(self.path)) as db:
            response = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(card)}}]}
            with patch.dict(os.environ, {'EW_PROVIDER': 'openai', 'EW_MODEL': 'mock', 'EW_API_KEY': 'fake'}), \
                 patch.object(memory, 'urlopen', return_value=io.BytesIO(json.dumps(response).encode())):
                memory.distill(db, note['id'])
        self.store.delete_source(source['id'])
        with closing(memory.connect(self.path)) as db:
            self.assertEqual(memory.snapshot(db), [])
            self.assertEqual(db.execute("SELECT count(*) FROM cards WHERE body!='{}' OR approved!=0 OR api_run_id IS NOT NULL").fetchone()[0], 0)
            self.assertIsNone(db.execute('SELECT content FROM knowledge_sources').fetchone()[0])
            self.assertNotIn(secret, '\n'.join(db.iterdump()))
        self.assertNotIn(secret.encode(), self.path.read_bytes())

    def test_manual_evidence_retains_experiment_id_but_clears_interpretation(self):
        source = self.source('private source')
        note = self.first_memory(source)
        self.store.add_evidence(note['id'], 'immutable-experiment-42', 'support', 'private source explains loss')
        self.assertEqual(self.store.deletion_preview(source['id'])['experiment_count'], 1)
        result = self.store.delete_source(source['id'])
        self.assertTrue(result['historical_data_preserved'])
        relation = self.store.experiment_evidence('immutable-experiment-42')[0]
        self.assertEqual(relation['experiment_id'], 'immutable-experiment-42')
        self.assertEqual(relation['relation'], 'manual_evidence')
        self.assertEqual(relation['summary'], '')
        self.assertTrue(relation['deleted_at'])
        self.assertEqual(relation['memory']['status'], 'deleted')

    def test_repeated_delete_is_idempotent_and_does_not_adopt_tombstones(self):
        source = self.source('remove me')
        self.store.delete_source(source['id'])
        again = self.store.delete_source(source['id'])
        self.assertTrue(again['already_deleted'])
        reopened = KnowledgeStore(self.path)
        self.assertEqual(len(reopened.list_sources()), 1)
        self.assertEqual(reopened.list_memories(), [])

    def test_job_cannot_write_after_source_deletion(self):
        source = self.source('sensitive book')
        note = self.first_memory(source)
        job = self.store.begin_job(memory_ids=[note['id']])
        self.assertEqual(self.store.deletion_preview(source['id'])['active_job_count'], 1)
        self.store.delete_source(source['id'])
        with self.assertRaisesRegex(ValueError, '作廢'):
            self.store.complete_job(job['id'], 'late sensitive result')
        self.assertEqual(self.store.list_memories(), [])
        with closing(memory.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT status FROM knowledge_jobs').fetchone()[0], 'cancelled')

    def test_successful_job_records_transitive_provenance(self):
        source = self.source('market observation')
        note = self.first_memory(source)
        job = self.store.begin_job(memory_ids=[note['id']])
        result = self.store.complete_job(job['id'], 'new unverified hypothesis')
        self.assertEqual(result['source_ids'], [source['id']])
        self.assertEqual(self.store.memory_detail(result['id'])['parents'][0]['id'], note['id'])

    def test_unrelated_source_deletion_does_not_strand_job(self):
        a = self.source('unrelated alpha')
        b = self.source('beta job context', 'beta.txt')
        job = self.store.begin_job(memory_ids=[self.first_memory(b)['id']])
        self.store.delete_source(a['id'])
        result = self.store.complete_job(job['id'], 'beta-only hypothesis')
        self.assertEqual(result['source_ids'], [b['id']])
        with closing(memory.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT status FROM knowledge_jobs WHERE id=?',(job['id'],)).fetchone()[0],'complete')

    def test_distillation_response_arriving_after_delete_is_discarded(self):
        source = self.source('private note')
        note = self.first_memory(source)
        card = {**dict.fromkeys(memory.FIELDS, ''), 'source_quote': 'private note'}
        def delayed(*args):
            self.store.delete_source(source['id'])
            return card, None
        with closing(memory.connect(self.path)) as db, patch.object(memory, 'ask_json', side_effect=delayed):
            with self.assertRaisesRegex(ValueError, 'Knowledge changed'):
                memory.distill(db, note['id'])
            self.assertEqual(db.execute('SELECT count(*) FROM cards').fetchone()[0], 0)

    def test_api_response_after_delete_is_never_logged(self):
        source = self.source('sensitive network input')
        note = self.first_memory(source)
        def delayed(*args, **kwargs):
            self.store.delete_source(source['id'])
            return io.BytesIO(json.dumps({'choices': [{'finish_reason':'stop', 'message':{'content':'{"private":"copy"}'}}]}).encode())
        with closing(memory.connect(self.path)) as db, \
             patch.dict(os.environ, {'EW_PROVIDER':'openai','EW_MODEL':'mock','EW_API_KEY':'fake'}), \
             patch.object(memory, 'urlopen', side_effect=delayed):
            with self.assertRaisesRegex(ValueError, 'Knowledge changed'):
                memory.ask_json(db, 'test', {'note_id':note['id'], 'raw':note['raw']})
            self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)

    def test_stale_payload_is_rejected_before_network(self):
        source = self.source('old context')
        note = self.first_memory(source)
        with closing(memory.connect(self.path)) as db:
            payload = memory.KnowledgePayload({'note_id':note['id'], 'raw':note['raw']}, memory.knowledge_revision(db))
            self.store.delete_source(source['id'])
            with patch.object(memory, 'urlopen') as api, self.assertRaises(ValueError):
                memory.ask_json(db, 'test', payload)
            api.assert_not_called()
            # Even a caller without a generation token cannot send a dead note.
            with patch.object(memory, 'urlopen') as api, self.assertRaisesRegex(ValueError, 'deleted'):
                memory.ask_json(db, 'test', dict(payload))
            api.assert_not_called()

    def test_sql_guard_prevents_late_card_resurrection(self):
        source = self.source('tombstone')
        note = self.first_memory(source)
        self.store.delete_source(source['id'])
        with closing(memory.connect(self.path)) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO cards(note_id,body) VALUES(?,?)', (note['id'], '{}'))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE notes SET raw=? WHERE id=?', ('resurrect', note['id']))

    def test_card_tombstone_prevents_id_reuse_and_stale_approval(self):
        source = self.source('original secret note')
        note = self.first_memory(source)
        card = {**dict.fromkeys(memory.FIELDS, ''), 'source_quote': note['raw']}
        with closing(memory.connect(self.path)) as db, patch.object(memory,'ask_json',return_value=(card,None)):
            old_id = memory.distill(db,note['id'])['card_id']
            memory.approve(db,old_id)
        self.store.delete_source(source['id'])
        self.assertIsNone(self.store.memory_detail(note['id'])['memory']['card_id'])
        second = self.source('new independent note','second.txt')
        second_note = self.first_memory(second)
        card['source_quote'] = second_note['raw']
        with closing(memory.connect(self.path)) as db, patch.object(memory,'ask_json',return_value=(card,None)):
            new_id = memory.distill(db,second_note['id'])['card_id']
            self.assertGreater(new_id,old_id)
            with self.assertRaises(sqlite3.IntegrityError):
                memory.approve(db,old_id)
            report = Path(self.temp.name)/'stale-evidence.json'
            report.write_text(json.dumps({'card_id':old_id,'verdict':'support','source':'old','summary':'must fail'}),encoding='utf-8')
            with self.assertRaises(ValueError):
                memory.feedback(db,report)
            self.assertEqual(db.execute('SELECT approved FROM cards WHERE id=?',(new_id,)).fetchone()[0],0)

    def test_late_improvement_never_writes_deleted_snapshot(self):
        source = self.source('alpha bravo charlie delta echo foxtrot')
        note = self.first_memory(source)
        folder = Path(self.temp.name)
        dev = [{'query': word, 'relevant_ids': [note['id']]} for word in ('alpha','bravo','charlie')]
        holdout = [{'query': word, 'relevant_ids': [note['id']]} for word in ('delta','echo','foxtrot')]
        (folder/'dev.json').write_text(json.dumps(dev),encoding='utf-8')
        (folder/'holdout.json').write_text(json.dumps(holdout),encoding='utf-8')
        def delayed(*args):
            self.store.delete_source(source['id'])
            return {'raw_weight':0, 'reason':'stale secret reasoning'}, None
        with closing(memory.connect(self.path)) as db, patch.object(memory,'ask_json',side_effect=delayed):
            with self.assertRaisesRegex(ValueError,'Knowledge changed'):
                memory.improve(db,folder/'dev.json',folder/'holdout.json')
            self.assertNotIn('stale secret reasoning','\n'.join(db.iterdump()))
            self.assertEqual(db.execute("SELECT count(*) FROM runs WHERE kind='improve'").fetchone()[0],0)

    def test_legacy_notes_and_api_history_are_adopted_without_new_note_ids(self):
        path = Path(self.temp.name) / 'legacy.db'
        note_file = Path(self.temp.name) / 'legacy.txt'
        note_file.write_text('legacy private note', encoding='utf-8')
        with closing(memory.connect(path)) as db:
            ident = memory.add_note(db, note_file)['note_id']
            with db:
                run_id = memory.log(db, 'api', {'response': 'legacy private note'})
                db.execute('INSERT INTO cards(note_id,body,api_run_id) VALUES(?,?,?)', (ident, '{}', run_id))
                memory.log(db, 'improve', {'snapshot':memory.snapshot(db), 'promoted':True})
                memory.set_state(db, 'raw_weight', 0)
        store = KnowledgeStore(path)
        self.assertEqual(store.list_memories()[0]['id'], ident)
        store.delete_source(store.list_sources()[0]['id'])
        with closing(memory.connect(path)) as db:
            self.assertNotIn('legacy private note', '\n'.join(db.iterdump()))
            self.assertEqual(memory.get_state(db, 'raw_weight'), .5)

    def test_unbound_failed_legacy_api_response_is_conservatively_scrubbed(self):
        path = Path(self.temp.name) / 'old-orphan.db'
        note_file = Path(self.temp.name) / 'legacy.txt'
        note_file.write_text('orphan-secret-book-text',encoding='utf-8')
        with closing(memory.connect(path)) as db:
            memory.add_note(db,note_file)
            with db:
                orphan = memory.log(db,'api',{'provider':'old-provider','request_hash':'hash',
                    'response':{'choices':[{'message':{'content':'orphan-secret-book-text'}}]}})
                unrelated = memory.log(db,'numerical_evaluation',{'experiment_id':'kept', 'return':0.12})
                modern = memory.log(db,'api',{'source_ids':[], 'response':{'ok':'unrelated modern response'}})
        store = KnowledgeStore(path)
        source = store.list_sources()[0]
        self.assertEqual(store.deletion_preview(source['id'])['unattributed_legacy_api_count'],1)
        result = store.delete_source(source['id'])
        self.assertEqual(result['privacy_cleanup'],{'unattributed_legacy_api_count':1,'attribution':'unknown'})
        with closing(memory.connect(path)) as db:
            self.assertNotIn('orphan-secret-book-text','\n'.join(db.iterdump()))
            redaction = json.loads(db.execute('SELECT body FROM runs WHERE id=?',(orphan,)).fetchone()[0])
            self.assertTrue(redaction['legacy_response_removed'])
            self.assertEqual(redaction['attribution'],'unknown')
            self.assertEqual(json.loads(db.execute('SELECT body FROM runs WHERE id=?',(unrelated,)).fetchone()[0])['return'],0.12)
            self.assertIn('unrelated modern response',db.execute('SELECT body FROM runs WHERE id=?',(modern,)).fetchone()[0])

    def test_raw_weight_reset_and_unrelated_history_is_preserved(self):
        source = self.source('book-specific insight')
        with closing(memory.connect(self.path)) as db, db:
            affected = memory.log(db, 'improve', {'snapshot':memory.snapshot(db), 'promoted':True})
            unrelated = memory.log(db, 'unrelated', {'number':42})
            memory.set_state(db, 'raw_weight', 0)
        self.store.delete_source(source['id'])
        with closing(memory.connect(self.path)) as db:
            self.assertEqual(memory.get_state(db, 'raw_weight'), .5)
            self.assertEqual(json.loads(db.execute('SELECT body FROM runs WHERE id=?',(unrelated,)).fetchone()[0]), {'number':42})
            self.assertTrue(json.loads(db.execute('SELECT body FROM runs WHERE id=?',(affected,)).fetchone()[0])['source_deleted'])

    def test_idle_legacy_wal_is_converted_before_managing_content(self):
        legacy = Path(self.temp.name)/'wal.db'
        with closing(memory.connect(legacy)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        store = KnowledgeStore(legacy)
        source = store.import_source('book.txt',b'legacy WAL private text')
        store.delete_source(source['id'])
        with closing(memory.connect(legacy)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0],'delete')
        self.assertFalse(Path(str(legacy)+'-wal').exists())
        self.assertNotIn(b'legacy WAL private text',legacy.read_bytes())


if __name__ == '__main__':
    unittest.main()
