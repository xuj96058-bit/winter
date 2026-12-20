"""Native knowledge and provenance views inside the existing research workbench.

Knowledge content is deliberately read afresh on each interaction. Model work
only follows an explicit save or learning action and uses the workbench's
selected connection. Saved experiment artifacts remain read-only.
"""
from __future__ import annotations

from early_winter.workbench.i18n import output_language, tr
from .knowledge_market_labels import display_label

import math
import sqlite3

import streamlit as st

from memory_training.knowledge_import import MAX_FILE_BYTES
from memory_training.knowledge_images import validate_images


KINDS = {"source_excerpt": "來源摘錄", "hypothesis": "研究假設", "observation": "觀察", "summary": "摘要",
         "user_added": "使用者補充"}
VERDICTS = {"support": "支持", "counter": "反證", "inconclusive": "尚無定論"}
WRITE_ERRORS = (ValueError, OSError, sqlite3.Error)
LEARNING_LABELS = {"pending": "尚未學習／待更新", "updating": "正在更新", "ready": "已更新",
                   "stale": "依據已修訂，等待更新", "error": "更新失敗，可重試", "failed": "更新失敗，可重試",
                   "deleted": "已移除"}
LEARNING_FIELDS = {"summary": "學到的觀點", "conditions": "適用條件", "limitations": "限制與例外",
                   "research_use": "如何用於研究"}


def _set_state(**values):
    for key, value in values.items():
        st.session_state[key] = value


def _slice(items, key, label, size=12, target_index=None):
    """Bound UI size while keeping deep-linked excerpts on the correct page."""
    pages = max(1, math.ceil(len(items) / size))
    if target_index is not None:
        st.session_state[key] = target_index // size + 1
    page = max(1, min(int(st.session_state.get(key, 1)), pages))
    st.session_state[key] = page
    if pages > 1:
        page = st.number_input(display_label(label), min_value=1, max_value=pages, step=1, key=key)
        st.caption(tr(f"第 {page} / {pages} 頁 · 共 {len(items)} 筆", f'Page {page} of {pages} · {len(items)} records'))
    return items[(page - 1) * size:page * size]


def _experiment_links(experiments, navigate, prefix):
    if not experiments:
        st.caption(tr("目前沒有關聯實驗。", "No linked experiments yet."))
        return
    for index, experiment in enumerate(experiments):
        st.text(experiment["id"])
        if experiment.get("source_deleted"):
            st.caption(tr("來源已刪除 · 實驗歷史數據保留", "Source deleted · Historical experiment data retained"))
        st.button(tr("查看實驗與回撤", "View experiment and drawdown"), key=f"{prefix}-experiment-{index}",
                  icon=":material/timeline:", on_click=navigate,
                  args=("回撤反查",), kwargs={"ew_trace_id": experiment["id"]})


def _import_form(store):
    # Keep failed submissions intact. Reset only on the next opening after a
    # successful import, before the widgets are instantiated. File uploader
    # values are read-only, so give the next upload a fresh widget identity.
    if st.session_state.pop("ew_import_reset_pending", False):
        for key in ("ew_import_title", "ew_import_experience"):
            st.session_state.pop(key, None)
        st.session_state["ew_import_generation"] = st.session_state.get("ew_import_generation", 0) + 1
    generation = st.session_state.get("ew_import_generation", 0)
    with st.container(border=True):
        st.subheader(tr("新增知識", "Add knowledge"), anchor=False)
        mode = st.segmented_control(tr("輸入方式", "Input type"), ["書籍檔案", "個人經驗"], format_func=lambda value: tr(value, {"書籍檔案": "Book file", "個人經驗": "Personal experience"}.get(value, value)),
                                    default="書籍檔案", key="ew_import_mode")
        st.caption(tr("原始文件及出處儲存在本機。匯入及頁面搜尋均可離線使用。", "Original materials and their locations are stored locally. Imports and page searches work offline."))
        with st.form("ew_import_form", clear_on_submit=False):
            title = st.text_input(tr("知識名稱", "Source title"), max_chars=200, key="ew_import_title",
                                  placeholder=tr("書名、書摘標題或經驗名稱", "Book title, excerpt title or experience name"))
            upload, experience, image_uploads, preview = None, "", [], False
            if mode == "個人經驗":
                experience = st.text_area(tr("經驗原文", "Original account"), height=220, max_chars=200000,
                                          key="ew_import_experience",
                                          placeholder=tr("貼文原文、作者、日期與連結；也可以只加入圖片。", "Paste the original text, author, date and link, or attach images alone."))
                image_uploads = st.file_uploader(tr("分析圖片（可多選）", "Images for analysis (multiple allowed)"), type=["jpg", "jpeg", "png", "webp"],
                                                accept_multiple_files=True, max_upload_size=10,
                                                key=f"ew_import_images_{generation}")
                st.caption(tr("最多 8 張，每張 10 MB、合計 20 MB。圖文一起加入時，原文最多 24,000 字元。", "Up to 8 images, 10 MB each and 20 MB in total. Text submitted with images is limited to 24,000 characters."))
                st.caption(tr("原圖會隨這份經驗保存。開始學習或更新理解時，才會連同文字送給所選的支援圖片模型；上傳與預覽不會呼叫模型。", "Original images are saved with this entry. Learning or updating sends the images and text to your selected vision model. Uploads and previews are local."))
                preview = st.form_submit_button(tr("預覽圖片", "Preview images"), icon=":material/image:")
            else:
                upload = st.file_uploader(tr("選擇書籍檔案", "Select a book file"), type=["pdf", "epub", "txt", "md"],
                                          max_upload_size=20, key=f"ew_import_file_{generation}")
                st.caption(tr("每份最多 20 MB。PDF 會加入部門文件搜尋，可按頁查閱。掃描頁的可搜尋內容取決於本機解析器。", "Up to 20 MB per file. PDFs are shared with department document search and can be opened by page. Searchable scan content depends on the local parser."))
            submitted = st.form_submit_button(tr("加入知識庫", "Add to knowledge base"), type="primary", icon=":material/add:")
        st.button(tr("取消新增", "Cancel"), key="ew_import_cancel", on_click=_set_state,
                  kwargs={"ew_show_import": False})
        if preview:
            try:
                images = validate_images([{"filename": item.name, "data": item.getvalue()} for item in image_uploads])
                if not images:
                    st.info(tr("請先選擇要預覽的圖片。", "Select an image to preview first."))
                for item in images:
                    _image(item)
            except WRITE_ERRORS as error:
                st.error(str(error))
        if submitted:
            try:
                if mode == "個人經驗":
                    if not title.strip() or (not experience.strip() and not image_uploads):
                        raise ValueError(tr("請填寫知識名稱，並輸入經驗原文或加入圖片。", "Enter a title and add text or an image."))
                    if image_uploads:
                        result = store.import_experience(experience, title,
                            images=[{"filename": item.name, "data": item.getvalue()} for item in image_uploads])
                    else:
                        result = store.import_source("experience.txt", experience.encode("utf-8"), title, "experience")
                else:
                    if upload is None:
                        raise ValueError(tr("請先選擇書籍檔案。", "Select a book file first."))
                    if upload.size > MAX_FILE_BYTES:
                        raise ValueError(tr("檔案不可超過 20 MB。", "Files are limited to 20 MB."))
                    with st.spinner(tr("正在本機匯入文件…", "Importing the document locally…")):
                        result = store.import_source(upload.name, upload.getvalue(), title, "book")
                _set_state(ew_source_id=result["id"], ew_memory_id=None, ew_show_import=False,
                           ew_import_reset_pending=True,
                           ew_knowledge_notice=tr("相同內容已存在，已開啟原來源。", "This content already exists. Opened the original source.") if result["duplicate"] else tr("已加入知識庫。", "Source added to the knowledge base."))
                st.rerun()
            except WRITE_ERRORS as error:
                st.error(str(error))


