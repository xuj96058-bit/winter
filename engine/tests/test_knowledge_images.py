"""Real image validation, atomic storage, association, and private deletion."""
from contextlib import closing
import hashlib
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from memory_training import knowledge_images as images
from memory_training.knowledge_store import KnowledgeStore


def picture(color='red', format='PNG', metadata=None):
    stream = io.BytesIO()
    options = {}
    if metadata:
        info = PngImagePlugin.PngInfo()
        info.add_text('private-test', metadata)
        options['pnginfo'] = info
    Image.new('RGB', (12, 9), color).save(stream, format=format, **options)
    return stream.getvalue()


def attachment(color='red', name='chart.png'):
    return {'filename': name, 'data': picture(color)}


class ImageValidationTests(unittest.TestCase):
    def test_preserves_original_bytes_and_detects_actual_format(self):
        for format, suffix, mime in [('PNG', 'png', 'image/png'), ('JPEG', 'jpg', 'image/jpeg'),
                                     ('WEBP', 'webp', 'image/webp')]:
            original = picture(format=format)
            result = images.validate_images([{'filename': 'folder/chart.' + suffix, 'data': original}])[0]
            self.assertEqual(result['data'], original)
            self.assertEqual((result['width'], result['height']), (12, 9))
            self.assertEqual(result['media_type'], mime)
            self.assertEqual(result['filename'], 'chart.' + suffix)
            self.assertEqual(result['sha256'], hashlib.sha256(original).hexdigest())

    def test_rejects_corrupt_disguised_animated_and_unsupported_images(self):
        samples = [({'filename': 'x.png', 'data': b'<script>not an image</script>'}, '無法讀取'),
                   ({'filename': 'x.jpg', 'data': picture()}, '副檔名'),
                   ({'filename': 'x.gif', 'data': picture(format='GIF')}, '僅支援'),
                   ({'filename': 'x.png', 'data': picture()[:48]}, '無法讀取')]
        animated = io.BytesIO()
        Image.new('RGB', (12, 9), 'red').save(animated, format='PNG', save_all=True,
                                             append_images=[Image.new('RGB', (12, 9), 'blue')])
        samples.append(({'filename': 'x.png', 'data': animated.getvalue()}, '靜態'))
        for sample, error in samples:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                images.validate_images([sample])

    def test_count_byte_pixel_and_decompression_bounds(self):
        with self.assertRaisesRegex(ValueError, '8 張'):
            images.validate_images([attachment()] * 9)
        with self.assertRaisesRegex(ValueError, '10 MiB'):
            images.validate_images([{'filename': 'big.png', 'data': b'x' * (images.MAX_IMAGE_BYTES + 1)}])
        sample = attachment()
        with patch.object(images, 'MAX_TOTAL_IMAGE_BYTES', len(sample['data']) * 2 - 1):
            with self.assertRaisesRegex(ValueError, '20 MiB'):
                images.validate_images([sample, sample])
        with patch.object(images, 'MAX_IMAGE_PIXELS', 100):
            with self.assertRaisesRegex(ValueError, '2500 萬'):
                images.validate_images([sample])
        with patch.object(Image, 'MAX_IMAGE_PIXELS', 100):
            with self.assertRaisesRegex(ValueError, '解析度過大'):
                images.validate_images([sample])


class ImageStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.path = Path(self.temp.name) / 'knowledge.db'
        self.store = KnowledgeStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def note(self, source):
        return self.store.source_detail(source['id'])['memories'][0]

    def test_text_and_images_stay_one_memory_and_survive_reopen(self):
        text = '作者及發布時間。\n\n依據是這兩張圖。\n\n尚待驗證。'
        uploaded = [attachment(), attachment('blue', 'second.png')]
        source = self.store.import_experience(text, '完整案例', uploaded)
        self.assertEqual((source['section_count'], source['image_count']), (1, 2))
        note = self.note(source)
        self.assertEqual(note['raw'], text)
        self.assertEqual(note['image_count'], 2)
        reopened = KnowledgeStore(self.path)
        metadata = reopened.source_images(source['id'])
        self.assertEqual([r['ordinal'] for r in metadata], [1, 2])
        self.assertTrue(all('data' not in row for row in metadata))
        originals = reopened.memory_images(note['id'], include_content=True)
        self.assertEqual([row['data'] for row in originals], [item['data'] for item in uploaded])
        ticket = reopened.begin_memory_learning(note['id'])
        self.assertEqual(ticket['images'], originals)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT text FROM knowledge_original_sections').fetchone()[0], text)
            self.assertEqual(db.execute('SELECT content FROM knowledge_sources').fetchone()[0], text.encode())

    def test_image_only_uses_explicit_system_marker_not_invented_caption(self):
        source = self.store.import_experience('', '只有圖片', [attachment()])
        self.assertEqual(self.note(source)['text'], images.IMAGE_ONLY_TEXT)
        self.assertIn('並非作者原文', self.note(source)['text'])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT content FROM knowledge_sources').fetchone()[0], b'')

    def test_dedup_depends_on_text_and_image_bytes_and_order(self):
        a, b = attachment(), attachment('blue')
        original = self.store.import_experience('相同文字', '原始', [a, b])
        duplicate = self.store.import_experience('相同文字', '另一標題', [a, b])
        reverse = self.store.import_experience('相同文字', '反轉圖片', [b, a])
        changed = self.store.import_experience('不同文字', '另一貼文', [a, b])
        text_only = self.store.import_experience('相同文字', '文字')
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(original['id'], duplicate['id'])
        self.assertEqual(len({original['id'], reverse['id'], changed['id'], text_only['id']}), 4)

    def test_plain_text_keeps_existing_paragraph_import(self):
        source = self.store.import_experience('第一段。\n\n第二段。', '文字')
        self.assertEqual(source['section_count'], 2)
        self.assertEqual(source['image_count'], 0)
        self.assertEqual(self.store.begin_memory_learning(self.note(source)['id'])['images'], [])

    def test_derived_and_user_added_memories_do_not_inherit_image_bytes(self):
        source = self.store.import_experience('原文', '來源', [attachment()])
        note = self.note(source)
        derived = self.store.add_derived_memory('推論', parent_memory_ids=[note['id']])
        added = self.store.add_memory(source['id'], '補充文字')
        for item in [derived, added]:
            self.assertEqual(item['image_count'], 0)
            self.assertEqual(self.store.memory_images(item['id'], True), [])
            self.assertEqual(self.store.begin_memory_learning(item['id'])['images'], [])

    def test_bad_image_and_failed_transaction_leave_no_partial_import(self):
        with self.assertRaises(ValueError):
            self.store.import_experience('原文', '來源', [attachment(), {'filename': 'bad.png', 'data': b'bad'}])
        with patch.object(self.store, '_new_editor_memory', side_effect=ValueError('injected storage failure')):
            with self.assertRaisesRegex(ValueError, 'injected'):
                self.store.import_experience('原文', '來源', [attachment()])
        self.assertEqual(self.store.list_sources(), [])
        self.assertEqual(self.store.list_memories(), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_images').fetchone()[0], 0)

    def test_long_text_rejected_without_splitting_images_from_context(self):
        with self.assertRaisesRegex(ValueError, '24000'):
            self.store.import_experience('文' * 24001, '來源', [attachment()])
        self.assertEqual(self.store.list_sources(), [])

    def test_source_deletion_erases_attachment_bytes_names_hash_and_stales_ticket(self):
        secret = 'PRIVATE_IMAGE_DATA_863BC770A599'
        blob = picture(metadata=secret)
        name = 'private-chart-863BC770A599.png'
        source = self.store.import_experience('這是一張圖片。', '案例', [{'filename': name, 'data': blob}])
        note = self.note(source)
        ticket = self.store.begin_memory_learning(note['id'])
        self.store.delete_source(source['id'])
        self.assertEqual(self.store.source_images(source['id'], True), [])
        self.assertEqual(self.store.memory_images(note['id'], True), [])
        with self.assertRaises(ValueError):
            self.store.complete_memory_learning(ticket, {'summary': 'late'})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_images').fetchone()[0], 0)
        database_bytes = self.path.read_bytes()
        for value in [secret.encode(), name.encode(), hashlib.sha256(blob).hexdigest().encode(), blob]:
            self.assertNotIn(value, database_bytes)

    def test_memory_deletion_removes_images_but_preserves_unrelated_source(self):
        a = self.store.import_experience('第一份', 'A', [attachment()])
        b = self.store.import_experience('第二份', 'B', [attachment('blue')])
        note = self.note(a)
        ticket = self.store.begin_memory_learning(note['id'])
        self.store.delete_memory(note['id'])
        self.assertEqual(self.store.source_images(a['id'], True), [])
        self.assertEqual(self.store.memory_images(note['id'], True), [])
        self.assertEqual(len(self.store.source_images(b['id'], True)), 1)
        with self.assertRaises(ValueError):
            self.store.validate_learning_ticket(ticket)

    def test_memory_edit_keeps_original_images_but_invalidates_old_learning(self):
        source = self.store.import_experience('原文', '來源', [attachment()])
        note = self.note(source)
        ticket = self.store.begin_memory_learning(note['id'])
        self.store.update_memory(note['id'], '使用者修訂', expected_revision=note['revision'])
        with self.assertRaises(ValueError):
            self.store.validate_learning_ticket(ticket)
        self.assertEqual(self.store.memory_images(note['id'], True)[0]['data'], attachment()['data'])


if __name__ == '__main__':
    unittest.main()
