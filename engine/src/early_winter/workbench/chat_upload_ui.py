"""Attach uploaded knowledge sources to a single quick chat."""
import sqlite3

import streamlit as st

from .chat_uploads import CHAT_FILE_TYPES, import_chat_files
from .knowledge_chat import MAX_SOURCES


def document_input(store, knowledge, chat_id, selected_sources, *, uploaded_ids, ready, busy, as_of):
    key = f"ew_doc_prompt_{chat_id}"
    pending = st.session_state.pop("ew_doc_submission", {})
    question = ""
    if pending.get("chat_id") == chat_id:
        errors = pending["errors"]
        if not errors and not set(pending["sources"]).issubset(selected_sources):
            errors = ["文件範圍已變更，請確認已附文件後再送出。"]
        if errors:
            for error in errors:
                st.warning(error)
        if errors or busy or not ready:
            st.session_state[key] = pending["text"]
        else:
            question = pending["text"] or "請根據每份文件的原文，整理重點、依據與限制，並標明文件名稱及記憶編號。"

    submission = st.bottom.chat_input("輸入問題，或附上文件讓 Agent 解讀…", key=key,
        accept_file="multiple", file_type=list(CHAT_FILE_TYPES), max_upload_size=20,
        max_chars=12000, disabled=not ready or busy, submit_mode="disable")
    if not submission:
        return question
    if not submission.files:
        return submission.text

    text = submission.text.strip()
    source_ids, errors = [], []
    if as_of is not None:
        errors.append("請先關閉知識時間限制，再附上新文件。")
    else:
        source_ids, errors = import_chat_files(knowledge, submission.files)
        if len(set(selected_sources) | set(source_ids)) > MAX_SOURCES:
            errors.append(f"本次選取超過 {MAX_SOURCES} 份來源。請在「附加資料」移除部分來源，再附檔送出。")
        elif source_ids:
            try:
                if chat_id == "new":
                    chat_id = store.create_chat("文件解讀", upload_source_ids=source_ids)
                else:
                    store.add_chat_uploads(chat_id, source_ids, eligible_source_ids=lambda: (
                        row["id"] for row in knowledge.list_sources(include_deleted=False)))
                if not uploaded_ids:
                    manual = [sid for sid in selected_sources if sid not in source_ids]
                    if manual:
                        st.session_state[f"ew_upload_book_{chat_id}"] = manual[0]
                        st.session_state[f"ew_upload_related_{chat_id}_{manual[0]}"] = manual[1:]
            except ValueError as error:
                errors.append(str(error))
            except (OSError, sqlite3.Error):
                errors.append("無法把文件附到此對話，請重新送出。")
    st.session_state["ew_doc_submission"] = {
        "chat_id": chat_id, "sources": source_ids, "text": text, "errors": errors,
    }
    st.session_state["next_chat"] = chat_id
    st.rerun()


def upload_controls(store, chat_id, attached, sources):
    if not attached:
        return
    with st.expander("管理已上傳文件"):
        st.caption("移除後，文件仍可在知識庫找到。")
        for source_id in attached:
            st.button("移除 " + sources[source_id]["title"], icon=":material/close:",
                      key=f"ew_unlink_{chat_id}_{source_id}", on_click=store.remove_chat_upload,
                      args=(chat_id, source_id))
