"""Local-only OOXML fixtures. Neither Office nor a live model is needed."""
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from PIL import Image

_ENGINE = Path(__file__).resolve().parents[1] / "engine"
for directory in (_ENGINE, _ENGINE / "src"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
from early_winter import slide_reader as slides


NS = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def _rels(*rows):
    prefix = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    return ("<Relationships>" + "".join(
        f'<Relationship Id="{ident}" Target="{target}" Type="{prefix}{kind}" {mode}/>'
        for ident, target, kind, mode in rows) + "</Relationships>")


def _slide(xml):
    return f'<p:sld {NS}><p:cSld><p:spTree>{xml}</p:spTree></p:cSld></p:sld>'


def _pptx(*, extra=None, page=None, target="../media/plot.png", mode=""):
    image = BytesIO()
    Image.new("RGB", (50, 35), "#18aae0").save(image, "PNG")
    pages = {
        "ppt/presentation.xml": f'<p:presentation {NS}><p:sldIdLst><p:sldId id="42" r:id="a"/>'
                                '<p:sldId id="43" r:id="b"/></p:sldIdLst>'
                                '<p:sldSz cx="10000" cy="7500"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": _rels(("a", "/ppt/slides/slide2.xml", "slide", ""),
                                                 ("b", "slides/slide1.xml", "slide", "")),
        "ppt/slides/slide2.xml": _slide("""
            <p:grpSp><p:sp><p:txBody><a:p><a:r><a:t>纏</a:t></a:r><a:r><a:t>論</a:t></a:r></a:p>
                <a:p><a:r><a:t>筆</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp>
            <a:tbl><a:tr><a:tc><a:p><a:t>值</a:t></a:p></a:tc><a:tc><a:p><a:t>30</a:t></a:p></a:tc>
                </a:tr></a:tbl><c:chart r:id="chart"/>"""),
        "ppt/slides/slide1.xml": page or _slide(
            '<p:pic><p:blipFill><a:blip r:embed="i"/></p:blipFill></p:pic>'),
        "ppt/slides/_rels/slide2.xml.rels": _rels(("notes", "../notesSlides/notesSlide1.xml", "notesSlide", ""),
                                                  ("chart", "../charts/chart1.xml", "chart", "")),
        "ppt/slides/_rels/slide1.xml.rels": _rels(("i", target, "image", mode)),
        "ppt/notesSlides/notesSlide1.xml": f'<p:notes {NS}><p:sp><p:ph type="body"/>'
                                          '<a:p><a:t>例子</a:t></a:p></p:sp>'
                                          '<p:sp><p:ph type="ftr"/><a:p><a:t>FOOTER</a:t></a:p>'
                                          '</p:sp></p:notes>',
        "ppt/charts/chart1.xml": f'<c:chartSpace {NS}><c:ser><c:cat><c:strRef><c:strCache>'
                                 '<c:pt idx="1"><c:v>Q2</c:v></c:pt></c:strCache></c:strRef></c:cat>'
                                 '<c:val><c:numRef><c:numCache><c:pt idx="1"><c:v>-51.5</c:v></c:pt>'
                                 '</c:numCache></c:numRef></c:val></c:ser></c:chartSpace>',
        "ppt/media/plot.png": image.getvalue(),
    }
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        for key, value in (pages | (extra or {})).items():
            archive.writestr(key, value)
    return buf.getvalue()


