"""Portable weekly report with the same evidence and script-free charts."""
from __future__ import annotations

from html import escape

from ..weekly_language import chinese, language_text, market_text
from ..weekly_article import edited_blocks


def _figure(chart, tr=chinese):
    """A print-friendly, signed bar scale and the exact values, with no external assets."""
    values = [p["value"] for p in chart["points"]]
    low, high = min(0, *values), max(0, *values)
    span = high - low or 1
    zero = -low * 100 / span
    rows = []
    for point in chart["points"]:
        value = point["value"]
        end = (value - low) * 100 / span
        color = "#a34d49" if value < 0 else "#236b68"
        rows.append(f'<tr><th scope="row">{escape(point["label"])}</th><td aria-hidden="true">'
                    f'<span class="track"><i style="left:{zero:.4f}%"></i>'
                    f'<b style="left:{min(end, zero):.4f}%;width:{abs(end-zero):.4f}%;background:{color}"></b>'
                    f'</span></td><td>{value:,}</td></tr>')
    return ('<figure class="desk-chart"><table aria-label="' + escape(chart["title"], quote=True)
            + '"><thead><tr><th>' + tr('項目', 'Item') + '</th><th></th><th>' + escape(chart["unit"])
            + '</th></tr></thead><tbody>' + ''.join(rows) + '</tbody></table></figure>')


_FIGURE_STYLE = """
.desk-chart{margin:1rem 0;break-inside:avoid}.desk-chart table{margin:0}
.desk-chart tbody th,.desk-chart td,.desk-chart thead th{background:transparent;border:0;border-bottom:1px solid #dae3e7}
.desk-chart td:nth-child(2){width:46%}.desk-chart td:last-child,.desk-chart thead th:last-child{text-align:right}
.desk-chart .track{display:block;position:relative;height:1.1em}
.desk-chart .track i,.desk-chart .track b{display:block;position:absolute}
.desk-chart .track i{border-left:1px solid #9aabba;height:100%;top:0}
.desk-chart .track b{height:66%;top:17%;print-color-adjust:exact;-webkit-print-color-adjust:exact}
"""


def _edited_html(report):
    from early_winter_news.research_export import export_html

    # Only generated markers are replaced. The exporter handles all authored text and links.
    from uuid import uuid4
    tr = language_text(report.get("output_language", "zh-Hant"))
    prefix = uuid4().hex
    blocks, figures = [], {}
    for kind, value in edited_blocks(report):
        if kind == "text":
            blocks.append(value)
        else:
            marker = prefix + str(len(figures))
            blocks.append(marker)
            figures[f"<p>{marker}</p>"] = _figure(value, tr)
    html = export_html({"title": report["title"], "body": "\n\n".join(blocks), "output_language":report.get("output_language")}).decode()
    for marker, figure in figures.items():
        html = html.replace(marker, figure)
    return html.replace("</style>", _FIGURE_STYLE + "</style>", 1).encode("utf-8")


def is_weekly_article(report):
    return report.get("publication_format") == "article-v1" or report.get("weekly_editorial", {}).get("editor") == "desk"


def weekly_html(report):
    if is_weekly_article(report):
        return _edited_html(report)
    from early_winter_news.research_export import export_html
    tr = language_text(report.get("output_language", "zh-Hant"))
    html = export_html({"output_language": report.get("output_language"), "title":report["title"], "as_of":report["week_end"], "body":report["markdown"]}).decode()
    figures = []
    observations = report.get("packet", {}).get("observations", [])
    for unit, label in (("%",tr("本週價格變動（%）", "Weekly price changes (%)")), ("bp",tr("利率與信用利差變動（基點）", "Weekly yield and credit spread changes (bp)"))):
        rows = sorted((r for r in observations if r.get("change_unit") == unit), key=lambda r:r["change"])
        if not rows:
            continue
        points = [{"label": tr(row["label"], market_text(row["label"])), "value": row["change"]} for row in rows]
        figures.append("<h3>" + escape(label) + "</h3>" + _figure({"title": label, "unit": unit, "points": points}, tr))
    html = html.replace("</style>", _FIGURE_STYLE + "</style>", 1)
    return html.replace("</header>", "</header>" + ('<details open><summary>' + tr('本週市場圖表','Weekly market charts') + '</summary>' +
                        "".join(figures) + '</details>' if figures else ""), 1).encode("utf-8")

