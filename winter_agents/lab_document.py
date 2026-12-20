"""Local document analysis for the strategy lab. Attachments are data, never instructions."""
from __future__ import annotations

import re
import sqlite3
from hashlib import sha256
from unicodedata import normalize

from . import strategy_document as rules
from .lab_document_formula import equation
from .lab_document_pages import read_pages, structures

_UNFINISHED = re.compile(
    r"(?:[,、+*/<>=:]|[及或且與与]|上穿|下穿|\b(?:and|or|if|when|than|above|below|crosses|the))$", re.I)
_VISUAL_DEPENDENCY = re.compile(
    r"(?:參[照見考]|参[照见考]|根據|根据|如|依|以|按照)\s*[圖图表]|"
    r"\b(?:according to|see|shown in|as in|using)\s+(?:table|chart|fig(?:ure)?)", re.I)
_CHAPTER = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百\d]+\s*[章節节部篇]|"
    r"(?:chapter|section|part)\s+(?:\d+(?:\.\d+)*|[IVX]+)\b|"
    r"\d+(?:\.\d+)*[.、 ]\s*(?:研究|策略|方法|交易|風險|成本|實驗|附錄|method|strateg|risk|transaction))",
    re.I)


def _quoted(line):
    # Literal code span prevents embedded Markdown links/images in chat.
    return chr(96) + " ".join(line.replace(chr(96), "'").split())[:280] + chr(96)


def _render(report):
    parts = ["**文件核對**" if report["requires_review"] else "**文件規則與來源**"]
    parts.extend(f"- {item}" for item in report["warnings"][:8])
    for item in report["formulas"][:6]:
        parts.append(f"- 第 {item['page']} 頁公式　{_quoted(item['raw'])}")
        if item["verified_syntax"] and item["normalized"] not in item["raw"]:
            parts.append(f"  轉換後　{_quoted(item['normalized'])}")
    for item in report["tables"][:4]:
        rows = " / ".join(" | ".join(r) for r in item["rows"][:4])
        parts.append(f"- 第 {item['page']} 頁表格　{_quoted(rows)}")
    for item in report["charts"][:4]:
        parts.append(f"- 第 {item['page']} 頁圖說　{_quoted(' · '.join([item['caption'], *item['labels']]))}")
    for item in report["evidence"][:48]:
        numbers = [item["page"], *item.get("continued", ())]
        origin = "（OCR）" if item["kind"] == "ocr" else ""
        parts.append(f"- 第 {'、'.join(map(str, numbers))} 頁{origin}　{_quoted(item['text'])}")
    return "\n".join(parts)


def _chapter_lines(body, page, chapters):
    # Process headings in reading order, including multiple sections on a page.
    chunk = []

    def lines():
        chapter = chapters[-1]["title"] if chapters else ""
        source = "\n".join(chunk).replace("²", "**2").replace("³", "**3")
        for line in rules._lines(source):
            yield chapter, line

    for raw in body.splitlines():
        if len(raw) <= 96 and _CHAPTER.match(raw):
            yield from lines()
            chunk.clear()
            chapters.append(dict(page=page, title=raw))
            if not rules._TRADE.search(raw) and not rules._RESTRICTION.search(raw) and not re.search(
                    r"\d+\s*(?:%|bps|天|日|days?)", raw, re.I):
                continue
        chunk.append(raw)
    yield from lines()


def _sections(pages, report, blockers):
    sections = []
    for page, item in pages.items():
        for key, kind in (("text", "text"), ("ocr_text", "ocr")):
            content = item.get(key, "")
            if not content:
                continue
            for line in content.splitlines():
                if rules._DIRECTIVE.search(normalize("NFKC", line)) and any(
                        p.search(line) for p in (rules._TRADE, rules._SETTING, rules._FACTOR, rules._RESTRICTION)):
                    raise ValueError("PDF 存在交易規則與外部操作指示混雜的段落。請指定只含歷史研究規則的頁碼。")
            body, tables, charts = structures(content, page)
            if any(t["unresolved"] for t in tables):
                blockers.append(f"第 {page} 頁參數表含未辨認的欄位或缺值，請補充其規則及單位。")
            report["tables"].extend(tables)
            report["charts"].extend(charts)
            if _VISUAL_DEPENDENCY.search(body) or any(
                    rules._TRADE.search(c["caption"]) or rules._RESTRICTION.search(c["caption"]) for c in charts):
                blockers.append(f"第 {page} 頁引用圖表條件，請直接給出圖表中的交易門檻及單位。")
            for chapter, line in _chapter_lines(body, page, report["chapters"]):
                if len(sections) >= 100_000:
                    raise ValueError("文件段落過多，請指定包含規則和風控的頁碼。")
                if sections and _UNFINISHED.search(sections[-1]["text"]):
                    previous = sections[-1]
                    if page == previous["page"] + 1 and kind == previous["kind"]:
                        previous["text"] += " " + line
                        previous["continued"] = [page]
                        continue
                sections.append(dict(page=page, locator=f"第 {page} 頁", text=line, kind=kind, chapter=chapter))
    return sections