def _image(item):
    """Display the preserved attachment, with a stable ordinal for evidence review."""
    label = f"圖片 {item['ordinal']} · {item['filename']}"
    st.image(item["data"], caption=label, alt=tr(f"經驗附件 {item['ordinal']}，{item['filename']}，請與作者原文核對。", f"Experience attachment {item['ordinal']}, {item['filename']}. Check against the author's original text."),
             width="content")


def _original_images(store, item, *, source=False, expanded=False):
    if not item.get("image_count"):
        return []
    reader = store.source_images if source else store.memory_images
    images = reader(item["id"])
    prefix = "source" if source else "memory"
    with st.expander(tr(f"原始圖片（{len(images)} 張）", f'Original images ({len(images)})'), expanded=expanded,
                     key=f"ew_{prefix}_images_{item['id']}", on_change="rerun") as panel:
        if panel.open:
            st.caption(tr("保留上傳原圖，供核對模型的圖表觀察；不清楚的數字仍需人工確認。", "Check the model's observations against the uploaded images. Verify any unclear numbers manually."))
            for image in reader(item["id"], include_content=True):
                _image(image)
    return images


def _delete_confirmation(store, source_id):
    """The UI exposes a separate impact review and explicit final confirmation."""
    preview = store.deletion_preview(source_id)
    if preview["source"]["status"] == "deleted":
        st.info(tr("此來源已刪除。", "This source has been deleted."))
        return
    with st.container(border=True):
        st.subheader(tr("刪除影響預覽", "Preview deletion"), anchor=False)
        st.warning(tr("確認後將永久移除這份來源的原文與相關記憶；歷史實驗數據和來源已刪除標記會保留。", "Confirming permanently removes the source text and related memories. Historical experiment data and a deleted-source marker are retained."))
        if preview["source"].get("image_count"):
            st.caption(tr(f"同時移除這份來源的 {preview['source']['image_count']} 張原始圖片。", f"This also removes {preview['source']['image_count']} original images from the source."))
        with st.container(horizontal=True):
            st.metric(tr("受影響記憶", "Affected memories"), preview["memory_count"], border=True)
            st.metric(tr("其中衍生記憶", "Derived memories affected"), preview["derived_memory_count"], border=True)
            st.metric(tr("保留的關聯實驗", "Linked experiments retained"), preview["experiment_count"], border=True)
        if preview["mixed_memory_count"]:
            st.caption(tr(f"其中 {preview['mixed_memory_count']} 條同時引用其他來源，也會清除以避免殘留這份內容。", f"{preview['mixed_memory_count']} of these also cite other sources and will be cleared to remove this content."))
        if preview["active_job_count"]:
            st.caption(tr(f"將取消 {preview['active_job_count']} 個使用此來源的進行中工作。", f"This will cancel {preview['active_job_count']} active tasks using this source."))
        if preview["unattributed_legacy_api_count"]:
            st.warning(tr(f"另有 {preview['unattributed_legacy_api_count']} 筆舊 API 回應無法確認來源，將一併清除內容。", f"The source of {preview['unattributed_legacy_api_count']} older API responses cannot be verified. Their content will also be cleared."))
        with st.form(f"ew_delete_form_{source_id}"):
            confirmed = st.checkbox(tr("我確認刪除此來源及相關記憶", "I confirm deletion of this source and its memories"), key=f"ew_delete_confirm_{source_id}")
            a, b = st.columns(2)
            deleted = a.form_submit_button(tr("確認刪除", "Confirm deletion"), type="primary", icon=":material/delete:")
            cancelled = b.form_submit_button(tr("取消刪除", "Cancel deletion"))
        if cancelled:
            _set_state(ew_delete_source_id=None)
            st.rerun()
        if deleted:
            if not confirmed:
                st.error(tr("請先勾選確認，或選擇取消刪除。", "Select the confirmation checkbox, or cancel deletion."))
            else:
                try:
                    store.delete_source(source_id)
                    _set_state(ew_delete_source_id=None,
                               ew_knowledge_notice="來源與相關記憶已清除，歷史實驗數據保留。")
                    st.rerun()
                except WRITE_ERRORS as error:
                    st.error(str(error))


