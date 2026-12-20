"""Index local picture text independently of any later inference or provider reply."""
from __future__ import annotations

from contextlib import suppress
import json
import re
import sqlite3

from early_winter import task_documents as docs, visual_ocr
from .visual_batches import _PROMPT_BYTES

CPU_OCR = True
OLD_EMPTY = "此頁沒有可擷取文字，請查看原圖。"


def indexed(store, cid, ids):
    """Only the immutable originals in this conversation can supply an OCR passage."""
    found = {}
    if store and cid and ids and docs._path(store).is_file():
        with docs._read(docs._path(store)) as db:
            for digest in ids:
                rows = db.execute("""SELECT locator,content FROM passages WHERE cid=? AND digest=?
                                     AND locator LIKE '%OCR'""", (cid, digest))
                for locator, body in rows:
                    match = re.fullmatch(r"第 (\d+) 頁 · 圖 (\d+) · OCR", locator)
                    if match:
                        found[digest, int(match[1]), int(match[2])] = body
                    elif locator == "原圖 · OCR":
                        found[digest, 0, 1] = body
    return found


def _key(link):
    return link["digest"], link["page"], link["ordinal"]


def _attach(packet, values):
    """Fit OCR into the remaining UTF-8 budget. Retain all native text and images."""
    def dump():
        return json.dumps(packet, ensure_ascii=False, separators=(",", ":"))

    original = dump()
    nonempty = [(len(text), i, text) for i, text in enumerate(values) if text]
    if not nonempty:
        return original, False
    packet["rules"] += " OCR is a fallible local transcript of each image. Verify words, numbers and reading order visually."
    packet["ocr"] = [{"image": i + 1, "text": ""} for _, i, _ in sorted(nonempty)]
    space = _PROMPT_BYTES - len(dump().encode("utf-8"))
    if space <= 0:
        return original, True
    clipped = False
    remaining = len(nonempty)
    for item, (_, _, text) in zip(packet["ocr"], sorted(nonempty), strict=True):
        budget = space // remaining
        def size(n):
            return len(json.dumps(text[:n], ensure_ascii=False).encode("utf-8")) - 2
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if size(mid) <= budget:
                low = mid
            else:
                high = mid - 1
        item["text"] = text[:low]
        clipped |= low < len(text)
        space -= size(low)
        remaining -= 1
    packet["ocr"].sort(key=lambda item: item["image"])
    return dump(), clipped


def enrich(store, cid, ids, batches, lang, progress):
    """Local-only. Cache one passage per original image. Never OCR approximate layouts."""
    en = lang == "en"
    names = dict(docs.list_files(store, cid))
    substitutions = [(re.compile(re.escape(names[d]), re.I), f"Document {n}" if en else f"文件 {n}")
                     for n, d in enumerate(ids, 1)]
    transcripts = {}
    with suppress(sqlite3.Error, OSError):
        transcripts = indexed(store, cid, ids)
    counts = dict(selected=0, recognized=0, errors=0, blank=0)
    for step, batch in enumerate(batches, 1):
        links = batch["image_links"]
        if not links:
            continue
        targets = [i for i, link in enumerate(links) if link["ordinal"]]
        local = "_local_rows" in batch
        if not local:
            packet = json.loads(batch["text"])
            native = {row["source"]: row["text"] for row in packet["evidence"]}
            targets = [i for i in targets if not names[links[i]["digest"]].lower().endswith(".pdf")
                       or not native[packet["image_order"][i]["source"]].strip()]
        counts["selected"] += len(targets)
        missing = [i for i in targets if _key(links[i]) not in transcripts]
        if missing:
            progress("visual_ocr", (f"Local image text recognition · batch {step}/{len(batches)}" if en
                                    else f"本機辨識圖片文字 · 第 {step} / {len(batches)} 批"))
            try:
                values = visual_ocr.ocr_images([batch["images"][i] for i in missing])
                if len(values) != len(missing) or any(not isinstance(v, str) for v in values):
                    raise ValueError
            except (ValueError, OSError):
                counts["errors"] += len(missing)
                batch["warnings"].append(f"Batch {step} · OCR unavailable. Images retained." if en else
                                         f"第 {step} 批本機 OCR 未完成，可查看原圖。")
            else:
                for i, value in zip(missing, values, strict=True):
                    k = _key(links[i])
                    transcripts[k] = value.strip()
                    if not transcripts[k]:
                        counts["blank"] += 1
                        continue
                    try:
                        docs.index_visual_text(store, cid, *k, transcripts[k])
                    except (ValueError, OSError, sqlite3.Error):
                        batch["warnings"].append("Could not save local OCR index." if en else "本機辨識文字未能保存至附件索引。")
        raw = [transcripts.get(_key(link), "") if i in targets else "" for i, link in enumerate(links)]
        counts["recognized"] += sum(bool(t) for t in raw)
        if local:
            batch["_transcripts"] = raw
            continue
        sanitized = []
        for text in raw:
            for pattern, replacement in substitutions:
                text = pattern.sub(replacement, text)
            sanitized.append(text)
        batch["text"], clipped = _attach(packet, sanitized)
        if clipped:
            batch["warnings"].append("Some OCR text was excerpted for analysis. Check the local transcript." if en else
                                     "部分 OCR 文字只節錄供分析，完整辨識結果可在本機核對。")
    return counts


def plan_for(batch):
    return dict(coverage=batch["coverage"], count=len(batch["images"]), image_links=batch["image_links"])


def recover(store, cid, job, artifact, progress):
    """Rebuild *only* a prior submission's local image index, without creating a job."""
    from .visual_batches import prepare_batches
    if (not cid or job.get("conversation_id") != cid or job.get("id") != artifact.get("reading_id")
            or artifact.get("mode") != "cloud" or "ocr" in artifact or not artifact.get("plan")
            or job.get("routing", {}).get("intent") != "visual_reading"):
        raise ValueError("無法核對原來的圖文任務。")
    ids = job["options"]["visual_files"]
    lang = artifact.get("output_language", "zh-Hant")
    groups = prepare_batches(store, cid, ids, job["question"], lang)
    if [dict(coverage=b["coverage"], count=len(b["images"])) for b in groups] != artifact["plan"]:
        raise ValueError("選定頁碼與原任務不符，請在助手重新選擇附件。")
    return enrich(store, cid, ids, groups, lang, progress)


def visible_transcripts(store, cid, job, artifact):
    """Show only pages in the recorded plan. Historical jobs retain their original outcome and charges."""
    if not store or not cid or not job or job.get("conversation_id") != cid:
        return []
    if artifact.get("reading_id") not in (job.get("id"), job.get("request_id")):
        return []
    ids = job.get("options", {}).get("visual_files") or []
    names = dict(docs.list_files(store, cid))
    if not ids or any(d not in names for d in ids):
        return []
    allowed = set()
    for group in artifact["plan"]:
        if "image_links" in group:
            allowed.update(_key(link) for link in group["image_links"] if link["ordinal"])
        else:
            for item in group["coverage"]:
                files = [d for d in ids if names[d] == item["file"]]
                if len(files) == 1:
                    for page in item["pages"] or [0]:
                        allowed.update((files[0], page, n) for n in range(1, 9))
    data = indexed(store, cid, ids)
    return [(names[d], p, n, text) for (d,p,n), text in sorted(data.items(), key=lambda x: (ids.index(x[0][0]), *x[0][1:]))
            if (d,p,n) in allowed and text]
