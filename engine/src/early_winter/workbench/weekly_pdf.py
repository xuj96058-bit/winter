"""Print the same dated article, source links and calculated figures displayed in the workbench."""
from io import BytesIO

from early_winter_news.research_export import _blocks, _inline, _pdf_font, export_pdf
from ..weekly_language import language_text
from ..weekly_article import edited_blocks


def weekly_pdf(report):
    tr = language_text(report.get("output_language", "zh-Hant"))
    if report.get("publication_format") != "article-v1" and report.get("weekly_editorial", {}).get("editor") != "desk":
        return export_pdf({"output_language": report.get("output_language"), "title": report["title"], "body": report["markdown"], "as_of": report["week_end"]})

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

    font, clean = _pdf_font(pdfmetrics, TTFont, UnicodeCIDFont)
    bold = font + "Bold" if font + "Bold" in pdfmetrics.getRegisteredFontNames() else font
    stream = BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=48, rightMargin=48, topMargin=58, bottomMargin=47,
                            title=clean(report["title"]), author="Earlywinter", subject=report["week_end"])
    ink, muted, teal, purple = "#172938", "#526676", "#087F79", "#60528C"
    base = ParagraphStyle("WeeklyBody", fontName=font, fontSize=10.3, leading=17, spaceAfter=7,
                          wordWrap="CJK", textColor=colors.HexColor(ink))
    def style(name, **kwargs):
        return ParagraphStyle(name, parent=base, **kwargs)
    title = style("Title", fontName=bold, fontSize=22, leading=30, spaceAfter=8, keepWithNext=True)
    heading = style("Heading", fontName=bold, fontSize=15, leading=21, spaceBefore=13, keepWithNext=True)
    sub = style("Subheading", fontName=bold, fontSize=11, leading=16, spaceBefore=8, spaceAfter=4, keepWithNext=True)
    small = style("Source", fontSize=8.3, leading=12.5, textColor=colors.HexColor(muted), spaceAfter=5)
    caption = style("Caption", fontSize=8.6, leading=13.5, textColor=colors.HexColor(muted), spaceAfter=10)

    class Bars(Flowable):
        def __init__(self, chart, points):
            super().__init__()
            self.points = points
            self.chart = chart
            values = [p["value"] for p in chart["points"]]
            self.low, self.high = min([0, *values]), max([0, *values])

        def wrap(self, width, height):
            self.width, self.height = width, 27 + 17 * len(self.points)
            return self.width, self.height

        def draw(self):
            cv = self.canv
            w, h = self.width, self.height
            cv.setFillColor(colors.HexColor("#F1F5F5"))
            cv.roundRect(0, 0, w, h, 4, fill=1, stroke=0)
            cv.setFillColor(colors.HexColor(muted))
            cv.setFont(font, 8)
            cv.drawString(9, h-13, clean(self.chart["unit"]))
            labels = [clean(p["label"]) for p in self.points]
            left = min(w*.44, max(63, max(pdfmetrics.stringWidth(s, font, 8) for s in labels) + 17))
            right = w-74
            extent = self.high-self.low or 1
            origin = left + (right-left)*(-self.low)/extent
            cv.setStrokeColor(colors.HexColor("#C2CCCC"))
            cv.line(origin, 6, origin, h-19)
            for i, (item, label) in enumerate(zip(self.points, labels)):
                y = h - 29 - 17*i
                while label and pdfmetrics.stringWidth(label, font, 8) > left-14:
                    label = label[:-1]
                if label != labels[i]:
                    label = label[:-1] + "…"
                cv.setFillColor(colors.HexColor(ink))
                cv.setFont(font, 8)
                cv.drawString(9, y, label)
                value = item["value"]
                x = left + (right-left)*(value-self.low)/extent
                cv.setFillColor(colors.HexColor(teal if value >= 0 else purple))
                if value:
                    cv.rect(min(origin, x), y-.7, abs(origin-x), 7, fill=1, stroke=0)
                cv.setFillColor(colors.HexColor(ink))
                cv.drawRightString(w-10, y, f"{value:,.2f}".rstrip("0").rstrip("."))

    def paragraph(text, fmt):
        return Paragraph(_inline(text, "pdf", clean), fmt)

    story = []
    content = list(edited_blocks(report))
    i = 0
    sources = False
    while i < len(content):
        kind, value = content[i]
        i += 1
        if kind == "chart":
            continue  # Figures are emitted with their adjacent title below.
        if i < len(content) and content[i][0] == "chart":
            figure = content[i][1]
            i += 1
            figure_note = None
            if i < len(content) and content[i][0] == "text" and not content[i][1].startswith("#"):
                figure_note = paragraph(content[i][1], caption)
                i += 1
            chunks = [figure["points"][j:j+14] for j in range(0, len(figure["points"]), 14)]
            for n, chunk in enumerate(chunks):
                label = figure["title"] if n == 0 else figure["title"] + tr("（續）", " (continued)")
                group = [paragraph(label, sub), Bars(figure, chunk)]
                if n == len(chunks) - 1 and figure_note is not None:
                    group.append(figure_note)
                story.append(KeepTogether(group))
            continue
        for block in _blocks(value):
            if block.kind == "heading":
                sources = sources or (block.level == 2 and block.value == tr("資料來源", "Sources"))
                story.append(paragraph(block.value, title if block.level == 1 else heading if block.level == 2 else sub))
            elif block.kind in {"list", "ordered"}:
                for marker, item in block.value:
                    story.append(paragraph(marker + " " + item, small if sources else base))
            elif block.kind == "table":
                for row in block.value:
                    story.append(paragraph(" ｜ ".join(row), small))
            elif block.kind == "rule":
                story.append(Spacer(1, 5))
            else:
                story.append(paragraph(block.value, small if sources or block.value.startswith(tr("資料截至 ", "Data through ")) else base))

    def frame(cv, document):
        cv.saveState()
        top, right = A4[1]-32, A4[0]-doc.rightMargin
        cv.setFillColor(colors.HexColor(ink))
        cv.setFont("Helvetica-Bold", 11)
        cv.drawString(doc.leftMargin, top, "EARLYWINTER")
        cv.setFont(font, 9)
        cv.drawRightString(right, top, clean(tr("市場研究週報  /  ", "Weekly market research  /  ") + report["week_end"]))
        cv.setStrokeColor(colors.HexColor(teal))
        cv.line(doc.leftMargin, top-8, right, top-8)
        cv.setFillColor(colors.HexColor(muted))
        cv.setFont(font, 8)
        cv.drawRightString(right, 26, clean(tr(f"第 {document.page} 頁", f"Page {document.page}")))
        cv.restoreState()

    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return stream.getvalue()
