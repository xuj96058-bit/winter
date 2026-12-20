"""Free local reading and per-question cloud research in one assistant transcript."""
from __future__ import annotations

import re
import sqlite3
import os
from pathlib import Path
from uuid import uuid4
import streamlit as st

from early_winter import task_documents
from early_winter.workbench.i18n import tr, output_language
from . import visual_chat, visual_upgrade
from . import visual_transcript

CLOUD_UI = True
CPU_OCR = True
STRATEGY_EDITS = True


def _safe_answer(text):
    # Keep list/heading emphasis but disable links, remote images and embedded markup.
    safe = re.sub(r"(?m)^\s*\[.*?\]:.*$", "", text)
    safe = safe.replace("[", "［").replace("]", "］").replace("<", "＜").replace(">", "＞")
    st.markdown(safe)


def _scope(rows):
    parts = []
    for row in rows:
        pages = row["pages"]
        if not pages:
            parts.append(row["file"])
            continue
        nums = ", ".join(map(str, pages))
        if len(pages) > 2 and pages == list(range(pages[0], pages[-1]+1)):
            nums = f"{pages[0]}–{pages[-1]}"
        parts.append(row["file"] + tr(f" · 第 {nums} 頁", f" · pp. {nums}"))
    return " · ".join(parts)


def _ocr_panel(artifact, job, store, cid):
    """Archived analyses can show later local OCR without re-running the original paid task."""
    try:
        rows = visual_transcript.visible_transcripts(store, cid, job, artifact)
    except (ValueError, OSError, sqlite3.Error):
        rows = []
    stats = artifact.get("ocr")
    if (not rows and stats is None and job and cid and store and artifact.get("plan")
            and artifact["mode"] == "cloud" and artifact.get("status") != "complete"):
        st.caption(tr("舊版沒有保存圖片文字。可在本機補讀，無須重送雲端。",
                      "This earlier review did not save OCR. Read the images locally without another cloud request."))
        if st.button(tr("本機補讀圖片文字", "Read image text locally"), key="visual_recover_"+artifact["reading_id"]):
            try:
                with st.status(tr("正在本機辨識圖片", "Running OCR locally")) as status:
                    stats = visual_transcript.recover(store, cid, job, artifact, lambda s, text: status.write(text))
                rows = visual_transcript.visible_transcripts(store, cid, job, artifact)
            except (OSError, ValueError, sqlite3.Error):
                st.text(tr("未能核對原附件與頁碼，請改用本機逐頁閱讀。", "Could not verify the earlier attachment or pages."))
    if not rows and not stats:
        return
    if stats and stats["selected"]:
        n, total = stats["recognized"], stats["selected"]
        st.caption(tr(f"本機 OCR · {total} 張圖中有 {n} 張辨識到文字。",
                      f"Local OCR · Text detected in {n} of {total} images."))
    elif rows:
        st.caption(tr(f"本機補充辨識 · {len(rows)} 張圖片有文字。原有研究及費用紀錄保持不變。",
                      f"Local OCR added for {len(rows)} images. The original review and cost record are unchanged."))
    if not rows:
        return
    rid = artifact["reading_id"]
    with st.expander(tr("查看圖片文字（本機 OCR）", "Read text in images (local OCR)"),
                     key="winter_ocr_"+rid, expanded=artifact["status"] != "complete",
                     on_change="rerun") as panel:
        if not panel.open:
            return
        def label(i):
            name, page, ordinal, _ = rows[i]
            return name + (tr(f" · 第 {page} 頁", f" · p. {page}") if page else "") + tr(
                f" · 圖 {ordinal}", f" · Image {ordinal}")
        pick = st.selectbox(tr("辨識來源", "OCR source"), list(range(len(rows))),
                            format_func=label, key="winter_ocr_pick_"+rid)
        st.caption(tr("自動辨識可能誤讀圖表、欄序和數字，請對照原圖。",
                      "Verify chart labels, column order and numbers against the original."))
        st.text(rows[pick][3])
        whole = "\n\n".join(label(i) + "\n" + r[3] for i,r in enumerate(rows))
        st.download_button(tr("下載全部辨識文字", "Download all OCR text"), whole.encode("utf-8-sig"),
                           file_name="Winter-OCR.txt", mime="text/plain", on_click="ignore",
                           key="winter_ocr_download_"+rid)


