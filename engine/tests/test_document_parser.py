from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from early_winter import document_parser


def sample_filing():
    body = BytesIO()
    pdf = canvas.Canvas(body, pagesize=(500, 420))
    pdf.drawString(30, 365, "Quarterly operating review.")
    pdf.showPage()
    for y in (245, 275, 305):
        pdf.line(25, y, 450, y)
    for x in (25, 215, 325, 450):
        pdf.line(x, 245, x, 305)
    for y, cells in [(286, ("USD millions", "FY2025", "FY2026")),
                     (257, ("Sales", "140", "185"))]:
        for x, cell in zip((34, 225, 335), cells):
            pdf.drawString(x, y, cell)
    pdf.showPage()
    image = Image.new("RGB", (1000, 260), color="white")
    font = ImageFont.load_default(size=42)
    draw = ImageDraw.Draw(image)
    draw.text((20, 22), "Exchange rate sensitivity", fill="black", font=font)
    draw.text((20, 115), "EPS falls 25 cents", fill="black", font=font)
    pdf.drawImage(ImageReader(image), 20, 170, 460, 120)
    pdf.showPage()
    pdf.drawString(30, 350, "Currency scenario notes")
    pdf.drawImage(ImageReader(image), 20, 170, 460, 120)
    pdf.save()
    return body.getvalue()


class DocumentParserTests(unittest.TestCase):
    @unittest.skipUnless(document_parser.parser_revision().endswith(":ocr"), "local OCR is optional")
    def test_native_table_scanned_chart_and_mixed_page(self):
        pages = document_parser.parse_pdf(sample_filing())
        self.assertEqual([item["page"] for item in pages], [1, 2, 3, 4])
        self.assertIn("operating review", pages[0]["text"])
        self.assertEqual(pages[1]["kind"], "table")
        self.assertIn("USD millions | FY2025 | FY2026", pages[1]["text"])
        self.assertIn("Sales | 140 | 185", pages[1]["text"])
        self.assertEqual([pages[2]["kind"], pages[3]["kind"]], ["scan", "image"])
        for page in pages[2:]:
            self.assertIn("raganything", page["parser"])
            self.assertIn("EPS falls 25 cents", page["text"])
            self.assertNotIn("45 cents", page["text"])
            self.assertFalse(page["retryable"])
        self.assertIn("Currency scenario", pages[3]["text"])

    def test_missing_runtime_retains_numbered_native_text(self):
        from pathlib import Path
        with patch.object(document_parser, "worker_python", return_value=Path("uninstalled")):
            pages = document_parser.parse_pdf(sample_filing())
        self.assertEqual(pages[0]["page"], 1)
        self.assertIn("operating review", pages[0]["text"])
        self.assertEqual(pages[2]["text"].strip(), "")
        self.assertTrue(pages[2]["warnings"])


if __name__ == "__main__":
    unittest.main()
