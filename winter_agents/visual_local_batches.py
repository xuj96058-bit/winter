"""Extract conversation-scoped source passages using CPU parsers and OCR only."""
from early_winter.workbench.knowledge_excerpt import select_excerpt
from early_winter.workbench.knowledge_retrieval import normalize, query_terms

from . import visual_transcript
from .visual_batches import prepare_batches


CPU_OCR = True


def _evidence(batch, terms, limit, en):
    """Keep bounded, verbatim excerpts. Complete searchable text lives in the attachment store."""
    links = batch["image_links"]
    for row in batch["_local_rows"]:
        figures = [dict(number=i + 1, approximate=not links[i]["ordinal"]) for i in row["indices"]]
        native, short = select_excerpt(row["text"], terms, limit)
        images = [(i, batch["_transcripts"][i]) for i in row["indices"] if batch["_transcripts"][i]]
        lines = []
        for i, value in images:
            excerpt, clipped = select_excerpt(value, terms, limit // len(images))
            short |= clipped
            if len(figures) > 1:
                lines.append(f"Image {i + 1}" if en else f"圖 {i + 1}")
            lines.append(excerpt)
        yield dict(source=row["source"], text=native, images=figures, ocr="\n".join(lines), excerpt=short)


def read(job, store, progress):
    opts = job["options"]
    if opts.get("allow_paid") is not False or "visual_cloud" in opts:
        raise ValueError("請單獨選擇本機圖文閱讀。")
    lang = opts.get("output_language", "zh-Hant")
    en = lang == "en"
    def t(zh, english):
        return english if en else zh

    cid, ids = job["conversation_id"], opts["visual_files"]
    progress("visual_plan", t("正在本機整理所選頁面。", "Preparing selected pages locally."))
    groups = prepare_batches(store, cid, ids, job["question"], lang, local=True)
    ocr = visual_transcript.enrich(store, cid, ids, groups, lang, progress)
    plan = [visual_transcript.plan_for(b) for b in groups]
    warnings = [w for b in groups for w in b["warnings"]]
    terms = list(query_terms(job["question"]))[:32]
    limit = min(1600, 60000 // max(1, sum(len(b["_local_rows"]) for b in groups)))
    evidence, batches, coverage, readable = [], [], {}, set()
    missing_image = False
    for i, group in enumerate(groups, 1):
        progress("visual_batch", t(f"整理原文與 OCR · 第 {i} / {len(plan)} 批",
                                   f"Organizing text and OCR · batch {i} of {len(plan)}"))
        start = len(evidence)
        items = list(_evidence(group, terms, limit, en))
        evidence.extend(items)
        for raw, item in zip(group["_local_rows"], items, strict=True):
            digest, page = raw["digest"], raw["page"]
            if raw["file"].lower().endswith(".pdf") and not raw["indices"]:
                missing_image = True
            if item["text"] or item["ocr"]:
                readable.add((digest, page))
            info = coverage.setdefault(digest, dict(file=raw["file"], total=raw["total"], pages=[]))
            if page and page not in info["pages"]:
                info["pages"].append(page)
        batches.append(dict(coverage=group["coverage"], image_links=group["image_links"],
                            start=start, stop=len(evidence)))

    def relevance(i):
        row = evidence[i]
        text = normalize(row["text"] + "\n" + row["ocr"])
        return sum(min(8, len(term)) for term in terms if term in text)

    ranked = sorted((i for i, row in enumerate(evidence) if row["text"] or row["ocr"]),
                    key=relevance, reverse=True)
    total = sum(len(info["pages"]) or 1 for info in coverage.values())
    n = len(readable)
    complete = n == total and not ocr["errors"] and not missing_image
    status = "complete" if complete else ("partial" if n else "blocked")
    summary = (t(f"已從 {n} / {total} 個頁面或原圖擷取文字。", f"Text found on {n} of {total} pages or images.")
               if n else t("未擷取到文字，請核對原始附件。", "No text was extracted. Check the original attachments."))
    if missing_image:
        summary += t(" 部分 PDF 頁面無法轉成圖片，已保留可讀取的原文。",
                     " Some PDF pages could not be rendered. Available source text was retained.")
    if ocr["selected"]:
        summary += t(" OCR 可能誤讀數字，圖形與走勢需要對照原圖。",
                     " Verify numbers and chart patterns against the original images.")
    if any(row["excerpt"] for row in evidence):
        warnings.append(t("長文只顯示節錄，完整內容請查閱附件原文或 OCR 辨識結果。",
                          "Long passages are excerpted. See the full attachment or OCR transcript."))
    return dict(type="visual_reading", mode="local_batches", source_mode="local_visual", reader="cpu_ocr",
                reading_id=job.get("id") or job.get("request_id"), output_language=lang, plan=plan,
                batches=batches, status=status, image_count=sum(b["count"] for b in plan), ocr=ocr,
                image_links=plan[0]["image_links"] if len(plan) == 1 else [],
                coverage=list(coverage.values()), evidence=evidence, highlights=ranked[:3],
                warnings=list(dict.fromkeys(warnings)), summary=summary)