def _cpu_evidence(rows):
    # Display attachment passages literally. Never render user-supplied links or HTML.
    for row in rows:
        st.text(row["source"] + (tr("（節錄）", " (excerpt)") if row["excerpt"] else ""))
        if row["text"]:
            st.text(row["text"])
        if row["ocr"]:
            st.text(tr("圖片文字（OCR）", "Image text (OCR)") + "\n" + row["ocr"])
        if not (row["text"] or row["ocr"]):
            st.caption(tr("未擷取到文字。", "No text extracted."))


def _batch_ui(artifact, job):
    reviews, plan = artifact["batches"], artifact["plan"]
    receipt = artifact.get("receipt")
    cpu = artifact.get("reader") == "cpu_ocr"
    if cpu:
        st.text(artifact["summary"])
        _cpu_evidence(artifact["evidence"][i] for i in artifact["highlights"])
    elif artifact["status"] == "complete":
        _safe_answer(artifact["summary"])
    else:
        if "未通過結構驗證" in artifact["summary"] and artifact["mode"] == "cloud":
            st.text(tr("這次雲端回覆未通過驗證，沒有完整分析可顯示。舊紀錄沒有保留具體原因，未自動重送。",
                       "This cloud response could not be verified. The earlier record has no detailed reason. No retry."))
        else:
            st.text(artifact["summary"])
        if artifact.get("partial_answer"):
            st.text(artifact["partial_answer"])
    n, total, images = len(reviews), len(plan), artifact["image_count"]
    if cpu:
        st.caption(tr(f"本機 CPU · 文字擷取與 OCR · {total} 批 · 未使用付費模型",
                      f"Local CPU · Text extraction and OCR · {total} batches · No paid model used"))
    else:
        mode = (tr("雲端圖文研究", "Cloud research") if artifact["mode"] == "cloud" else
                tr("歷史本機分析", "Archived local analysis"))
        st.caption(mode + tr(f" · 已完成 {n} / {total} 批 · 完整回覆涵蓋 {images} 張圖",
                             f" · {n} of {total} batches reviewed · {images} images in completed reports"))
    if receipt:
        cost = receipt["cost_usd"]
        label = tr("記帳金額", "Recorded cost")
        if any(c["conservative_estimate"] for c in receipt["calls"]):
            label = tr("記帳金額（含保守估算）", "Recorded cost including estimates")
        st.caption(f"{receipt['model']} · {label} US$ {cost:.6f}")
    # Document numbers in the cloud reports are anonymous. Resolve them locally.
    documents = {}
    for i, batch in enumerate(plan):
        for row in batch["coverage"]:
            planned, reviewed = documents.setdefault((row["file"], row["total"]), (set(), set()))
            planned.update(row["pages"])
            if i < n:
                reviewed.update(row["pages"])
    for index, ((name, count), (planned, reviewed)) in enumerate(documents.items(), 1):
        label = tr(f"文件 {index} · ", f"Document {index} · ") + name
        if planned and cpu:
            label += tr(f" · 已處理 {len(reviewed)} 頁，全文 {count} 頁",
                        f" · Processed {len(reviewed)} of {count} pages")
        elif planned:
            label += tr(f" · 已分析 {len(reviewed)} 頁，選定 {len(planned)} 頁，全文 {count} 頁",
                        f" · Reviewed {len(reviewed)} pages, selected {len(planned)}, total {count}")
        st.text(label)
    store = os.environ.get("EARLY_WINTER_KNOWLEDGE_DB")
    cid = st.query_params.get("conversation")
    _ocr_panel(artifact, job, store, cid)
    warnings = [w for w in artifact.get("warnings", []) if visual_transcript.OLD_EMPTY not in w]
    if warnings:
        with st.expander(tr(f"擷取限制與提示（{len(warnings)}）", f"Limitations and notes ({len(warnings)})"),
                         expanded=len(warnings) <= 2):
            st.text("\n".join(warnings))
    if not plan:
        return
    title = (tr("逐批核對原文、頁碼與原圖", "Check source text, pages and images by batch") if cpu else
             tr("逐批核對頁碼、分析與原圖", "Review pages, findings and images by batch"))
    with st.expander(title,
                     key="visual_report_" + artifact["reading_id"], on_change="rerun") as pane:
        if not pane.open:
            return
        for i, batch in enumerate(plan):
            state = tr("已處理", "Processed") if cpu else (
                tr("已分析", "Reviewed") if i < n else tr("未取得分析", "No result"))
            st.text(f"{i+1} · {state} · " + _scope(batch["coverage"]))
        maximum = len(plan) if any(group.get("image_links") for group in plan) else n
        if not maximum:
            return
        pick = st.selectbox(tr("核對批次", "View batch"), list(range(maximum)),
                            key="visual_batch_" + artifact["reading_id"], format_func=lambda i: str(i+1))
        report = reviews[pick] if pick < n else plan[pick]
        if cpu:
            _cpu_evidence(artifact["evidence"][report["start"]:report["stop"]])
        elif pick < n and (len(plan) > 1 or artifact["status"] != "complete"):
            _safe_answer(report["summary"])
        links = report["image_links"]
        if links and store and cid:
            try:
                for i, raw in enumerate(visual_chat.original_images(Path(store), cid, links), 1):
                    link = links[i-1]
                    label = tr(f"圖 {i}", f"Image {i}")
                    if link["page"]:
                        label += tr(f" · 第 {link['page']} 頁", f" · p. {link['page']}")
                    if not link["ordinal"]:
                        label += tr(" · 近似排版", " · approximate layout")
                    st.image(raw, caption=label, alt=label, width="content")
            except (ValueError, OSError, sqlite3.Error):
                st.caption(tr("未能核對圖片，請查看附件原文。", "Please verify against the original file."))