class TestSlides(unittest.TestCase):
    def test_native_order_tables_notes_chart_and_image(self):
        body = _pptx()
        first, second = slides.read_slides(body)
        self.assertEqual((first["page"], second["page"]), (1, 2))
        for fragment in ("纏論\n筆", "值 | 30", "講者備註", "例子", "Q2", "-51.5"):
            self.assertIn(fragment, first["text"])
        self.assertNotIn("FOOTER", first["text"])
        self.assertEqual(second["text"], "")
        self.assertEqual(second["image_count"], 1)
        self.assertNotIn("沒有可擷取文字", "".join(second["warnings"]))
        self.assertNotIn("未能提取", "".join(second["warnings"]))
        with ZipFile(BytesIO(body)) as archive:
            self.assertEqual(second["images"], [{"filename": "plot.png", "data": archive.read("ppt/media/plot.png")}])

    def test_text_only_never_decodes_media_or_renders_preview(self):
        with patch.object(slides, "validate_images", side_effect=AssertionError), \
             patch.object(slides, "_preview", side_effect=AssertionError):
            first, other = slides.read_slides(_pptx(), text_only=True)
        self.assertEqual(other["image_count"], 1)
        self.assertEqual(other["images"], [])
        self.assertIn("纏論", first["text"])

    def test_page_selection_and_bounds(self):
        body = _pptx()
        self.assertEqual([r["page"] for r in slides.read_slides(body, [2, 2])], [2])
        self.assertEqual(slides.read_slides(body, []), [])
        for invalid in (0, -1, True, 3, 1.5):
            with self.assertRaises(ValueError):
                slides.read_slides(body, [invalid])

    def test_approximate_diagram_uses_original_as_separate_evidence(self):
        page = _slide("""
          <p:pic><p:blipFill><a:blip r:embed="i"/></p:blipFill>
           <p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="10000" cy="7500"/></a:xfrm></p:spPr></p:pic>
          <p:grpSp><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="10000" cy="7500"/>
            <a:chOff x="0" y="0"/><a:chExt cx="100" cy="100"/></a:xfrm></p:grpSpPr>
          <p:cxnSp><p:spPr><a:xfrm flipV="1"><a:off x="10" y="10"/><a:ext cx="80" cy="80"/></a:xfrm>
            <a:prstGeom prst="line"/><a:ln><a:tailEnd type="triangle"/></a:ln></p:spPr></p:cxnSp></p:grpSp>""")
        row, = slides.read_slides(_pptx(page=page), [2])
        self.assertTrue(row["has_drawings"])
        self.assertIn("近似", "".join(row["warnings"]))
        self.assertNotEqual(row["images"][0]["data"], row["preview"]["data"])
        with Image.open(BytesIO(row["preview"]["data"])) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.getpixel((40, 40)), (24, 170, 224))
            self.assertNotEqual(image.getpixel((640, 480)), image.getpixel((40, 40)))

    def test_remote_images_traversal_and_invalid_data(self):
        for body in (_pptx(mode='TargetMode="External"'), _pptx(target="https://example.org/test.jpg"),
                     _pptx(target="%2E%2E/../../ppt/media/plot.png"),
                     _pptx(extra={"ppt/media/plot.png": b"fake"}),
                     _pptx(target="../media/a.wmf", extra={"ppt/media/a.wmf": b"unsupported"})):
            row, = slides.read_slides(body, [2])
            self.assertFalse(row["images"])
            self.assertGreater(len(row["warnings"]), 1)

    def test_malformed_xml_and_unsafe_package_entries_rejected(self):
        xml = '<!DOCTYPE p:sld [<!ENTITY x "y">]>' + _slide("")
        for body in (b"fake", _pptx(page=xml), _pptx(page=xml.encode("utf-16")),
                     _pptx(page="<broken"), _pptx(extra={"../x": b""}),
                     _pptx(extra={"ppt/vbaProject.bin": b"macro"}),
                     _pptx(extra={"ppt/presentation.xml": "<wrong/>"})):
            with self.assertRaises(ValueError):
                slides.read_slides(body)

    def test_resource_limits(self):
        body = _pptx()
        for name in ("MAX_FILE_BYTES", "MAX_EXPANDED_BYTES", "MAX_TEXT_CHARS", "_MAX_XML", "_MAX_SLIDES"):
            with patch.object(slides, name, 1), self.assertRaises(ValueError):
                slides.read_slides(body)
        with patch.object(slides, "MAX_IMAGE_BYTES", 1):
            row, = slides.read_slides(body, [2])
            self.assertEqual(row["images"], [])
            self.assertIn("10 MiB", "".join(row["warnings"]))