def _source_detail(store, source_id, navigate):
    try:
        detail = store.source_detail(source_id)
    except ValueError as error:
        st.warning(str(error))
        return
    source = detail["source"]
    st.subheader(tr("來源詳情", "Source details"), anchor=False)
    st.text(source["title"])
    st.caption(tr(f"{'個人經驗' if source['kind'] == 'experience' else '書籍'} · 建立於 {source['created_at']}", f"{('Personal experience' if source['kind'] == 'experience' else 'Book')} · Created {source['created_at']}"))
    if source["status"] == "deleted":
        st.warning(tr("來源已刪除。原文與相關記憶內容已清理，以下只保留歷史關聯。", "This source and its associated memories were deleted. Historical links are listed below."))
        st.caption(tr("刪除時間：", "Deleted at: ") + str(source["deleted_at"]))
        _experiment_links(detail["experiments"], navigate, f"source-{source_id}")
        return
    warnings = source["warnings"]
    if len(warnings) > 3:
        with st.expander(tr(f"書籍擷取提示（{len(warnings)}）", f"Book extraction notes ({len(warnings)})")):
            st.text("\n".join(map(str, warnings)))
    else:
        for warning in warnings:
            st.warning(str(warning))
    if source["media_type"] == "application/pdf":
        from .document_search_ui import show_source_pdf
        show_source_pdf(store, source)
    _original_images(store, source, source=True, expanded=True)
    with st.container(horizontal=True):
        st.metric(tr("原文片段", "Original passages"), source["section_count"], border=True)
        st.metric(tr("相關記憶", "Related memories"), source["memory_count"], border=True)
        st.metric(tr("關聯實驗", "Linked experiments"), source["experiment_count"], border=True)
    _book_summary(source, navigate)
    st.button(tr("整理這本書的記憶", "Organize this book's memories"), key=f"ew_source_memories_{source_id}",
              icon=":material/menu_book:", on_click=navigate, args=("記憶追溯",),
              kwargs={"ew_memory_book_id": source_id, "ew_memory_id": None})
    st.button(tr("刪除此來源", "Delete this source"), key=f"ew_delete_open_{source_id}", icon=":material/delete:",
              on_click=_set_state, kwargs={"ew_delete_source_id": source_id})
    if st.session_state.get("ew_delete_source_id") == source_id:
        _delete_confirmation(store, source_id)
    st.subheader(tr("原文與定位", "Original text and locations"), anchor=False)
    target = st.session_state.get("ew_memory_id")
    target_index = next((i for i, item in enumerate(detail["sections"]) if item["note_id"] == target), None)
    target_token = (source_id, target)
    jump_index = target_index if st.session_state.get("ew_located_excerpt") != target_token else None
    st.session_state["ew_located_excerpt"] = target_token
    for item in _slice(detail["sections"], f"ew_sections_page_{source_id}", "原文頁次", target_index=jump_index):
        selected = item["note_id"] == target
        with st.expander(tr(f"第 {item['ordinal']} 段原文", f"Original passage {item['ordinal']}"), expanded=selected):
            st.text(item["locator"])
            if selected:
                st.caption(tr("已定位到所選記憶的原文", "Showing the original text for the selected memory"))
            st.text(item["text"])
            st.button(tr("追溯這條記憶", "Trace this memory"), key=f"ew_section_memory_{item['note_id']}",
                      on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": item["note_id"]})
    derived = [m for m in detail["memories"] if m["kind"] != "source_excerpt" and m["status"] == "active"]
    if derived:
        st.subheader(tr("衍生記憶", "Derived memories"), anchor=False)
        for memory in _slice(derived, f"ew_derived_page_{source_id}", "衍生記憶頁次"):
            st.text(memory["text"][:240])
            st.button(tr(f"查看記憶 #{memory['id']}", f"View memory #{memory['id']}"), key=f"ew_derived_{memory['id']}",
                      on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": memory["id"]})
    st.subheader(tr("關聯實驗", "Linked experiments"), anchor=False)
    st.caption(tr("這裡列出事後補充的知識證據；不代表實驗當時已使用此來源。", "These evidence links were added later. They do not establish that the experiment originally used this source."))
    _experiment_links(detail["experiments"], navigate, f"source-{source_id}")


def show_sources(store, catalog, navigate):
    """Manage sources inside the original workbench's navigation and theme."""
    if st.query_params.get("conversation"):
        from winter_agents.visual_ocr_upgrade import return_to_attachments
        return_to_attachments()
    if st.toggle(tr("用固定題庫評估研究記憶", "Evaluate research memory on a fixed benchmark"),
                 key="winter_knowledge_exam"):
        from winter_agents.research_exam_ui import show_exam
        show_exam()
        return
    st.caption(tr("新增書籍或交易經驗，保留原文、記憶與實驗之間可檢查的關聯。", "Add books or trading experiences and trace the links between original material, memories and experiments."))
    if notice := st.session_state.pop("ew_knowledge_notice", None):
        st.success(notice)
    with st.container(horizontal=True):
        st.button(tr("新增知識", "Add knowledge"), type="primary", icon=":material/add:", key="ew_add_source",
                  on_click=_set_state, kwargs={"ew_show_import": True})
        if st.session_state.get("ew_source_id"):
            st.button(tr("返回全部來源", "Back to all sources"), key="ew_all_sources", on_click=navigate,
                      args=("知識庫",), kwargs={"ew_source_id": None, "ew_memory_id": None})
    if st.session_state.get("ew_show_import"):
        _import_form(store)
    if source_id := st.session_state.get("ew_source_id"):
        _source_detail(store, source_id, navigate)
        return
    from .document_search_ui import show_pdf_search
    show_pdf_search(store.path)
    a, b = st.columns([3, 1], vertical_alignment="bottom")
    query = a.text_input(tr("搜尋知識來源", "Search sources"), key="ew_source_search").strip().casefold()
    include_deleted = b.checkbox(tr("顯示已刪除來源", "Include deleted sources"), key="ew_include_deleted")
    sources = store.list_sources(include_deleted=include_deleted)
    sources = [s for s in sources if not query or query in s["title"].casefold() or query in s["filename"].casefold()]
    st.caption(tr(f"共 {len(sources)} 份來源", f'{len(sources)} sources'))
    if not sources:
        st.info(tr("尚無符合條件的來源。按「新增知識」加入書籍、書摘或經驗。", "No matching sources. Select Add knowledge to import a book, excerpt or personal experience."))
    for source in _slice(sources, "ew_sources_page", "來源頁次"):
        with st.container(border=True):
            st.text(source["title"])
            st.caption(tr("來源已刪除", "Source deleted") if source["status"] == "deleted" else
                       tr(f"{source['section_count']} 個原文片段 · {source.get('image_count', 0)} 張圖片 · "
                       f"{source['memory_count']} 條記憶 · {source['experiment_count']} 份關聯實驗", f"{source['section_count']} passages · {source.get('image_count', 0)} images · {source['memory_count']} memories · {source['experiment_count']} linked experiments"))
            st.button(tr("查看來源", "View source"), key=f"ew_open_source_{source['id']}", on_click=navigate,
                      args=("知識庫",), kwargs={"ew_source_id": source["id"], "ew_memory_id": None})


def _book_summary(source, navigate, compact=False):
    learning = source.get("learning") or {}
    body = learning.get("body") or {}
    status = learning.get("status", "pending")
    total = learning.get("total_count", source.get("memory_count", 0))
    ready = learning.get("ready_count", 0)
    st.markdown(tr("**Agent 學習摘要**", "**Agent learning summary**"))
    st.caption(tr(f"{display_label(LEARNING_LABELS.get(status, status))} · {ready} / {total} 條有效記憶已有最新理解", f'{display_label(LEARNING_LABELS.get(status, status))} · {ready} of {total} active memories have up-to-date interpretations'))
    if body.get("summary"):
        if status in ("stale", "error", "failed", "updating"):
            st.warning(tr("以下摘要依據較早的記憶，部分內容待更新。", "Parts of this summary refer to earlier revisions and need updating."))
        st.text(body["summary"])
        if not compact:
            for index, theme in enumerate(body.get("themes", [])):
                if not isinstance(theme, dict):
                    continue
                with st.expander(str(theme.get("title") or tr("學習主題", "Learning theme"))):
                    st.text(str(theme.get("text") or ""))
                    for memory_id in theme.get("memory_ids", []):
                        st.button(tr(f"查看依據記憶 #{memory_id}", f'View supporting memory #{memory_id}'),
                                  key=f"ew_summary_memory_{source['id']}_{index}_{memory_id}",
                                  on_click=navigate, args=("記憶追溯",),
                                  kwargs={"ew_memory_book_id": source["id"], "ew_memory_id": memory_id})
            if body.get("limitations"):
                st.caption(tr("待釐清與限制：", "Open questions and limitations: ") + str(body["limitations"]))
    else:
        st.caption(tr("尚未產生書籍摘要。學習記憶後，這裡會整理目前的理解與待驗證問題。", "No book summary yet. Once the agent studies these memories, its current understanding and open questions appear here."))
    if learning.get("error"):
        st.caption(str(learning["error"]))


def _understanding(memory, images=()):
    learning = memory.get("learning") or {}
    body = learning.get("body") or {}
    status = learning.get("status", "pending")
    st.markdown(tr("**Agent 從這段學到了什麼**", "**What the agent learned from this passage**"))
    st.caption(display_label(LEARNING_LABELS.get(status, status)))
    if body:
        if status != "ready" or memory.get("status") != "active":
            st.warning(tr("這是舊版理解，不能作為目前有效的研究依據。", "This interpretation refers to an older revision and cannot serve as current research evidence."))
        for key, label in LEARNING_FIELDS.items():
            if body.get(key):
                st.markdown(f"**{display_label(label)}**")
                st.text(str(body[key]))
        if body.get("source_quote"):
            with st.expander(tr("理解所依據的文字（圖片觀察另列）", "Text supporting the interpretation (image observations listed separately)") if images else tr("理解所依據的原句", "Original wording supporting the interpretation")):
                st.text(str(body["source_quote"]))
        image_labels = {image["id"]: f"圖片 {image['ordinal']} · {image['filename']}" for image in images}
        for index, observation in enumerate(body.get("image_observations", []), 1):
            if not isinstance(observation, dict):
                continue
            label = image_labels.get(observation.get("image_id"), f"圖片觀察 {index}（原圖已不可用）")
            with st.expander(label):
                for key, field in (("observation", tr("圖片可見內容", "Visible image content")), ("inference", tr("模型推論", "Model inference")),
                                   ("limitations", tr("不確定與限制", "Uncertainty and limitations"))):
                    if observation.get(key):
                        st.markdown(f"**{field}**")
                        st.text(str(observation[key]))
        st.caption(tr("模型整理的研究知識；仍需實驗驗證。", "Model-generated research notes still require experimental validation."))
    else:
        st.caption(tr("尚未生成理解。可到「設定 → AI 與研究」配置連線後學習這條記憶。", "No interpretation yet. Configure a connection under Settings → AI and research to study this memory."))
    if learning.get("error"):
        st.caption(str(learning["error"]))


def _run_learning(store, connection, *, memory_id=None, source_id=None, batch=False, affected_source_ids=None):
    from .knowledge_learning import learn_memory, learn_pending, refresh_source_summary
    provider_id, model, api_key, ready = connection
    if not ready:
        return {"error": None, "summary_updated": False}
    with st.spinner(tr("正在更新 Agent 理解與書籍摘要，請稍候…", "Updating the agent's interpretation and book summary…")):
        if memory_id is not None:
            return learn_memory(store, memory_id, provider_id, model, api_key,
                                affected_source_ids=affected_source_ids, output_language=output_language())
        if batch:
            return learn_pending(store, source_id, provider_id, model, api_key, limit=5, output_language=output_language())
        return refresh_source_summary(store, source_id, provider_id, model, api_key, output_language=output_language())


def _notice_after_learning(message, result):
    _set_state(ew_knowledge_notice=message)
    if result.get("error"):
        _set_state(ew_knowledge_warning=str(result["error"]))
    elif result.get("summary_updated"):
        _set_state(ew_knowledge_notice=message + " Agent 理解與書籍摘要已更新。")


def _edit_memory(store, memory, connection):
    memory_id = memory["id"]
    if st.session_state.get("ew_edit_memory_id") != memory_id:
        return
    expected = st.session_state["ew_edit_memory_revision"]
    if expected != memory.get("revision", 1):
        st.warning(tr("這條記憶已在其他操作中更新。你的輸入仍保留；請先核對最新內容，避免覆蓋他人的修訂。", "Someone updated this memory while you were editing it. Your input is retained. Review the latest revision before saving."))
    with st.form(f"ew_memory_edit_form_{memory_id}", clear_on_submit=False):
        title = st.text_input(tr("記憶標題", "Memory title"), max_chars=200, key="ew_memory_edit_title")
        text = st.text_area(tr("記憶內容", "Memory text"), height=240, max_chars=24000, key="ew_memory_edit_text")
        st.caption(tr("修改的是供 Agent 使用的記憶。書籍原文保留供核對；請把自己的補充與作者原意區分清楚。", "Edit the memory used by the agent. The original book passage remains available for comparison. Distinguish your own additions from the author's words."))
        saved = st.form_submit_button(tr("儲存記憶", "Save memory"), type="primary", icon=":material/save:")
    st.button(tr("取消編輯", "Cancel editing"), key=f"ew_memory_edit_cancel_{memory_id}",
              on_click=_set_state, kwargs={"ew_edit_memory_id": None})
    if saved:
        try:
            updated = store.update_memory(memory_id, text, title, expected_revision=expected)
            _set_state(ew_edit_memory_id=None)
            result = _run_learning(store, connection, memory_id=updated["id"],
                                   affected_source_ids=updated.get("affected_sources")) if connection[3] else {}
            _notice_after_learning("記憶修改已保存。" if connection[3] else "記憶修改已保存，Agent 理解等待更新。", result)
            st.rerun()
        except WRITE_ERRORS as error:
            st.error(str(error))


def _delete_memory(store, memory, connection):
    memory_id = memory["id"]
    if st.session_state.get("ew_delete_memory_id") != memory_id:
        return
    preview = store.memory_deletion_preview(memory_id)
    with st.container(border=True):
        st.markdown(tr("**移除這條記憶**", "**Remove this memory**"))
        st.caption(tr(f"影響 {preview['memory_count']} 條記憶（含 {preview['derived_memory_count']} 條衍生記憶）。"
                   "原始書籍與歷史實驗數值保留；移除的記憶與相關理解不再供研究使用。", f"This affects {preview['memory_count']} memories, including {preview['derived_memory_count']} derived memories. The book and historical experiment values remain available. Removed memories and interpretations will no longer be used for research."))
        if memory.get("image_count"):
            st.warning(tr("這條圖文經驗的原始圖片也會一併移除。", "This also removes the original images attached to this experience."))
        with st.form(f"ew_memory_delete_form_{memory_id}"):
            confirmed = st.checkbox(tr("確認移除此記憶及受影響的衍生記憶", "Confirm removal of this memory and its affected derivatives"), key=f"ew_memory_delete_confirm_{memory_id}")
            deleted = st.form_submit_button(tr("確認移除記憶", "Remove memory"), type="primary", icon=":material/delete:")
        st.button(tr("取消移除", "Cancel removal"), key=f"ew_memory_delete_cancel_{memory_id}",
                  on_click=_set_state, kwargs={"ew_delete_memory_id": None})
        if deleted:
            if not confirmed:
                st.error(tr("請先勾選確認，或取消移除。", "Select the confirmation checkbox, or cancel removal."))
                return
            try:
                removed = store.delete_memory(memory_id, expected_revision=st.session_state["ew_delete_memory_revision"])
                _set_state(ew_delete_memory_id=None, ew_edit_memory_id=None)
                errors = []
                if connection[3]:
                    for source_id in removed.get("affected_sources", memory["source_ids"]):
                        result = _run_learning(store, connection, source_id=source_id)
                        if result.get("error"):
                            errors.append(result["error"])
                _set_state(ew_knowledge_notice="記憶已移除。原始書籍與歷史實驗數值保留。")
                if errors:
                    _set_state(ew_knowledge_warning="；".join(errors))
                st.rerun()
            except WRITE_ERRORS as error:
                st.error(str(error))


def _memory_actions(store, memory, connection):
    if memory["status"] == "deleted":
        return
    memory_id = memory["id"]
    with st.container(horizontal=True):
        st.button(tr("編輯記憶", "Edit memory"), key=f"ew_edit_memory_{memory_id}", icon=":material/edit:",
                  on_click=_set_state, kwargs={"ew_edit_memory_id": memory_id,
                      "ew_edit_memory_revision": memory.get("revision", 1),
                      "ew_memory_edit_title": memory.get("title", ""),
                      "ew_memory_edit_text": memory["text"], "ew_delete_memory_id": None})
        learn = st.button(tr("更新 Agent 理解", "Update agent interpretation"), key=f"ew_learn_memory_{memory_id}",
                          icon=":material/auto_stories:", disabled=not connection[3] or memory["status"] != "active")
        st.button(tr("移除記憶", "Remove memory"), key=f"ew_delete_memory_{memory_id}", icon=":material/delete:",
                  on_click=_set_state, kwargs={"ew_delete_memory_id": memory_id,
                      "ew_delete_memory_revision": memory.get("revision", 1), "ew_edit_memory_id": None})
    if learn:
        try:
            result = _run_learning(store, connection, memory_id=memory_id)
            _notice_after_learning("已處理這條記憶的學習請求。", result)
            st.rerun()
        except WRITE_ERRORS as error:
            st.error(str(error))
    _edit_memory(store, memory, connection)
    _delete_memory(store, memory, connection)


def _add_memory(store, source_id, connection):
    if st.session_state.get("ew_add_memory_source") != source_id:
        return
    generation = st.session_state.get("ew_add_memory_generation", 0)
    with st.container(border=True):
        st.subheader(tr("新增本書記憶", "Add a memory to this book"), anchor=False)
        with st.form(f"ew_add_memory_form_{source_id}_{generation}", clear_on_submit=False):
            title = st.text_input(tr("新記憶標題", "New memory title"), max_chars=200, key=f"ew_new_memory_title_{generation}")
            text = st.text_area(tr("新記憶內容", "New memory text"), height=200, max_chars=24000, key=f"ew_new_memory_text_{generation}")
            st.caption(tr("新增內容標記為使用者補充，不會被當作書中原話。", "This entry will be labeled as a user addition so readers can distinguish it from the author's original text."))
            added = st.form_submit_button(tr("新增並儲存記憶", "Save new memory"), type="primary", icon=":material/add:")
        st.button(tr("取消新增記憶", "Cancel new memory"), key="ew_new_memory_cancel", on_click=_set_state,
                  kwargs={"ew_add_memory_source": None})
        if added:
            try:
                memory = store.add_memory(source_id, text, title)
                _set_state(ew_add_memory_source=None, ew_add_memory_generation=generation + 1)
                result = _run_learning(store, connection, memory_id=memory["id"]) if connection[3] else {}
                _notice_after_learning("新記憶已保存。" if connection[3] else "新記憶已保存，Agent 理解等待更新。", result)
                st.rerun()
            except WRITE_ERRORS as error:
                st.error(str(error))


def _memory_detail(store, catalog, memory_id, navigate, connection=(None, None, None, False)):
    try:
        detail = store.memory_detail(memory_id)
    except (ValueError, TypeError) as error:
        st.warning(str(error))
        return
    memory = detail["memory"]
    st.subheader(tr(f"記憶 #{memory['id']}", f"Memory #{memory['id']}"), anchor=False)
    if memory["status"] == "deleted":
        st.warning(tr("記憶或相關來源已刪除，記憶內容已清除。歷史實驗仍可查看。", "This memory or its source was deleted. The content was cleared. Historical experiments are still available."))
    else:
        st.markdown("**" + (memory.get("title") or tr(f"記憶 #{memory['id']}", f"Memory #{memory['id']}")) + "**")
        st.caption(tr("使用者修訂", "User revision") if memory.get("edited") else display_label(KINDS.get(memory["kind"], memory["kind"])))
        if memory["status"] == "stale":
            st.warning(tr("父記憶已變更，這條衍生記憶待修訂，暫不供研究使用。", "A parent memory changed. Review this derived memory before using it for research."))
        if memory["locator"]:
            st.text(memory["locator"])
        st.text(memory["text"])
        images = _original_images(store, memory, expanded=True)
        _understanding(memory, images)
        _memory_actions(store, memory, connection)
        if memory.get("card"):
            with st.expander(tr("蒸餾記憶卡", "Distilled memory card")):
                st.json(memory["card"], expanded=False)
    st.subheader(tr("原文來源", "Original source"), anchor=False)
    for source in detail["sources"]:
        st.text(source["title"])
        if source["status"] == "deleted":
            st.caption(tr("來源已刪除", "Source deleted"))
        st.button(tr("查看原文來源", "View original source"), key=f"ew_memory_source_{source['id']}",
                  on_click=navigate, args=("知識庫",),
                  kwargs={"ew_source_id": source["id"], "ew_memory_id": memory["id"]})
    if detail["parents"]:
        st.subheader(tr("衍生自哪些記憶", "Parent memories"), anchor=False)
        for parent in detail["parents"]:
            st.button(tr(f"查看父記憶 #{parent['id']}", f"View parent memory #{parent['id']}"), key=f"ew_parent_{parent['id']}",
                      on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": parent["id"]})
    from .knowledge_graph_ui import show_memory_connections
    show_memory_connections(store, memory, navigate, connection)
    st.subheader(tr("實驗回饋", "Experiment feedback"), anchor=False)
    st.caption(tr("這些是事後人工註記。判定及說明會附在記憶上，不會改寫原文或自動採用策略。", "These are retrospective annotations. Your verdict and notes are attached to the memory without changing the source or adopting a strategy."))
    for evidence in detail["evidence"]:
        with st.container(border=True):
            if evidence.get("deleted_at"):
                st.caption(tr("來源已刪除 · 證據說明已清除", "Source deleted · Evidence notes cleared"))
            else:
                st.caption(display_label(VERDICTS.get(evidence["verdict"], evidence["verdict"])))
                st.text(evidence["summary"])
                if evidence.get("memory_changed"):
                    st.caption(tr(f"這份證據依據記憶第 {evidence.get('memory_revision', '—')} 版；記憶後來已修訂。", f"This evidence cites revision {evidence.get('memory_revision', '—')}. The memory has since been edited."))
            st.text(evidence["experiment_id"])
            st.button(tr("查看實驗結果", "View experiment results"), key=f"ew_evidence_{evidence['id']}", on_click=navigate,
                      args=("回撤反查",), kwargs={"ew_trace_id": evidence["experiment_id"]})
    if not detail["evidence"]:
        st.info(tr("尚未補充實驗回饋。", "No experiment feedback yet."))
    if memory["status"] != "active":
        return
    entries = catalog.list_experiments()
    choices = {entry["id"]: entry.get("label", entry["id"]) for entry in entries}
    if choices:
        with st.expander(tr("新增實驗回饋", "Add experiment feedback"), expanded=False):
            with st.form(f"ew_evidence_form_{memory_id}", clear_on_submit=True):
                experiment_id = st.selectbox(tr("關聯實驗", "Linked experiments"), list(choices), format_func=choices.get,
                                             key=f"ew_evidence_experiment_{memory_id}")
                verdict = st.selectbox(tr("回饋判定", "Verdict"), list(VERDICTS), format_func=lambda value: display_label(VERDICTS[value]),
                                       index=2, key=f"ew_evidence_verdict_{memory_id}")
                summary = st.text_area(tr("回饋說明", "Feedback notes"), max_chars=8000, key=f"ew_evidence_summary_{memory_id}")
                submitted = st.form_submit_button(tr("儲存實驗回饋", "Save experiment feedback"), type="primary")
            if submitted:
                try:
                    if experiment_id not in choices:
                        raise ValueError("請選擇仍可查閱的歷史實驗。")
                    store.add_evidence(memory_id, experiment_id, verdict, summary)
                    _set_state(ew_knowledge_notice="實驗回饋已保存。")
                    st.rerun()
                except WRITE_ERRORS as error:
                    st.error(str(error))


def _book_memories(store, source_id, navigate, connection, root=None):
    try:
        detail = store.source_detail(source_id)
    except ValueError as error:
        st.warning(str(error))
        return
    source = detail["source"]
    st.subheader(source["title"] or tr("已刪除來源", "Deleted source"), anchor=False)
    if source["status"] == "deleted":
        st.warning(tr("來源已刪除，相關記憶與摘要已清理。歷史實驗數值保留。", "This source was deleted and its memories and summaries cleared. Historical experiment values remain available."))
        _experiment_links(detail["experiments"], navigate, f"book-{source_id}")
        return
    from .book_learning_ui import show_learning_panel
    st.button(tr("與本書對話", "Discuss this book"), key=f"ew_chat_book_{source_id}", icon=":material/chat_bubble:",
              on_click=navigate, args=("Agent 對話",), kwargs={"chat_book_id": source_id})
    learning_job = show_learning_panel(store, source_id, connection)
    whole_book_running = bool(learning_job and learning_job.get("status") == "running")
    _book_summary(source, navigate)
    st.caption(tr("學習摘要只涵蓋已完成理解的有效記憶，不代表整本書已驗證。", "The summary covers active memories with completed interpretations. It does not validate the entire book."))
    with st.container(horizontal=True):
        st.button(tr("新增記憶", "Add memory"), key=f"ew_add_memory_{source_id}", type="primary", icon=":material/add:",
                  on_click=_set_state, kwargs={"ew_add_memory_source": source_id})
        batch = st.button(tr("學習待更新記憶（最多 5 條）", "Study pending memories (up to 5)"), key=f"ew_learn_book_{source_id}",
                          icon=":material/auto_stories:", disabled=not connection[3] or whole_book_running)
        refresh = st.button(tr("更新書籍摘要", "Update book summary"), key=f"ew_summarize_book_{source_id}",
                            icon=":material/summarize:", disabled=not connection[3] or whole_book_running)
        st.button(tr("查看書籍原文", "View original book text"), key=f"ew_book_original_{source_id}", on_click=navigate,
                  args=("知識庫",), kwargs={"ew_source_id": source_id, "ew_memory_id": None})
    st.caption(tr("本批最多 5 次理解請求；書籍摘要另按內容分批更新，每本最多 16 次。只有儲存或按學習按鈕才會送出模型請求。", "This batch makes up to five interpretation requests and up to 16 summary requests per book. Requests run only when you save or select a learning action."))
    if batch or refresh:
        try:
            result = _run_learning(store, connection, source_id=source_id, batch=batch)
            message = (f"本批完成 {result.get('completed', 0)} 條，失敗 {result.get('failed', 0)} 條，"
                       f"剩餘 {result.get('remaining', 0)} 條待更新。") if batch else "已處理書籍摘要更新。"
            _notice_after_learning(message, result)
            st.rerun()
        except WRITE_ERRORS as error:
            st.error(str(error))
    _add_memory(store, source_id, connection)
    if root is not None:
        from .book_research_ui import show_book_research
        show_book_research(store, source_id, root, navigate, connection)
    st.divider()
    st.subheader(tr("本書記憶", "Book memories"), anchor=False)
    query = st.text_input(tr("搜尋本書記憶", "Search this book's memories"), key=f"ew_book_memory_search_{source_id}").strip().casefold()
    include_deleted = st.checkbox(tr("顯示已移除記憶", "Include removed memories"), key=f"ew_book_deleted_{source_id}")
    memories = [m for m in detail["memories"] if include_deleted or m["status"] != "deleted"]
    if query:
        memories = [m for m in memories if query in (m.get("title", "") + " " + m["text"]).casefold()]
    stale = sum(m["status"] == "stale" for m in memories)
    st.caption(tr(f"{len(memories)} 條記憶", f'{len(memories)} memories') + (tr(f" · {stale} 條衍生記憶待修訂", f' · {stale} derived memories need review') if stale else ""))
    if not memories:
        st.info(tr("目前沒有符合條件的記憶。你可以新增本書記憶，或調整搜尋條件。", "No matching memories. Add a memory or adjust your search."))
    for memory in _slice(memories, f"ew_book_memories_page_{source_id}", "本書記憶頁次", size=8):
        with st.container(border=True):
            st.markdown("**" + (memory.get("title") or memory.get("locator") or tr(f"記憶 #{memory['id']}", f"Memory #{memory['id']}")) + "**")
            st.caption(tr(f"#{memory['id']} · 第 {memory.get('revision', 1)} 版 · ", f"#{memory['id']} · Revision {memory.get('revision', 1)} · ")
                       + (tr("使用者修訂", "User revision") if memory.get("edited") else display_label(KINDS.get(memory["kind"], memory["kind"])))
                       + tr(f" · {memory['evidence_count']} 則實驗回饋", f" · {memory['evidence_count']} experiment annotations"))
            if memory["status"] == "deleted":
                st.caption(tr("記憶已移除，內容與相關理解不再供研究使用。", "This memory was removed. Its content and interpretations are excluded from research."))
            else:
                if memory["status"] == "stale":
                    st.warning(tr("父記憶已變更，這條衍生記憶待修訂。", "A parent memory changed. This derived memory needs review."))
                if memory.get("locator"):
                    st.caption(memory["locator"])
                st.text(memory["text"][:600] + ("…" if len(memory["text"]) > 600 else ""))
                if len(memory["text"]) > 600:
                    with st.expander(tr("閱讀完整記憶", "Read full memory")):
                        st.text(memory["text"])
                images = _original_images(store, memory)
                _understanding(memory, images)
                _memory_actions(store, memory, connection)
            st.button(tr("查看記憶與來源", "View memory and sources"), key=f"ew_open_memory_{memory['id']}", on_click=navigate,
                      args=("記憶追溯",), kwargs={"ew_memory_book_id": source_id, "ew_memory_id": memory["id"]})


def show_memories(store, catalog, navigate, *, provider_id=None, model=None, api_key=None, ready=False):
    """Browse book groups, edit memories and learn only after explicit actions."""
    connection = (provider_id, model, api_key, bool(ready and api_key))
    st.caption(tr("按書籍整理記憶，連接相關知識與反例，並保留原文與實驗追溯。", "Organize memories by book, connect supporting or conflicting knowledge, and trace original passages and experiments."))
    st.button(tr("在識海星圖中查看", "Open in the knowledge map"), key="ew_open_constellation", icon=":material/hub:",
              on_click=navigate, args=("識海星圖",), kwargs={
                  "ew_star_selected": st.session_state.get("ew_memory_id"),
                  "ew_star_local": bool(st.session_state.get("ew_memory_id"))})
    if notice := st.session_state.pop("ew_knowledge_notice", None):
        st.success(notice)
    if warning := st.session_state.pop("ew_knowledge_warning", None):
        st.warning(warning)
    if connection[3]:
        st.caption(tr("儲存新增或修訂內容後，會使用設定中所選的模型自動更新理解與書籍摘要。", "Saving a new or edited memory uses the model selected in Settings to update its interpretation and book summary."))
        st.caption(tr("單條理解使用 1 次請求；書籍摘要依內容分批更新，每本最多 16 次。請求可能產生模型費用。", "Each interpretation uses one request. Summaries use up to 16 requests per book. Model charges may apply."))
    else:
        st.info(tr("可先新增、修改或移除記憶。到「設定 → AI 與研究」配置連線後，儲存會自動更新理解；現有待更新項目可按學習按鈕處理。", "You can add, edit or remove memories now. Configure a connection under Settings → AI and research to update interpretations when saving. Use the learning controls for pending items."))
    if memory_id := st.session_state.get("ew_memory_id"):
        try:
            source_ids = store.memory_detail(memory_id)["memory"]["source_ids"]
        except (ValueError, TypeError):
            source_ids = []
        book_id = st.session_state.get("ew_memory_book_id")
        if book_id not in source_ids:
            book_id = source_ids[0] if source_ids else None
        with st.container(horizontal=True):
            if book_id:
                st.button(tr("返回本書記憶", "Back to book memories"), key="ew_back_book_memories", on_click=navigate,
                          args=("記憶追溯",), kwargs={"ew_memory_book_id": book_id, "ew_memory_id": None})
            st.button(tr("返回全部書籍", "Back to all books"), key="ew_all_memories", on_click=navigate,
                      args=("記憶追溯",), kwargs={"ew_memory_book_id": None, "ew_memory_id": None})
        _memory_detail(store, catalog, memory_id, navigate, connection)
        return
    if source_id := st.session_state.get("ew_memory_book_id"):
        st.button(tr("返回全部書籍", "Back to all books"), key="ew_all_memory_books", on_click=navigate,
                  args=("記憶追溯",), kwargs={"ew_memory_book_id": None, "ew_memory_id": None})
        _book_memories(store, source_id, navigate, connection, root=getattr(catalog, 'root', None))
        return
    from .knowledge_graph_ui import show_relationship_overview
    show_relationship_overview(store, navigate)
    query = st.text_input(tr("搜尋書籍或記憶", "Search books or memories"), key="ew_memory_search").strip().casefold()
    sources = store.list_sources(include_deleted=False)
    if query:
        matching = {source_id for memory in store.list_memories(query) for source_id in memory["source_ids"]}
        sources = [s for s in sources if query in s["title"].casefold() or s["id"] in matching]
    st.caption(tr(f"共 {len(sources)} 本書籍／經驗來源", f'{len(sources)} books and experience sources'))
    if not sources:
        st.info(tr("目前沒有符合條件的書籍或經驗。可先到知識庫加入來源。", "No matching books or experiences. Add a source in the knowledge base."))
        st.button(tr("前往知識庫", "Go to knowledge base"), key="ew_memory_add_source", on_click=navigate, args=("知識庫",))
    for source in _slice(sources, "ew_memory_books_page", "書籍頁次"):
        with st.container(border=True):
            st.subheader(source["title"], anchor=False)
            st.caption(tr(f"{'個人經驗' if source['kind'] == 'experience' else '書籍'} · "
                       f"{source['memory_count']} 條有效記憶 · {source['experiment_count']} 份關聯實驗", f"{('Personal experience' if source['kind'] == 'experience' else 'Book')} · {source['memory_count']} active memories · {source['experiment_count']} linked experiments"))
            _book_summary(source, navigate, compact=True)
            st.button(tr("查看本書記憶", "View book memories"), key=f"ew_open_memory_book_{source['id']}",
                      type="primary", icon=":material/menu_book:", on_click=navigate,
                      args=("記憶追溯",), kwargs={"ew_memory_book_id": source["id"], "ew_memory_id": None})
