"""Assistant visual readers use only in-memory fixtures and optional local models."""
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from early_winter import document_parser, visual_ocr


def blank(fmt="PNG"):
    buf = BytesIO()
    Image.new("RGB", (240, 90), "white").save(buf, format=fmt)
    return {"filename": f"private-name.{fmt.lower()}", "data": buf.getvalue()}


def pdf():
    buf = BytesIO()
    canvas = Canvas(buf, pagesize=(720, 260), invariant=1)
    for year in ("2026", "2025"):
        canvas.setFont("Helvetica", 48)
        canvas.drawString(25, 100, "Winter test " + year)
        canvas.showPage()
    canvas.save()
    return buf.getvalue()


class VisualReaderTests(unittest.TestCase):
    def test_dense_columns_keep_wrapped_prose_and_common_heading_together(self):
        from early_winter.document_parser_worker import _rows

        boxes, texts = [], []
        def line(x, y, span, text):
            boxes.append(((x, y), (x+span, y), (x+span, y+14), (x, y+14)))
            texts.append(text)

        # One full-width heading crosses all gutters and must appear once.
        line(150, 10, 1300, "共同標題")
        for row in range(15):
            for col in range(4):
                line(400*col+30, 50+row*42+(col%2)*15, 340, f"第{col+1}欄第{row+1}行文字內容")
        result = SimpleNamespace(boxes=boxes, txts=texts)
        parts = visual_ocr._columns(result, 1600)
        self.assertEqual(len(parts), 4)
        self.assertCountEqual([text for part in parts for text in part.txts], texts)
        for i, part in enumerate(parts):
            entries = [row for row in _rows(part) if row != "共同標題"]
            self.assertEqual(entries, [f"第{i+1}欄第{row+1}行文字內容" for row in range(15)])

    def test_aligned_tables_sparse_charts_and_single_column_keep_baseline_order(self):
        for layout in ("table", "chart", "paragraph"):
            with self.subTest(layout=layout):
                boxes, texts = [], []
                for i in range(80):
                    left = 20 if layout == "paragraph" else i%4*400 + 20
                    right = 1580 if layout == "paragraph" else left + 350
                    y = i*16 if layout == "paragraph" else (i//4)*40
                    boxes.append(((left, y), (right, y), (right, y+14), (left, y+14)))
                    texts.append(str(i) if layout == "chart" else f"文字內容和數值{i}")
                result = SimpleNamespace(boxes=boxes, txts=texts)
                self.assertEqual(visual_ocr._columns(result, 1600), [result])

    def test_invalid_requests_are_rejected_before_ocr(self):
        with patch.object(visual_ocr, "_run") as worker:
            for numbers in (None, [], [0], [-1], [True], ["1"], [2001], [2] * 9):
                with self.assertRaises(ValueError):
                    visual_ocr.render_pdf(b"test", numbers)
            with self.assertRaises(ValueError):
                visual_ocr.render_pdf(b"", [1])
            for images in (None, ["invalid"], [{}], [dict(blank(), data=b"bad")], [blank()] * 9):
                with self.assertRaises(ValueError):
                    visual_ocr.ocr_images(images)
            self.assertEqual(visual_ocr.ocr_images([]), [])
            worker.assert_not_called()

    def test_no_file_names_or_secrets_in_command_or_worker_environment(self):
        result = SimpleNamespace(returncode=0, stdout=b"\0\0\0\x03one\0\0\0\0")
        with patch.object(document_parser, "worker_python", return_value=Path(sys.executable)), \
                patch.dict(os.environ, {"FAKE_MODEL_SECRET": "isolated", "HTTPS_PROXY": "isolated"}), \
                patch.object(subprocess, "run", return_value=result) as worker:
            self.assertEqual(visual_ocr.ocr_images([blank(), blank()]), ["one", ""])
        args, kwargs = worker.call_args
        self.assertIn("-I", args[0])
        self.assertNotIn("private-name", str(args))
        self.assertFalse({"FAKE_MODEL_SECRET", "HTTPS_PROXY"} & kwargs["env"].keys())
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["input"], blank()["data"] * 2)
        self.assertLessEqual(kwargs["timeout"], 90)

    def test_missing_worker_timeout_and_partial_results(self):
        with patch.object(document_parser, "worker_python", return_value=Path("absent-visual-worker")):
            with self.assertRaisesRegex(ValueError, "未安裝"):
                visual_ocr.ocr_images([blank()])
        with patch.object(document_parser, "worker_python", return_value=Path(sys.executable)), \
                patch.object(subprocess, "run") as run:
            run.side_effect = subprocess.TimeoutExpired("private-argument", 90)
            with self.assertRaisesRegex(ValueError, "逾時") as err:
                visual_ocr.ocr_images([blank()])
            self.assertNotIn("private-argument", str(err.exception))
            run.side_effect = None
            for data in (b"", b"\0\0\0\x02x", b"\0\0\0\0x", b"\0\0\0\x01\xff", b"\xff"*4):
                run.return_value = SimpleNamespace(returncode=0, stdout=data)
                with self.assertRaises(ValueError):
                    visual_ocr.ocr_images([blank()])
            run.return_value = SimpleNamespace(returncode=0, stdout=b"\0\0\0\x04test")
            with self.assertRaises(ValueError):
                visual_ocr.render_pdf(pdf(), [1])

    def test_offline_page_order_and_real_ocr_when_installed(self):
        if not document_parser.parser_revision().endswith(":ocr"):
            self.skipTest("Optional Winter OCR environment is unavailable")
        images = visual_ocr.render_pdf(pdf(), [2, 1])
        self.assertEqual([i["filename"].split(".")[0] for i in images], ["page-2", "page-1"])
        for image in images:
            self.assertLessEqual(len(image["data"]), 20 * 1024 * 1024 // 8)
            with Image.open(BytesIO(image["data"])) as rendered:
                self.assertIn(max(rendered.size), (1600, 1601))
        lines = visual_ocr.ocr_images([images[0], blank("JPEG"), images[1], blank("WEBP")])
        self.assertIn("2025", lines[0])
        self.assertIn("2026", lines[2])
        self.assertEqual(lines[1::2], ["", ""])
        with self.assertRaisesRegex(ValueError, "頁碼"):
            visual_ocr.render_pdf(pdf(), [3])
        with self.assertRaisesRegex(ValueError, "PDF"):
            visual_ocr.render_pdf(b"not a PDF", [1])


if __name__ == "__main__":
    unittest.main()