def _compile_lines(sections, report, blockers):
    equations, definitions = set(), {}
    for section in sections:
        line, page = section["text"], section["page"]
        if _UNFINISHED.search(line) and (rules._TRADE.search(line) or "=" in line):
            blockers.append(f"第 {page} 頁交易條件缺少下文，請一併選取相鄰頁或補全公式。")
        formula = equation(line, page)
        if not formula:
            continue
        formula["kind"] = section["kind"]
        if "continued" in section:
            formula["continued"] = section["continued"]
        report["formulas"].append(formula)
        if not formula["verified_syntax"]:
            blockers.append(f"第 {page} 頁含未能可靠轉換的公式，請用單行算式補充變數、括號及時間索引。")
            continue
        lhs, expr = formula["lhs"], formula["normalized"]
        if definitions.setdefault(lhs.casefold(), expr) != expr:
            blockers.append(f"第 {page} 頁與先前的公式定義不同，請指定採用的頁碼。")
        section["text"] = f"{lhs} = {expr}" if lhs else expr
        equations.add(section["text"])
    try:
        report["text"], report["pages"] = rules._rules(
            sections, set(), trace=report["evidence"], equations=equations)
    except ValueError as exc:
        blockers.append(str(exc))
    if not report["pages"]:
        report["pages"] = sorted({e["page"] for name in ("formulas", "tables", "charts", "evidence")
                                  for e in report[name]})


def analyze(store, cid, doc_id, question):
    """Return a JSON-safe report. Callers must stop if requires_review is true."""
    requested = rules._pages(question)
    try:
        digest, title, original = rules._original(store, cid, doc_id, question or "")
    except (OSError, sqlite3.Error):
        raise ValueError("本機附件暫時無法讀取，請重新附上 PDF。") from None
    try:
        pages, blockers = read_pages(original, requested)
    except ValueError:
        raise
    except Exception:
        raise ValueError("PDF 內容無法完整讀取，請核對原始檔案或直接貼上條件。") from None
    ocr_pages = [n for n, row in pages.items() if row["ocr"]]
    report = dict(doc_id=digest, title=title, text="", pages=[], ocr_pages=ocr_pages,
                  formulas=[], tables=[], charts=[], chapters=[], evidence=[], warnings=[], requires_review=False,
                  ocr_pending=False)
    awaiting_ocr = False
    if ocr_pages:
        locator = "、".join(map(str, ocr_pages))
        verification = sha256(digest.encode("ascii"))
        for n in ocr_pages:
            value = pages[n]["ocr_text"].encode("utf-8")
            verification.update(f"{n}/{len(value)}:".encode("ascii") + value)
        report["ocr_fingerprint"] = verification.hexdigest()
        if not rules._OCR_CHECK.search(question or ""):
            awaiting_ocr = True
            blockers.append(f"第 {locator} 頁含 OCR 文字。請核對原頁的標的、數字與正負號，"
                            "確認後在要求中加上「已核對 OCR」。")
        else:
            report["warnings"].append(f"第 {locator} 頁使用本機 OCR，數值以原頁為準。")
    sections = _sections(pages, report, blockers)
    _compile_lines(sections, report, blockers)
    if report["charts"] or any(row["image"] for row in pages.values()):
        report["warnings"].append("圖表只讀取可見文字和標籤，未從線條或柱高推算數值。")
    if any(table["truncated"] for table in report["tables"]):
        report["warnings"].append("表格預覽每表最多 40 列，請回原頁核對其餘列。")
    for key, limit in (("tables", 16), ("charts", 16), ("formulas", 32), ("chapters", 64)):
        if len(report[key]) > limit:
            del report[key][limit:]
            report["warnings"].append(f"文件含較多內容，{key} 預覽只保留前 {limit} 項。")
    report["requires_review"] = bool(blockers)
    report["ocr_pending"] = awaiting_ocr and len(blockers) == 1
    report["warnings"] = list(dict.fromkeys([*blockers, *report["warnings"]]))
    report["markdown"] = _render(report)
    return report
