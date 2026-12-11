"""Search shared document pages from the knowledge library without a model connection."""
from pathlib import Path
import sqlite3
from urllib.parse import urldefrag

import streamlit as st

from .i18n import tr


def _page_download(store_path, doc_id, page, filename, key):
    from early_winter.document_library import read_page_pdf

    def original_page():
        return read_page_pdf(doc_id, page, store_path=store_path)

    st.download_button(tr(f"下載原始第 {page} 頁", f"Download original page {page}"), original_page,
                       file_name=f"{Path(filename).stem}-p{page}.pdf", mime="application/pdf",
                       icon=":material/download:", key=key, on_click="ignore")


def show_pdf_search(store_path, doc_id=None, *, scope=None, label=None):
    department_view = scope is not None
    scope = scope or doc_id or "all"
    if label is None:
        label = tr("搜尋這份 PDF 的內容", "Search inside this PDF") if doc_id else tr("查共享文件", "Search shared documents")
    query = st.text_input(label, key=f"ew_pdf_query_{scope}", max_chars=1000,
                          placeholder=tr("輸入公司名稱、科目或圖表用語", "Enter a company, line item or chart term")).strip()
    if not query:
        return
    from early_winter.document_library import search_pages
    try:
        matches = search_pages(query, doc_id=doc_id, limit=5, store_path=store_path, department=department_view)
    except (ValueError, OSError, sqlite3.Error) as error:
        st.error(str(error))
        return
    if not matches:
        st.info(tr("這個範圍內找不到符合的文件頁。", "No matching pages in this search scope."))
    for row in matches:
        page = row["page"]
        with st.container(border=True):
            st.text(tr(f"{row['filename']} · 第 {page} 頁", f"{row['filename']} · Page {page}"))
            st.text(row["excerpt"])
            for warning in row.get("warnings", []):
                st.caption(warning)
            if row.get("source_url"):
                source_page = f"{urldefrag(row['source_url']).url}#page={page}"
                st.link_button(tr(f"開啟官方文件第 {page} 頁", f"Open official document at page {page}"), source_page,
                               key=f"ew_pdf_url_{scope}_{row['doc_id']}_{page}")
            _page_download(store_path, row["doc_id"], page, row["filename"], f"ew_pdf_hit_{scope}_{row['doc_id']}_{page}")


def show_source_pdf(store, source):
    from early_winter.document_library import document_info
    from early_winter.document_parser import parser_revision

    source_id = source["id"]
    try:
        doc_id = store.shared_pdf(source_id)
        if not doc_id:
            st.caption(tr("建立逐頁索引後可直接開啟原始 PDF 頁碼。部門讀取範圍可在設定調整。", "A page index lets you open the original PDF page. Department access is controlled in Settings."))
            if not st.button(tr("建立 PDF 逐頁索引", "Index PDF pages"), key=f"ew_share_pdf_{source_id}"):
                return
            with st.spinner(tr("正在本機建立頁面索引…", "Indexing pages locally…")):
                doc_id = store.share_pdf(source_id)
        info = document_info(doc_id, store_path=store.path)
        if not info:
            st.warning(tr("無法讀取此文件的頁面索引。", "The page index for this document is unavailable."))
            return
        if info["retryable"] or info["parser_revision"] != parser_revision():
            if st.button(tr("重試本機頁面解析", "Retry local page extraction"), key=f"ew_retry_pdf_{source_id}"):
                with st.spinner(tr("正在本機重新解析…", "Reprocessing pages locally…")):
                    store.share_pdf(source_id)
                st.rerun()
        page_count = info["page_count"]
        st.caption(tr(f"PDF 逐頁索引收錄 {page_count} 頁。", f"The PDF index contains {page_count} pages."))
        if info["parser"]:
            st.caption(tr("本機解析器", "Local parser") + " · " + ", ".join(info["parser"]))
        if info["warnings"]:
            with st.expander(tr("頁面解析提示", "Page extraction notes")):
                st.text("\n".join(info["warnings"]))
        show_pdf_search(store.path, doc_id)
        page = st.number_input(tr("原始 PDF 頁碼", "Original PDF page"), min_value=1, max_value=page_count,
                               step=1, key=f"ew_pdf_page_{source_id}")
        _page_download(store.path, doc_id, page, info["filename"], f"ew_pdf_original_{source_id}_{page}")
    except (ValueError, OSError, sqlite3.Error) as error:
        st.error(str(error))
