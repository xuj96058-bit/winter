"""Import chat attachments as ordinary, revocable knowledge sources."""
from pathlib import PurePosixPath
import sqlite3

from memory_training.knowledge_import import MAX_FILE_BYTES
from .knowledge_chat import MAX_SOURCES


CHAT_FILE_TYPES = ("pdf", "epub", "txt", "md")


def import_chat_files(store, uploads):
    """Return unique usable source IDs in input order and any per-file errors.

    Each successful file is committed by KnowledgeStore. Retrying the same
    upload reuses its source even if another file in the batch failed.
    """
    if not uploads or len(uploads) > MAX_SOURCES:
        return [], [f"請選擇 1 至 {MAX_SOURCES} 份文件。"]

    source_ids, errors = [], []
    for upload in uploads:
        filename = PurePosixPath(upload.name.replace("\\", "/")).name
        suffix = PurePosixPath(filename).suffix
        try:
            if suffix.lower().lstrip(".") not in CHAT_FILE_TYPES:
                raise ValueError("請使用 PDF、EPUB、TXT 或 Markdown（.md）。")
            if getattr(upload, "size", 0) > MAX_FILE_BYTES:
                raise ValueError("每份文件最多 20 MB。")
            # Preserve the file extension for long titles in the source picker.
            title = filename if len(filename) <= 200 else filename[:200 - len(suffix)] + suffix
            source = store.import_source(filename, upload.getvalue(), title=title, share_pdf=False)
        except ValueError as error:
            errors.append(f"{filename or '未命名檔案'}：{error}")
        except (OSError, sqlite3.Error):
            errors.append(f"{filename}：讀取或儲存文件失敗，請再試一次。")
        else:
            if source["id"] not in source_ids:
                source_ids.append(source["id"])
    return source_ids, errors
