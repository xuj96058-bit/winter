"""Bounded, offline book extraction with stable, human-readable source locators."""
from html.parser import HTMLParser
from io import BytesIO
from itertools import islice
from pathlib import PurePosixPath
import re
import zipfile
import xml.etree.ElementTree as ET

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_EXPANDED_BYTES = 60 * 1024 * 1024
MAX_TEXT_CHARS = 4_000_000
MAX_SECTIONS = 4000
SECTION_CHARS = 4000


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag in ('p', 'div', 'br', 'h1', 'h2', 'h3', 'li', 'section'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
        if tag in ('p', 'div', 'h1', 'h2', 'h3', 'li', 'section'):
            self.parts.append('\n')

    def handle_data(self, text):
        if not self.hidden:
            self.parts.append(text)


def _xml(data):
    # EPUB metadata needs neither DTDs nor entity expansion.
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('EPUB metadata with DTD/entities is unsupported.')
    return ET.fromstring(data)


def _paragraphs(text):
    text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    # Iterate boundaries instead of allocating a list for every tiny paragraph
    # in a book. Numbering matches the original re.split-based locators.
    start, index = 0, 1
    for boundary in re.finditer(r'\n\s*\n', text):
        yield index, text[start:boundary.start()].strip()
        start, index = boundary.end(), index + 1
    yield index, text[start:].strip()


def _sections(text, locator, compact=False):
    pending, first, last, length = [], 0, 0, 0

    def grouped():
        suffix = str(first) if first == last else f'{first}–{last}'
        return {'locator': f'{locator} · 段落 {suffix}', 'text': '\n\n'.join(pending)}

    for index, paragraph in _paragraphs(text):
        if not paragraph:
            continue
        if compact and len(paragraph) <= SECTION_CHARS:
            if pending and length + 2 + len(paragraph) > SECTION_CHARS:
                yield grouped()
                pending, length = [], 0
            if not pending:
                first = index
            length += len(paragraph) + (2 if pending else 0)
            pending.append(paragraph)
            last = index
            continue
        if pending:
            yield grouped()
            pending, length = [], 0
        # Keep every slice of a long paragraph separate, including its short
        # tail, so the character-range locator stays exact.
        for offset in range(0, len(paragraph), SECTION_CHARS):
            suffix = f' · 段落 {index}'
            if len(paragraph) > SECTION_CHARS:
                suffix += f' · 字元 {offset + 1}–{min(offset + SECTION_CHARS, len(paragraph))}'
            yield {'locator': locator + suffix, 'text': paragraph[offset:offset + SECTION_CHARS]}
    if pending:
        yield grouped()


def _bounded_sections(pages, compact=False):
    sections = (section for locator, text in pages
                for section in _sections(text, locator, compact=compact))
    return list(islice(sections, MAX_SECTIONS + 1))


def extract_document(filename, data, *, allow_image_only_pdf=False):
    """Return {format, sections, warnings}; never execute content or call a model."""
    if not isinstance(data, bytes) or not data or len(data) > MAX_FILE_BYTES:
        raise ValueError('檔案必須非空，且不得超過 20 MiB。')
    extension = PurePosixPath(str(filename).replace('\\', '/')).suffix.lower()
    pages, warnings = [], []
    if extension in ('.txt', '.md'):
        try:
            content = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('文字檔請使用 UTF-8 編碼。') from None
        pages.append(('原文', content))
        media_type = 'text/plain' if extension == '.txt' else 'text/markdown'
    elif extension == '.pdf':
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ValueError('PDF 解析需要 pypdf；請安裝專案 requirements.txt。') from None
        try:
            reader = PdfReader(BytesIO(data))
            if reader.is_encrypted:
                raise ValueError('不支援加密 PDF，請先提供可讀取的檔案。')
            if len(reader.pages) > 2000:
                raise ValueError('PDF 超過 2000 頁上限。')
            for number, page in enumerate(reader.pages, 1):
                content = page.extract_text() or ''
                if not content.strip():
                    warnings.append(f'第 {number} 頁沒有內嵌文字，書籍原文未擷取此頁。')
                pages.append((f'第 {number} 頁', content))
        except ValueError:
            raise
        except Exception:
            raise ValueError('PDF 無法解析，請確認檔案完整且含可擷取文字。') from None
        media_type = 'application/pdf'
    elif extension == '.epub':
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                infos = archive.infolist()
                if len(infos) > 10000 or sum(i.file_size for i in infos) > MAX_EXPANDED_BYTES:
                    raise ValueError('EPUB 解壓後內容超過上限。')
                names = {i.filename for i in infos}
                if len(names) != len(infos):
                    raise ValueError('EPUB 包含重複檔案名稱。')
                container = _xml(archive.read('META-INF/container.xml'))
                rootfiles = container.findall('.//{*}rootfile')
                if not rootfiles:
                    raise ValueError('EPUB 缺少書籍目錄。')
                opf = rootfiles[0].get('full-path', '')
                package = _xml(archive.read(opf))
                manifest = {item.get('id'): item for item in package.findall('.//{*}manifest/{*}item')}
                for index, ref in enumerate(package.findall('.//{*}spine/{*}itemref'), 1):
                    item = manifest.get(ref.get('idref'))
                    if item is None:
                        raise ValueError('EPUB 章節索引不完整。')
                    href = item.get('href', '').split('#')[0]
                    # No filesystem extraction; reject path aliases and external URLs.
                    if not href or '\\' in href or ':' in href or href.startswith('/') or '..' in PurePosixPath(href).parts:
                        raise ValueError('EPUB 章節路徑無效。')
                    path = str(PurePosixPath(opf).parent / href)
                    parser = _HTMLText()
                    parser.feed(archive.read(path).decode('utf-8-sig'))
                    pages.append((f'章節 {index} · {PurePosixPath(href).name}', ''.join(parser.parts)))
        except ValueError:
            raise
        except (zipfile.BadZipFile, KeyError, ET.ParseError, UnicodeDecodeError, RuntimeError):
            raise ValueError('EPUB 無法解析，請確認為未加密且完整的 EPUB。') from None
        media_type = 'application/epub+zip'
    else:
        raise ValueError('目前支援 TXT、Markdown、PDF、EPUB。')
    if sum(len(t) for _, t in pages) > MAX_TEXT_CHARS:
        raise ValueError('解析文字超過四百萬字元上限，請分冊匯入。')
    sections = _bounded_sections(pages)
    if not sections and not (allow_image_only_pdf and extension == '.pdf' and pages):
        raise ValueError('未找到可讀取文字；掃描書籍請先完成 OCR。')
    if len(sections) > MAX_SECTIONS:
        # Preserve existing small-document locators. Large books with many
        # short paragraphs fit by grouping neighbours within the same page or
        # chapter, without dropping text or increasing the memory budget.
        sections = _bounded_sections(pages, compact=True)
        if len(sections) > MAX_SECTIONS:
            raise ValueError(f'原文分段整理後仍超過 {MAX_SECTIONS} 個片段上限，請分冊匯入。')
        warnings.append('原文含大量段落，已合併相鄰短段落為原文片段；'
                        '保留段落範圍，不跨頁或章節，未省略內容。')
    return {'format': extension[1:], 'media_type': media_type, 'sections': sections, 'warnings': warnings}
