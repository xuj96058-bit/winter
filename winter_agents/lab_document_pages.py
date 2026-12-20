"""Page-scoped PDF reading with the existing isolated, offline Winter OCR worker."""
from __future__ import annotations

from io import BytesIO
import re

from . import strategy_document as rules

_MAX_OCR = 24
_MAX_CHARS = 4_000_000
_MAX_PAGE = 100_000
_TABLE = re.compile(r"^(?:表(?:格)?\s*[一二三四五六七八九十\d]*|table\s*[\dA-Z]*)[.：:、\s]", re.I)
_FIGURE = re.compile(r"^(?:圖(?:表)?|图(?:表)?|fig(?:ure)?\.?|chart)\s*[.：:\s\d一二三四五六七八九十]", re.I)
_PRINTED = re.compile(
    r"^([^\d%|:：]{1,40}|\d{4})\s*(?:[|:：=]|\s)\s*([-−+]?\d+(?:\.\d+)?)\s*(%|bps|倍|USD)?$", re.I)
_COLS = re.compile(r"\s*\|\s*|\t+| {3,}")
_PARAMETER = re.compile(r"^(?:parameters?|rules?|field|setting|key|參數|参数|規則|规则|欄位|字段)$", re.I)
_FORMULA_KEY = re.compile(r"^(?:formula|factor|score|因子公式|公式)$", re.I)
_TABLE_KEY = re.compile(
    r"^(?:ticker|symbol|instrument|asset|security|[買买]入|[賣卖]出|進場|入場|出場|"
    r"entry|buy|sell|exit|(?:交易)?(?:標的|标的|代碼|代码)|止[盈損损蝕蚀]|停[損损利]|"
    r"本金|資金|资本|滑[點点價价]|佣金|手[續续][費费]|基[準准]|持[倉仓有]|"
    r"capital|commission|fee|stop[ -]?loss|slippage|hold|take[ -]?profit|benchmark)$", re.I)


def _ocr(reader, numbers):
    """The worker sees only selected pages. Rebind its sequential pages to the source."""
    from early_winter import document_parser
    from pypdf import PdfWriter

    if not numbers or not document_parser.worker_python().is_file():
        return {}
    writer = PdfWriter()
    for n in numbers:
        writer.add_page(reader.pages[n - 1], excluded_keys=("/Annots", "/AA"))
    subset = BytesIO()
    writer.write(subset)
    parsed = document_parser.parse_pdf(subset.getvalue())
    return {numbers[row["page"] - 1]: row for row in parsed}


def _has_marks(page):
    stream = page.get_contents()
    return bool(stream and re.search(rb"\b(?:Tj|TJ|BI|Do|S|s|f|B|b)\b", stream.get_data()))


def _tabular(page, text):
    # pypdf's ordinary mode preserves sentences but can split every cell onto
    # its own line. Recover horizontal distances only for promising pages.
    if "|" in text or "\t" in text or not text:
        return text
    if (_TABLE.search(text) or re.search(r"(?im)^(?:table |表\s*\d|parameter|參數|参数)", text)
            or len(re.findall(r"(?m)^\s*[-+]?\d[\d.,]*%?\s*$", text)) >= 2):
        try:
            layout = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False)
            if layout and sum(bool(_COLS.search(s.strip())) for s in layout.splitlines()) >= 2:
                # Do not swap in a layout transcription that lost rotated text.
                if re.sub(r"\s", "", layout) == re.sub(r"\s", "", text):
                    return layout
        except (ValueError, IndexError, KeyError, TypeError, ZeroDivisionError):
            pass
    return text


