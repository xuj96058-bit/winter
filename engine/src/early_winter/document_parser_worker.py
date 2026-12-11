"""Isolated CPU parser. Input is a PDF on stdin; stdout is one JSON object per page."""
from __future__ import annotations

from contextlib import redirect_stdout
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import re
import sys
import tempfile


def _offline(event, _args):
    if event in {"socket.getaddrinfo", "socket.connect", "subprocess.Popen"}:
        raise PermissionError("Document parsing runs locally without network or subprocesses.")


def _rows(result):
    # Keep values sharing a baseline on one row; preserve gaps for the reader.
    items = []
    for box, text in zip(result.boxes if result.boxes is not None else (), result.txts or ()):
        ymin, ymax = min(p[1] for p in box), max(p[1] for p in box)
        items.append(((ymin + ymax) / 2, min(p[0] for p in box), max(1, ymax - ymin),
                      max(p[0] for p in box), text))
    grouped = []
    for cy, x, height, right, value in sorted(items):
        if not grouped or abs(cy - grouped[-1][0]) > 0.45 * min(height, grouped[-1][1]):
            grouped.append((cy, height, []))
        grouped[-1][2].append((x, right, value))
    lines = []
    for _, height, row in grouped:
        parts, previous_right = [], None
        for x, right, value in sorted(row):
            if previous_right is not None:
                parts.append(" | " if x - previous_right > height * 1.2 else " ")
            parts.append(value)
            previous_right = right
        lines.append("".join(parts))
    return lines


@lru_cache(maxsize=1)
def _ocr_parser():
    from raganything.parser import PaddleOCRParser
    from rapidocr import RapidOCR

    # The adapter swaps the inference engine for Paddle's recognition models.
    # RAG-Anything's parser still owns parse_image, result normalization and page_idx.
    detector = RapidOCR(params={
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Global.log_level": "error",
    })

    class OnnxRecognition:
        def predict(self, source):
            return {"rec_texts": _rows(detector(source))}

    class LocalParser(PaddleOCRParser):
        def _get_ocr(self, lang=None):
            return OnnxRecognition()

    return LocalParser()


def _table_rows(page):
    rendered = []
    for table in page.extract_tables():
        rows = [[re.sub(r"\s+", " ", cell or "").strip() for cell in row] for row in table]
        if len(rows) >= 2 and max((sum(bool(cell) for cell in row) for row in rows), default=0) >= 2:
            rendered.extend(" | ".join(row) for row in rows)
    return rendered


def _image_areas(page):
    area = max(1.0, page.width * page.height)
    areas = []
    for image in page.images:
        bbox = (max(page.bbox[0], image["x0"]), max(page.bbox[1], image["top"]),
                min(page.bbox[2], image["x1"]), min(page.bbox[3], image["bottom"]))
        width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if width > 0 and height > 0 and width * height >= area * 0.015 and bbox not in areas:
            areas.append(bbox)
    return areas


def _parse_page(page):
    number = page.page_number
    warnings = []
    layout = page.extract_text(layout=True, x_density=5, y_density=12) or ""
    lines = [" ".join(re.sub(r" {3,}", " | ", line.strip()).split())
             for line in layout.splitlines() if line.strip()]
    text = "\n".join(lines)
    tables = _table_rows(page)
    if tables:
        text += "\n\n" + "\n".join(tables)
    aligned_rows = sum(line.count(" | ") >= 2 and bool(re.search(r"\d", line)) for line in lines)
    kind = "table" if tables or aligned_rows >= 2 else "text"
    recognized = []
    areas = _image_areas(page)
    if not lines:
        areas = [page.bbox]
    vector_plot = len(page.curves) >= 4 or (len(page.rects) >= 8 and not tables)
    if areas or vector_plot:
        if kind != "table":
            kind = "scan" if not lines else "image"
    retryable = False
    ocr_attempted = False
    for bbox in areas:
        try:
            crop = page if bbox == page.bbox else page.crop(bbox)
            # Specify resolution from the original page. pdfplumber may rasterize
            # the complete original before cropping, even for a small figure.
            resolution = min(180, 72 * 2000 / max(page.width, page.height, 1))
            image = crop.to_image(resolution=resolution).original
            with tempfile.TemporaryDirectory() as work:
                path = Path(work) / "figure.png"
                image.save(path, format="PNG")
                blocks = _ocr_parser().parse_image(path, page_idx=number - 1)
            ocr_attempted = True
            for block in blocks:
                line = block.get("text", "").strip()
                if line and line not in recognized and line not in text:
                    recognized.append(line)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            warnings.append(f"本機 OCR 未完成（{type(exc).__name__}），請開啟原頁核對圖表。")
            retryable = True
            break
    if recognized:
        text += "\n\n" + "\n".join(recognized)
    if kind in {"image", "scan"} or areas:
        warnings.append("圖中標籤按其版面位置讀取。核對原圖的圖例、刻度、單位與對應資料列；"
                        "僅憑文字讀取順序無法確定不同高度的數字各屬於哪根柱或哪條線。")
    if len(text) > 100_000:
        warnings.append("此頁文字超過索引上限；完整內容請查看原頁。")
    return {"page": number, "text": text.strip()[:100_000], "kind": kind,
            "parser": "pdfplumber+raganything/rapidocr" if ocr_attempted else "pdfplumber",
            "warnings": warnings, "retryable": retryable}


def main():
    sys.addaudithook(_offline)
    out = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        import pdfplumber
        if sys.argv[1:] == ["--check"]:
            from PIL import Image, ImageDraw, ImageFont
            with tempfile.TemporaryDirectory() as directory:
                page = Image.new("RGB", (650, 110), "white")
                ImageDraw.Draw(page).text((25, 20), "WINTER 2026", fill="black",
                                          font=ImageFont.load_default(size=52))
                path = Path(directory) / "ocr-check.png"
                page.save(path)
                blocks = _ocr_parser().parse_image(path, page_idx=0)
            if "2026" not in " ".join(block["text"] for block in blocks):
                raise ValueError("Local OCR self-check did not recognize the test image.")
            out.write(b"Local RAG-Anything OCR verified.\n")
            return
        body = sys.stdin.buffer.read(20 * 1024 * 1024 + 1)
        if len(body) > 20 * 1024 * 1024:
            raise ValueError("PDF is larger than the document library limit.")
        with pdfplumber.open(BytesIO(body)) as doc:
            for page in doc.pages:
                try:
                    item = _parse_page(page)
                    out.write(json.dumps(item, ensure_ascii=True).encode("ascii") + b"\n")
                    out.flush()
                except Exception:
                    # The caller recovers just this page from the original, with a warning.
                    continue
                finally:
                    page.close()


if __name__ == "__main__":
    main()
