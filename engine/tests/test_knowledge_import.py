"""Book parsing is bounded, offline, and retains source locations."""
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from memory_training import knowledge_import as importer


def epub(chapters=None, spine=None):
    chapters = chapters or {'a.xhtml':'<html><body><h1>第一章</h1><p>第一段。</p></body></html>',
                            'b.xhtml':'<html><body><p>第二章內容。</p><script>hidden</script></body></html>'}
    spine = spine or list(chapters)
    data = BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('META-INF/container.xml', '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        items = ''.join(f'<item id="{name}" href="{name}" media-type="application/xhtml+xml"/>' for name in chapters)
        order = ''.join(f'<itemref idref="{name}"/>' for name in spine)
        archive.writestr('OEBPS/book.opf', f'<package><manifest>{items}</manifest><spine>{order}</spine></package>')
        for name, text in chapters.items():
            archive.writestr('OEBPS/'+name, text)
    return data.getvalue()


class ImportTests(unittest.TestCase):
    def test_utf8_bom_and_paragraph_locations(self):
        result = importer.extract_document('book.md', '\ufeff第一段。\r\n\r\n第二段。'.encode())
        self.assertEqual([s['text'] for s in result['sections']], ['第一段。','第二段。'])
        self.assertIn('段落 2', result['sections'][1]['locator'])

    def test_long_paragraph_splits_without_losing_characters(self):
        original = '文字' * 5000
        sections = importer.extract_document('book.txt', original.encode())['sections']
        self.assertEqual(''.join(s['text'] for s in sections), original)
        self.assertTrue(all(len(s['text']) <= importer.SECTION_CHARS for s in sections))

    def test_section_limit_keeps_existing_locations_then_groups_short_paragraphs(self):
        paragraphs = [f'第 {i} 段：保留原文。' for i in range(1, 4002)]
        original = importer.extract_document('book.txt', '\n\n'.join(paragraphs[:4000]).encode())
        self.assertEqual(len(original['sections']), 4000)
        self.assertEqual(original['sections'][-1]['locator'], '原文 · 段落 4000')
        result = importer.extract_document('book.txt', '\n\n'.join(paragraphs).encode())
        sections = result['sections']
        self.assertLess(len(sections), 4000)
        self.assertEqual('\n\n'.join(s['text'] for s in sections), '\n\n'.join(paragraphs))
        self.assertTrue(all(len(s['text']) <= importer.SECTION_CHARS for s in sections))
        self.assertTrue(sections[-1]['locator'].endswith('4001'))
        self.assertIn('未省略', result['warnings'][0])

    def test_grouping_counts_separators_and_keeps_normalized_unicode(self):
        with patch.object(importer, 'MAX_SECTIONS', 2), patch.object(importer, 'SECTION_CHARS', 8):
            result = importer.extract_document('book.txt', ' 甲乙丙 \r\n\r\n丁\x00戊己\r\n\r\n 庚辛壬 '.encode())
        self.assertEqual(result['sections'], [
            {'locator': '原文 · 段落 1–2', 'text': '甲乙丙\n\n丁戊己'},
            {'locator': '原文 · 段落 3', 'text': '庚辛壬'}])
        with patch.object(importer, 'MAX_SECTIONS', 2), patch.object(importer, 'SECTION_CHARS', 7):
            with self.assertRaisesRegex(ValueError, '整理後仍超過'):
                importer.extract_document('book.txt', '甲乙丙\n\n丁戊己\n\n庚辛壬'.encode())

    def test_grouping_keeps_long_paragraph_character_ranges_and_tail_separate(self):
        with patch.object(importer, 'MAX_SECTIONS', 5), patch.object(importer, 'SECTION_CHARS', 8):
            result = importer.extract_document('book.txt', ('a\n\nb\n\n' + '字' * 19 + '\n\nc\n\nd').encode())
        self.assertEqual([s['locator'] for s in result['sections']], [
            '原文 · 段落 1–2', '原文 · 段落 3 · 字元 1–8',
            '原文 · 段落 3 · 字元 9–16', '原文 · 段落 3 · 字元 17–19', '原文 · 段落 4–5'])
        self.assertEqual(''.join(s['text'] for s in result['sections'][1:4]), '字' * 19)

    def test_grouping_does_not_cross_epub_chapters(self):
        chapters = {'a.xhtml': '<p>甲</p><p>乙</p>', 'b.xhtml': '<p>丙</p><p>丁</p>'}
        with patch.object(importer, 'MAX_SECTIONS', 2):
            result = importer.extract_document('book.epub', epub(chapters))
        self.assertEqual([s['text'] for s in result['sections']], ['甲\n\n乙', '丙\n\n丁'])
        self.assertIn('章節 1 · a.xhtml', result['sections'][0]['locator'])
        self.assertIn('章節 2 · b.xhtml', result['sections'][1]['locator'])

    def test_grouping_does_not_cross_pdf_pages(self):
        try:
            import pypdf
        except ImportError:
            self.skipTest('pypdf optional dependency unavailable')
        pages = [SimpleNamespace(extract_text=lambda: '甲\n\n乙'),
                 SimpleNamespace(extract_text=lambda: '丙\n\n丁'),
                 SimpleNamespace(extract_text=lambda: '')]
        with patch.object(importer, 'MAX_SECTIONS', 2), \
             patch.object(pypdf, 'PdfReader', return_value=SimpleNamespace(is_encrypted=False, pages=pages)):
            result = importer.extract_document('book.pdf', b'parser fixture')
        self.assertEqual(result['sections'], [
            {'locator': '第 1 頁 · 段落 1–2', 'text': '甲\n\n乙'},
            {'locator': '第 2 頁 · 段落 1–2', 'text': '丙\n\n丁'}])
        self.assertTrue(any('第 3 頁' in warning for warning in result['warnings']))

    def test_unmergeable_sections_still_respect_limit(self):
        chapters = {f'{i}.xhtml': '<p>完整章節</p>' for i in range(3)}
        with patch.object(importer, 'MAX_SECTIONS', 2), self.assertRaisesRegex(ValueError, '整理後仍超過'):
            importer.extract_document('book.epub', epub(chapters))

    def test_section_collection_stops_immediately_after_limit(self):
        def sections(*args, **kwargs):
            for i in range(3):
                yield {'locator': str(i), 'text': 'text'}
            self.fail('Over-limit sections must not all be materialized.')
        with patch.object(importer, 'MAX_SECTIONS', 2), patch.object(importer, '_sections', sections):
            with self.assertRaisesRegex(ValueError, '整理後仍超過'):
                importer.extract_document('book.txt', b'text')

    def test_epub_uses_spine_order_and_ignores_scripts(self):
        result = importer.extract_document('book.epub', epub(spine=['b.xhtml','a.xhtml']))
        self.assertIn('第二章', result['sections'][0]['text'])
        self.assertIn('章節 1', result['sections'][0]['locator'])
        self.assertNotIn('hidden', str(result))

    def test_epub_expansion_limit(self):
        with patch.object(importer, 'MAX_EXPANDED_BYTES', 1), self.assertRaisesRegex(ValueError,'上限'):
            importer.extract_document('book.epub', epub())

    def test_epub_external_or_traversal_spine_path_rejected(self):
        for bad in ('../outside.xhtml', 'https://example.com/chapter.xhtml'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                importer.extract_document('book.epub', epub({bad:'<p>text</p>'}))

    def test_empty_invalid_and_unsupported_input(self):
        for name, data in [('book.txt',b''), ('book.txt',b'   '), ('book.txt',b'\xff'), ('book.exe',b'code'),('book.epub',b'bad')]:
            with self.subTest(name=name,data=data), self.assertRaises(ValueError):
                importer.extract_document(name,data)

    def test_file_and_text_limits(self):
        with patch.object(importer,'MAX_FILE_BYTES',4), self.assertRaises(ValueError):
            importer.extract_document('book.txt',b'12345')
        with patch.object(importer,'MAX_TEXT_CHARS',4), self.assertRaises(ValueError):
            importer.extract_document('book.txt',b'12345')

    def test_blank_pdf_is_reported_as_needing_ocr(self):
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest('pypdf optional dependency unavailable')
        writer = PdfWriter()
        writer.add_blank_page(width=100,height=100)
        data=BytesIO()
        writer.write(data)
        with self.assertRaisesRegex(ValueError,'OCR'):
            importer.extract_document('scan.pdf',data.getvalue())

    def test_pdf_text_keeps_page_locator_and_partial_scan_warning(self):
        try:
            from pypdf import PdfWriter
            from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        except ImportError:
            self.skipTest('pypdf optional dependency unavailable')
        writer = PdfWriter()
        page = writer.add_blank_page(width=300,height=300)
        font = DictionaryObject({NameObject('/Type'):NameObject('/Font'), NameObject('/Subtype'):NameObject('/Type1'),
                                 NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 250 Td (A test trading observation.) Tj ET')
        page[NameObject('/Contents')] = stream
        writer.add_blank_page(width=300,height=300)
        data = BytesIO()
        writer.write(data)
        result = importer.extract_document('book.pdf',data.getvalue())
        self.assertIn('test trading observation',result['sections'][0]['text'])
        self.assertIn('第 1 頁',result['sections'][0]['locator'])
        self.assertTrue(any('第 2 頁' in message for message in result['warnings']))


if __name__ == '__main__':
    unittest.main()