def visual_reading_ui(artifact, job=None):
    if artifact["mode"] in ("cloud", "local_batches"):
        return _batch_ui(artifact, job)
    _safe_answer(artifact["summary"])
    labels = {"vision": tr("歷史本機讀圖", "Archived local image analysis"),
              "ocr": tr("僅分析文字及 OCR", "Text and OCR only"),
              "text": tr("本機文字分析", "Local text analysis"),
              "extract": tr("原文擷取", "Extracted text")}
    mode = artifact["mode"]
    st.caption(labels[mode] + " · " + tr("沒有使用付費模型", "No paid model used"))
    if artifact.get("image_count"):
        mapping = []
        for entry in artifact["evidence"]:
            if entry["images"]:
                numbers = ", ".join(str(x["number"]) for x in entry["images"])
                mapping.append(entry["source"] + tr("　圖 ", "  Image ") + numbers)
        st.text("\n".join(mapping))
    for entry in artifact["coverage"]:
        if entry["pages"]:
            selected = ", ".join(map(str, entry["pages"]))
            total = entry["total"]
            st.text(entry["file"] + tr(f"　已選第 {selected} 頁（共 {total} 頁）",
                                       f"  Pages {selected} of {total}"))
        elif not artifact.get("image_count"):
            st.text(entry["file"])
    if any(row["total"] > len(row["pages"]) for row in artifact["coverage"] if row["pages"]):
        st.caption(tr("這次只分析列出的頁面。可免費逐頁擷取整份文件的文字。",
                      "Only the listed pages were reviewed. You can extract the whole document locally for free."))
    if artifact.get("warnings"):
        st.caption(" · ".join(artifact["warnings"]))
    cid = st.query_params.get("conversation")
    store = os.environ.get("EARLY_WINTER_KNOWLEDGE_DB")
    with st.expander(tr("核對原圖、原文與 OCR", "Review images, source text and OCR"),
                     key="winter_visual_" + str(artifact.get("reading_id")),
                     expanded=mode=="extract", on_change="rerun") as pane:
        if pane.open and cid and store and artifact.get("image_links"):
            try:
                originals = visual_chat.original_images(Path(store), cid, artifact["image_links"])
                for i, raw in enumerate(originals, 1):
                    link = artifact["image_links"][i-1]
                    label = tr(f"圖 {i}", f"Image {i}")
                    if link["page"]:
                        label += tr(f" · 第 {link['page']} 頁", f" · p. {link['page']}")
                    if not link["ordinal"]:
                        label += tr(" · 近似排版", " · approximate layout")
                    st.image(raw, caption=label, alt=label, width="content")
            except (ValueError, OSError, sqlite3.Error):
                st.caption(tr("原圖暫時未能重建，請查看本題附件原文。",
                              "The preview is unavailable. Please check the original attachment."))
        for row in artifact["evidence"]:
            st.text(row["source"])
            if row["images"]:
                st.caption(" · ".join(tr(f"圖 {x['number']}", f"Image {x['number']}") +
                                     (tr("（近似排版）", " (approximate layout)") if x["approximate"] else "")
                                     for x in row["images"]))
            if row["text"]:
                st.text(row["text"])
            if row["ocr"]:
                st.text(tr("OCR 辨識結果（請核對數字）", "OCR transcript (verify numbers)") + "\n" + row["ocr"])
            elif not row["text"]:
                st.caption(tr("未辨識出文字。", "No text detected."))


