"""Publish a desk-edited article against a selected immutable market snapshot."""
from __future__ import annotations

from datetime import date
import math

from .weekly_language import language_text, market_text
from .weekly_archive import load_report, save_report
from .weekly_research import _escape, _stamp, _url


def _text(record, key):
    value = record.get(key) if isinstance(record, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少出版欄位 {key}。")
    return value.strip()


def _refs(record, evidence):
    refs = record.get("evidence_ids")
    if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in evidence for ref in refs):
        raise ValueError("每個段落、圖表及候選均須引用該版已保存的來源。")
    return list(dict.fromkeys(refs))


def _items(record, key):
    items = record.get(key, [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError(f"出版欄位 {key} 需要條目清單。")
    return items


def _chart(record, evidence):
    chart = {key: _text(record, key) for key in ("title", "unit", "caption")}
    points = []
    for item in _items(record, "points"):
        value = item.get("value")
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("圖表數值無法讀取。")
        points.append({"label": _text(item, "label"), "value": value})
    if not points or len(points) != len({p["label"] for p in points}):
        raise ValueError("圖表需要有數值且可區分的項目。")
    chart.update(points=points, evidence_ids=_refs(record, evidence))
    return chart


def _added_sources(article, evidence, week_end):
    rows = []
    for item in _items(article, "evidence"):
        row = {key: _text(item, key) for key in ("id", "title", "summary", "published_at", "publisher", "url")}
        url = _url(row["url"])
        try:
            published = _stamp(row["published_at"])
            available = _stamp(item.get("available_at")) or published
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"來源 {row['id']} 的發布或可取得日期無法讀取。") from exc
        if not url or max(published, available).date() > date.fromisoformat(week_end):
            raise ValueError("新增來源須有有效連結及截稿前的發布日期。")
        row.update(kind="news", label=row["title"], source=row["publisher"], source_url=url,
                   available_at=available.isoformat(), acquisition="editorial_source")
        if item.get("retrieved_at"):
            row["retrieved_at"] = _text(item, "retrieved_at")
        if row["id"] in evidence:
            if evidence[row["id"]] == row:
                continue
            raise ValueError("新增來源編號與封存資料重複。")
        evidence[row["id"]] = row
        rows.append(row)
    return rows


def source_refs(refs, sources):
    """Expand local calculations into the independent observations and documents they use."""
    result, seen = [], set()
    def add(ref):
        if ref in seen or ref not in sources:
            return
        seen.add(ref)
        row = sources[ref]
        if row.get("kind") == "calculation" and row.get("evidence_ids"):
            for base in row["evidence_ids"]:
                add(base)
        else:
            result.append(ref)
    for ref in refs:
        add(ref)
    return result


def _reference_order(report, sources):
    cited = []
    for study in [report.get("weekly_editorial") or {}, *report.get("studies", [])]:
        for section in study.get("sections", []):
            cited.extend(section["evidence_ids"])
            for chart in section.get("charts", []):
                cited.extend(chart["evidence_ids"])
    for idea in report["opportunities"]:
        cited.extend(idea["evidence_ids"])
    return source_refs(cited, sources)


def edited_blocks(report):
    """Markdown and figure objects in their authored reading order, shared by all renderers."""
    tr = language_text(report.get("output_language", "zh-Hant"))
    article = report.get("weekly_editorial") or {}
    sources = {row["id"]: row for row in report["evidence"]}
    order = _reference_order(report, sources)
    numbers = {ref: i for i, ref in enumerate(order, 1)}

    def citations(refs):
        refs = source_refs(refs, sources)
        def link(ref):
            url = _url(sources[ref].get("source_url") or sources[ref].get("url"))
            return f"[{numbers[ref]}]({url})" if url else f"〔{numbers[ref]}〕"
        links = []
        start = 0
        while start < len(refs):
            end = start + 1
            while end < len(refs) and numbers[refs[end]] == numbers[refs[end-1]] + 1:
                end += 1
            if end-start >= 4:
                links.append(link(refs[start]) + "–" + link(refs[end-1]))
            else:
                links.extend(link(ref) for ref in refs[start:end])
            start = end
        return " ".join(links)

    def section_blocks(sections, *, lead=False):
        for index, section in enumerate(sections):
            if not (lead and index == 0):
                yield "text", "## " + section["heading"]
            yield "text", section["analysis"] + "　" + citations(section["evidence_ids"])
            for key in ("alternative", "review_condition"):
                if section.get(key):
                    yield "text", section[key] + "　" + citations(section["evidence_ids"])
            for chart in section.get("charts", []):
                yield "text", "### " + chart["title"]
                yield "chart", chart
                yield "text", chart["caption"] + "　" + citations(chart["evidence_ids"])

    yield "text", "# " + report["title"]
    standalone = not article and len(report.get("studies", [])) == 1
    credit = tr("Earlywinter 專題研報", "Earlywinter research note") if standalone else "Earlywinter"
    yield "text", tr(f"資料截至 {report['week_end']} ｜ {credit}", f"Data through {report['week_end']} | {credit}")
    lead_in_sections = article.get("editor") == "analyst" or bool(
        article.get("sections") and report.get("summary") == article["sections"][0]["analysis"])
    if article and not lead_in_sections and report.get("summary"):
        yield "text", report["summary"]
    yield from section_blocks(article.get("sections", []), lead=lead_in_sections)
    if article.get("review_note"):
        yield "text", article["review_note"]
    for study in report.get("studies", []):
        if not standalone:
            yield "text", tr("## 專題研報 · ", "## Research note · ") + study["title"]
        if study.get("question") and study["question"] != study["title"]:
            yield "text", study["question"]
        yield from section_blocks(study["sections"], lead=True)
        if study.get("review_note"):
            yield "text", study["review_note"]
    if report["opportunities"]:
        yield "text", tr("## 投資追蹤", "## Investment watchlist")
    for idea in report["opportunities"]:
        yield "text", "### " + idea["title"]
        yield "text", tr(f"{idea['symbol']} 相對 {idea['benchmark']} ｜ {idea['horizon']}", f"{idea['symbol']} versus {idea['benchmark']} | {idea['horizon']}")
        yield "text", idea["thesis"] + "　" + citations(idea["evidence_ids"])
        yield "text", idea["pricing"]
        yield "text", idea["catalyst"]
        yield "text", idea["invalidation"]
    yield "text", tr("## 資料來源", "## Sources")
    coverage_note = article.get("coverage_note") or report.get("coverage", {}).get("note")
    if coverage_note:
        yield "text", coverage_note
    notes = []
    for ref in order:
        source = sources[ref]
        name = source.get("label") or source.get("title") or ref
        title = _escape(tr(name, market_text(name)))
        url = _url(source.get("source_url") or source.get("url"))
        period = str(source.get("published_at") or source.get("end_date") or "")[:10]
        if source.get("start_date") and source.get("end_date"):
            period = str(source["start_date"]) + tr(" 至 ", " to ") + str(source["end_date"])
        attribution = " · ".join(str(x) for x in (tr(source.get("source"), market_text(source.get("source"))) or source.get("publisher"), period) if x)
        notes.append(f"{numbers[ref]}. " + (f"[{title}]({url})" if url else title) + "　" + _escape(attribution))
    yield "text", "\n".join(notes)


def edited_markdown(report):
    tr = language_text(report.get("output_language", "zh-Hant"))
    blocks = []
    for kind, value in edited_blocks(report):
        if kind == "text":
            blocks.append(value)
            continue
        lines = [tr("| 項目 | ", "| Item | ") + _escape(value["unit"]) + " |", "|---|---:|"]
        lines += [f"| {_escape(p['label'])} | {p['value']:,} |" for p in value["points"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def publish_edited_article(report, article, *, db_path=None):
    """Create a separate immutable edition from the exact archive ID the editor selected."""
    if not isinstance(article, dict):
        raise ValueError("編輯稿需為 JSON 物件。")
    edition = load_report(report["id"], db_path=db_path)
    if not edition:
        raise ValueError("找不到所選週報版本。")
    evidence = {row["id"]: row for row in edition["evidence"]}
    edition["evidence"].extend(_added_sources(article, evidence, edition["week_end"]))
    sections = []
    for item in _items(article, "sections"):
        sections.append(dict(heading=_text(item, "heading"), analysis=_text(item, "analysis"),
                             evidence_ids=_refs(item, evidence), charts=[_chart(c, evidence) for c in _items(item, "charts")]))
    if not sections:
        raise ValueError("研究主文缺少段落。")
    ideas = []
    for item in _items(article, "opportunities"):
        idea = {key: _text(item, key) for key in ("title", "symbol", "benchmark", "thesis", "pricing",
                                                  "catalyst", "invalidation", "horizon")}
        idea.update(status="research_lead", status_label="編輯研究線索", evidence_ids=_refs(item, evidence))
        ideas.append(idea)
    edition.setdefault("baseline_markdown", edition["markdown"])
    edition.pop("base_report_id", None)  # Subsequent studies attach to this desk edition's own evidence lineage.
    edition.update(title=_text(article, "title"), summary=_text(article, "summary"), edition_type="edited",
                   parent_report_id=edition["id"], studies=[], opportunities=ideas, baseline_opportunities=[],
                   weekly_editorial={"editor": "desk", "title": _text(article, "title"), "sections": sections,
                                     "opportunities": ideas})
    if article.get("coverage_note"):
        note = _text(article, "coverage_note")
        edition["weekly_editorial"]["coverage_note"] = note
        edition["coverage"] = {**edition.get("coverage", {}), "note": note}
    edition["markdown"] = edited_markdown(edition)
    return load_report(save_report(edition, db_path=db_path), db_path=db_path)
