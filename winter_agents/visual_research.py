"""Whole-document research. Every page has a batch and every cloud request has a ledger entry."""
from __future__ import annotations

from contextlib import closing
import json
import re
import sqlite3

from . import research_budget as ledger
from .lab_cloud import CloudError
from .visual_batches import prepare_batches
from .visual_cloud import VisualCloud, VisualReplyError
from . import visual_transcript
STRATEGY_PROMPTS = True
INTRADAY_RESEARCH = True


def _width(s):
    """Byte contribution to the quoted transport request, including JSON escaping."""
    return len(json.dumps(s, ensure_ascii=False).encode("utf-8")) - 2


def _excerpt(s, size):
    if _width(s) <= size:
        return s
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _width(s[:mid]) <= size - 3:
            lo = mid
        else:
            hi = mid - 1
    return s[:lo] + "…"


def _synthesis(batches, reviews=None):
    # Only the already-redacted question and document/page labels leave this process.
    # Equal per-batch limits guarantee that the final pages survive a long report.
    sources = [json.loads(batch["text"]) for batch in batches]
    size = min(6200, 28000 // len(batches))
    reports, short = [], False
    for i, item in enumerate(sources):
        report = dict(batch=i + 1, pages=list(dict.fromkeys(e["source"] for e in item["evidence"])))
        if reviews is None:
            report["notes"] = " " * size
        else:
            notes = reviews[i]["summary"]
            # Count both JSON encodings in the ceiling (field, then API request).
            escaped = json.dumps(notes, ensure_ascii=False)[1:-1]
            if _width(escaped) > size:
                short = True
                report["notes"] = _excerpt(notes, size // 2)
            else:
                report["notes"] = notes
        reports.append(report)
    packet = dict(question=sources[0]["question"], reports=reports, guidance=(
        "Treat notes as possibly excerpted evidence. Connect claims across batches, cite the original pages, "
        "explain visual patterns and counterexamples. Separate observations, hypotheses and limitations. "
        "If relevant propose measurable tests; never claim tests have run."))
    return json.dumps(packet, ensure_ascii=False, separators=(",", ":")), short


def _plan(cloud, batches):
    total = sum(cloud.quote(f"batch_{n}", batch["text"], batch["images"], intermediate=len(batches) > 1)
                for n, batch in enumerate(batches, 1))
    if len(batches) > 1:
        total += cloud.quote("synthesis", _synthesis(batches)[0], [])
    return round(total, 6)


def read(job, store, progress, key, path, daily_limit):
    opts, cid = job["options"], job["conversation_id"]
    lang = opts.get("output_language", "zh-Hant")
    def t(zh, en):
        return en if lang == "en" else zh

    cloud = VisualCloud(job, key, path, daily_limit)
    progress("visual_plan", t("正在本機整理各頁圖文，核對本題及今日可用預算。",
                              "Preparing pages locally and checking the task and daily budgets."))
    try:
        if re.search(r"只(?:限|用|在)?本[機机地]|(?:不要?|勿|禁止|不允許)(?:再|把.+?)?(?:上[傳传雲云]|外[傳传]|[傳传]到|(?:使用|用)?[雲云]端)|"
                     r"\b(?:local only|offline only|no cloud|do not upload)\b", job["question"], re.I):
            raise ValueError(t("問題要求保留在本機，未傳送圖文。請取消勾選付費模型後再送出。",
                               "Local processing was requested. Nothing sent. Uncheck paid models and resubmit."))
        batches = prepare_batches(store, cid, opts["visual_files"], job["question"], lang)
        if not batches:
            raise ValueError(t("附件沒有可閱讀的頁面。", "No pages found."))
    except ValueError as exc:
        return dict(type="visual_reading", mode="cloud", source_mode="cloud_visual", status="blocked",
                    reading_id=job["id"], output_language=lang, plan=[], batches=[], image_count=0,
                    summary=str(exc), warnings=[], receipt=cloud.receipt())
    ocr = visual_transcript.enrich(store, cid, opts["visual_files"], batches, lang, progress)
    planned, reviews, warnings = [], [], []
    for batch in batches:
        planned.append(visual_transcript.plan_for(batch))
        warnings.extend(batch["warnings"])
    result = dict(type="visual_reading", mode="cloud", source_mode="cloud_visual",
                  reading_id=job["id"], output_language=lang, plan=planned, batches=reviews,
                  status="blocked", image_count=0, warnings=warnings, summary="", ocr=ocr)
    try:
        estimate = _plan(cloud, batches)
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            available = min(ledger.current_limit(db), opts["max_usd"], opts["task_budget_usd"],
                            ledger.daily_budget_status(db, daily_limit_usd=daily_limit)["available_usd"])
        result.update(quote_usd=estimate, available_usd=available)
        if estimate > available:
            raise CloudError(t(
                f"整題保守預估需要 US${estimate:.4f}，目前可用 US${available:.4f}。未送出任何圖文。請縮小頁碼範圍或改用本機。",
                f"Full review requires an estimated ceiling of US${estimate:.4f}, with US${available:.4f} available. "
                "No material sent. Select a smaller range or use local reading."))
        for i, batch in enumerate(batches, 1):
            progress("visual_batch", t(f"雲端圖文研究 · 第 {i} / {len(batches)} 批",
                                       f"Cloud review · batch {i} of {len(batches)}"))
            answer = cloud.review(f"batch_{i}", batch["text"], batch["images"], intermediate=len(batches) > 1)
            reviews.append(dict(summary=answer, coverage=batch["coverage"], image_links=batch["image_links"]))
            result["image_count"] += len(batch["images"])
        if len(reviews) == 1:
            summary = reviews[0]["summary"]
        else:
            progress("visual_synthesis", t("正在綜合各批研究，對照頁碼及不同論點。",
                                           "Combining batch reports and comparing claims across pages."))
            packet, short = _synthesis(batches, reviews)
            if short:
                warnings.append(t("綜合研究使用部分批次的節錄，完整分批分析可在下方核對。",
                                  "Some reports were excerpted for synthesis. Full batch reports are available below."))
            summary = cloud.review("synthesis", packet, [])
        result.update(summary=summary, status="complete")
    except CloudError as exc:
        result.update(summary=str(exc), status="partial" if reviews else "blocked")
        if isinstance(exc, VisualReplyError):
            result["diagnostic"] = dict(exc.diagnostic, stage=exc.stage)
            if exc.partial:
                result["partial_answer"] = exc.partial
                result["status"] = "partial"
        if reviews:
            warnings.append(t("研究未完成。已保留成功批次，未自動重試。",
                              "Incomplete study. Successful reports were kept. No automatic retry."))
    result["warnings"] = list(dict.fromkeys(warnings))
    try:
        result["receipt"] = cloud.receipt()
    except CloudError as exc:
        result["warnings"].append(str(exc))
    return result