def send_visual(api, send, cid, store, prompt, uploads, choice, *, paid=False, model=None, cap=0, key=None):
    """Pin the files to this conversation; only a new, explicit paid turn uses a key."""
    try:
        if paid and (not key or not model or cap <= 0):
            raise ValueError(tr("請在設定中選擇 OpenAI 的 gpt-6.1-sol 或 gpt-6.2-sol 並確認預算。",
                                "Choose OpenAI gpt-6.1-sol or gpt-6.2-sol in Settings and check the budget."))
        if uploads:
            documents = task_documents.prepare(uploads)
            choice = list(dict.fromkeys(d for _, d, *_ in documents))
        default_prompt = tr(
            "請解讀附件中的文字及圖表，標明頁碼，分開說明觀察和推論。",
            "Review the text and figures. Cite page numbers and distinguish observations from inferences.") if paid else tr(
            "請逐頁擷取附件原文和圖片文字，標明頁碼。",
            "Extract source and image text from the attachments, page by page. Include page numbers.")
        question = (prompt or "").strip() or default_prompt
        if not cid:
            cid = api("/api/v1/conversations", {"title": question[:65] if prompt else documents[0][0][:65]})["id"]
            st.query_params["conversation"] = cid
        if uploads:
            task_documents.save(store, cid, documents)
        draft = dict(question=question, route="chat", request_id=uuid4().hex,
                     options=dict(output_language=output_language(), allow_paid=False, visual_files=choice))
        if paid:
            draft["options"].update(visual_cloud=True, allow_paid=True, research_provider="openai",
                                    research_model=model, max_usd=cap)
        from .visual_strategy_intent import is_strategy_request
        if visual_upgrade.legacy_gateway(api, cloud=paid, strategy=paid and is_strategy_request(question)):
            title = tr("正在進行雲端圖文研究", "Cloud research in progress") if paid else tr(
                "正在本機閱讀附件", "Reading attachments locally")
            with st.status(title, expanded=True) as status:
                def progress(stage, text):
                    status.write(text)
                if paid:
                    visual_upgrade.cloud_turn(store, cid, draft, progress, key)
                else:
                    visual_upgrade.local_turn(store, cid, draft, progress)
                status.update(label=tr("圖文處理結束", "Document processing finished"), state="complete")
            for k in ("winter_pending", "winter_followup_result", "winter_followup_archive"):
                st.session_state.pop(k, None)
            st.rerun()
        else:
            st.session_state["winter_pending"] = draft
            send(cid, draft, key if paid else None)
    except (ValueError, OSError, sqlite3.Error) as error:
        st.error(str(error) if isinstance(error, ValueError) else tr(
            "未能完成圖文研究，請檢查附件及任務紀錄。", "Check the attachments and the job history."))