def read_pages(original: bytes, requested: set[int]):
    from pypdf import PdfReader

    if not original or len(original) > 20 * 1024 * 1024:
        raise ValueError("PDF 必須非空且不超過 20 MiB。")
    reader = PdfReader(BytesIO(original))
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 2000:
        raise ValueError("請提供未加密且不超過 2,000 頁的 PDF。")
    if requested and max(requested) > len(reader.pages):
        raise ValueError("指定頁碼不存在，請按 PDF 實際頁碼核對。")
    pages, images, warnings = {}, [], []
    total = 0
    for n in sorted(requested or range(1, len(reader.pages) + 1)):
        page = reader.pages[n - 1]
        native = (page.extract_text() or "").strip()
        total += len(native)
        if len(native) > _MAX_PAGE or total > _MAX_CHARS:
            raise ValueError(f"第 {n} 頁或所選範圍超過文字容量，請縮小頁碼範圍。")
        if page.images.keys() or (not native and _has_marks(page)):
            images.append(n)
        elif not native:
            if requested:
                warnings.append(f"第 {n} 頁為空白，請核對指定頁碼。")
            continue
        pages[n] = {"page": n, "text": _tabular(page, native), "ocr": False, "image": False}
    if len(images) > _MAX_OCR:
        warnings.append(f"所選區間有 {len(images)} 頁含圖像，一次最多辨識 {_MAX_OCR} 頁。請指定較小範圍。")
        images = []
    try:
        extra = _ocr(reader, images)
    except Exception:
        # A damaged image must not erase readable text from other chapters.
        extra = {}
    for n in images:
        page = pages[n]
        row = extra.get(n) or {}
        if not row or row.get("retryable") or row.get("parser") == "pypdf":
            warnings.append(f"第 {n} 頁離線 OCR 未完成，請檢查文件解析環境或直接貼上交易條件。")
            continue
        if any("上限" in w for w in row.get("warnings", ())):
            warnings.append(f"第 {n} 頁辨識結果遭截斷，請改用較小的頁面。")
        page["image"] = row.get("kind") in {"image", "scan"}
        # In mixed pages the worker places the recognized crop after all
        # embedded text and tables. Keep pypdf as source for the native lines.
        recognized = ""
        if row.get("parser", "").endswith("rapidocr"):
            if not page["text"]:
                recognized = row["text"]
            elif "\n\n" in row["text"]:
                recognized = row["text"].rsplit("\n\n", 1)[1]
                if re.sub(r"[\s|]", "", recognized) in re.sub(r"[\s|]", "", page["text"]):
                    recognized = ""
        if recognized.strip():
            total += len(recognized)
            if total > _MAX_CHARS:
                raise ValueError("OCR 加原文超過四百萬字元，請縮小頁碼範圍。")
            page["ocr"] = True
            page["ocr_text"] = recognized.strip()
        elif not page["text"]:
            warnings.append(f"第 {n} 頁未辨識到可用文字，請開啟原頁核對。")
    return pages, warnings


def structures(text, page):
    """Extract only printed rows, captions and labels. Never infer plot coordinates."""
    lines = [s.strip() for s in text.splitlines() if s.strip() and not rules._DIRECTIVE.search(s)]
    tables, charts, record, caption = [], [], [], ""
    body, labels_seen = [], set()
    for i, line in enumerate([*lines, ""]):
        if i in labels_seen:
            continue
        cells = [cell.strip() for cell in _COLS.split(line.strip("|"))]
        if len(cells) > 1 and (not record or len(cells) == len(record[0])):
            record.append(cells)
            continue
        if record:
            if len(record) >= 2 and (caption or _PARAMETER.match(record[0][0]) or any(
                    any(re.search(r"\d", c) for c in r) for r in record)):
                tab = dict(page=page, caption=caption[:200], rows=record[:40],
                           truncated=len(record) > 40, unresolved=False)
                tables.append(tab)
                for row in record:
                    if _PARAMETER.fullmatch(row[0]):
                        continue
                    if len(row) == 2 and _TABLE_KEY.fullmatch(row[0]) and row[1]:
                        separator = " " if rules._TRADE.fullmatch(row[0]) else ": "
                        body.append(separator.join(row))
                    elif len(row) == 2 and _FORMULA_KEY.fullmatch(row[0]) and row[1]:
                        body.append(f"{row[0]} = {row[1]}")
                    elif _PARAMETER.fullmatch(record[0][0]) and not re.fullmatch("[-: ]+", row[0]):
                        tab["unresolved"] = True
                    elif any(p.search(" ".join(row)) for p in (
                            rules._TRADE, rules._SETTING, rules._RESTRICTION, rules._FACTOR)):
                        body.append(" | ".join(row))
                caption = ""
            else:
                body.extend(" | ".join(row) for row in record)
            record = []
        if _TABLE.search(line):
            caption = line
        elif _FIGURE.search(line):
            labels, values = [], []
            for number, label in enumerate(lines[i + 1:i + 9], i + 1):
                if (len(label) > 100 or _TABLE.match(label) or _FIGURE.match(label)
                        or rules._TRADE.search(label) or rules._SETTING.search(label) or "=" in label):
                    break
                printed = _PRINTED.fullmatch(label)
                if printed:
                    values.append(dict(label=printed[1].strip(), value=printed[2], unit=printed[3] or ""))
                elif not re.fullmatch(r"[\d.,%+− -]+", label):
                    break
                labels_seen.add(number)
                labels.append(label)
            charts.append(dict(page=page, caption=line[:240], labels=labels, printed_values=values))
        elif line:
            body.append(line)
    return "\n".join(body), tables, charts
