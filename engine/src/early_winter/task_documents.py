"""Conversation-scoped assistant attachments, independent of the knowledge library."""
from contextlib import closing
from datetime import date, datetime, time, timezone
from hashlib import sha256
from heapq import nlargest
from pathlib import Path, PurePosixPath
import re
import sqlite3

from .workbench.knowledge_excerpt import select_excerpt
from .workbench.knowledge_retrieval import normalize, query_terms

IMAGE_TYPES = ("png", "jpg", "jpeg", "webp")
VISUAL_TYPES = ("pptx", *IMAGE_TYPES)
FORMATS = ("pdf", "epub", "txt", "md", "csv", "xlsx", "xls", *VISUAL_TYPES)
MAX_FILES = 8
_EXPLICIT = re.compile(r"附件|檔案|文件|文檔|档案|文档|上傳|上传|attach|document|uploaded|these files", re.I)


def _path(store_path):
    path = Path(store_path)
    return path.with_name(path.stem + ".task-files.sqlite3")


def prepare(uploads):
    from memory_training.knowledge_import import extract_document, MAX_FILE_BYTES

    if len(uploads) > MAX_FILES:
        raise ValueError("一次最多八份文件。 / Attach at most eight files at a time.")
    documents = []
    image_bytes = 0
    for upload in uploads:
        name = PurePosixPath(upload.name.replace("\\", "/")).name
        if not name or len(name) > 255 or any(ord(c) < 32 for c in name):
            raise ValueError("文件名稱無效。 / Invalid filename.")
        if getattr(upload, "size", 0) > MAX_FILE_BYTES:
            raise ValueError("每份附件上限為 20 MiB。 / Each attachment is limited to 20 MiB.")
        body = upload.getvalue()
        kind = Path(name).suffix.lower().lstrip(".")
        if kind in IMAGE_TYPES:
            from memory_training.knowledge_images import MAX_TOTAL_IMAGE_BYTES, validate_images
            image_bytes += len(body)
            if image_bytes > MAX_TOTAL_IMAGE_BYTES:
                raise ValueError("本次圖片合計不可超過 20 MiB。 / Images must total at most 20 MiB.")
            image, = validate_images([dict(filename=name, data=body)])
            sections = [dict(locator="原圖", text=f"{name} · {image['width']} × {image['height']}")]
            documents.append((name, sha256(body).hexdigest(), body, sections))
            continue
        if kind == "pptx":
            from .slide_reader import read_slides
            slides = read_slides(body, text_only=True)
            sections = [dict(locator=f"第 {s['page']} 頁 · 投影片",
                             text=s["text"] or f"投影片 {s['page']} · 無內嵌文字")
                        for s in slides]
            documents.append((name, sha256(body).hexdigest(), body, sections))
            continue
        if Path(name).suffix.lower() in (".csv", ".xls", ".xlsx"):
            if not body or len(body) > 4 * 1024 * 1024:
                raise ValueError("交易表格附件須在 4 MiB 以內。 / Execution tables must be within 4 MiB.")
            kind = "交易日誌 / execution journal"
            if name.lower().endswith(".csv"):
                header = body[:4096].decode("utf-8-sig", "replace").splitlines()[0]
                if {"date", "symbol", "close"} <= set(s.strip().lower() for s in header.split(",")):
                    kind = "交易日誌收市價 / journal closing prices"
            sections = [dict(locator="原始表格 / Original table", text=kind)]
            documents.append((name, sha256(body).hexdigest(), body, sections))
            continue
        try:
            # Keep the original bytes of image-only PDFs. The strategy reader
            # runs local OCR only for requested pages, outside the upload path.
            parsed = extract_document(name, body, allow_image_only_pdf=True)
        except ValueError as exc:
            raise ValueError(f"{name} · {exc}") from exc
        documents.append((name, sha256(body).hexdigest(), body, parsed["sections"]))
    return documents


def save(store_path, conversation_id, documents):
    if not conversation_id:
        raise ValueError("A conversation is required.")
    path = _path(store_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS attachments(
            cid TEXT, digest TEXT, filename TEXT, uploaded_at TEXT, original BLOB,
            PRIMARY KEY(cid,digest))""")
        db.execute("""CREATE TABLE IF NOT EXISTS passages(
            cid TEXT, digest TEXT, section INTEGER, locator TEXT, content TEXT,
            PRIMARY KEY(cid,digest,section))""")
        for title, digest, body, sections in documents:
            inserted = db.execute("INSERT OR IGNORE INTO attachments VALUES (?,?,?,?,?)",
                                  (conversation_id, digest, title, stamp, body)).rowcount
            if inserted:
                db.executemany("INSERT INTO passages VALUES (?,?,?,?,?)", (
                    (conversation_id, digest, index, section["locator"], section["text"])
                    for index, section in enumerate(sections, 1)))


def _deadline(cutoff):
    if cutoff is None:
        return datetime.now(timezone.utc).isoformat()
    if isinstance(cutoff, date) and not isinstance(cutoff, datetime):
        cutoff = datetime.combine(cutoff, time.max, tzinfo=timezone.utc)
    if isinstance(cutoff, str):
        if len(cutoff) == 10:
            cutoff = datetime.combine(date.fromisoformat(cutoff), time.max, tzinfo=timezone.utc)
        else:
            cutoff = datetime.fromisoformat(cutoff)
    return (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _read(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


_PASSAGES = """SELECT a.digest,a.filename,a.uploaded_at,p.section,p.locator,p.content
    FROM attachments a JOIN passages p ON p.cid=a.cid AND p.digest=a.digest
    WHERE a.cid=? AND julianday(a.uploaded_at)<=julianday(?)"""


def _reference(row, excerpt, offset):
    digest, title, uploaded_at, section, locator, _ = row
    ref = dict(id=f"task_document:{digest}:{section}", doc_id=digest, note_id=section, version=digest,
               origin="task_document", title=title, date=uploaded_at, url="", locator=locator, excerpt=excerpt,
               offset=offset, length=len(excerpt), excerpt_sha256=sha256(excerpt.encode()).hexdigest())
    if page := re.match(r"第\s*(\d+)\s*頁", locator):
        ref["page"] = int(page[1])
    return ref


def search(store_path, conversation_id, query, *, cutoff=None, limit=6):
    if not store_path or not conversation_id or not query or limit <= 0 or not _path(store_path).is_file():
        return []
    explicit = _EXPLICIT.search(query)
    terms = query_terms(query)
    def candidates(rows):
        for row in rows:
            text = normalize(row[-1])
            title = normalize(row[1])
            score = sum(min(len(t), 7) for t in terms if t in text or t in title)
            if score or explicit:
                yield score, row[2], -row[3], row
    with _read(_path(store_path)) as db:
        rows = db.execute(_PASSAGES, (conversation_id, _deadline(cutoff)))
        # At least one excerpt per matching attachment before second/third passages.
        best_by_file = {}
        for candidate in candidates(rows):
            digest = candidate[-1][0]
            best_by_file[digest] = nlargest(limit, [*best_by_file.get(digest, ()), candidate])
    ranked_files = sorted(best_by_file.values(), key=lambda hits:hits[0], reverse=True)
    output = []
    for position in range(limit):
        for hits in ranked_files:
            if position < len(hits):
                row = hits[position][-1]
                excerpt = select_excerpt(row[-1], terms, 700)[0]
                output.append(_reference(row, excerpt, row[-1].index(excerpt)))
                if len(output) == limit:
                    return output
    return output


def resolve(store_path, conversation_id, ref, *, cutoff=None):
    if not store_path or not conversation_id or not _path(store_path).is_file():
        return None
    with _read(_path(store_path)) as db:
        row = db.execute(_PASSAGES + " AND a.digest=? AND p.section=?",
                         (conversation_id, _deadline(cutoff), ref.get("doc_id"), ref.get("note_id"))).fetchone()
    start, length = ref.get("offset"), ref.get("length")
    if not row or type(start) is not int or type(length) is not int or start < 0 or not 0 < length <= 700:
        return None
    excerpt = row[-1][start:start + length]
    current = _reference(row, excerpt, start)
    if any(current[key] != ref.get(key) for key in ("id", "version", "length", "excerpt_sha256")):
        return None
    return current


def list_files(store_path, conversation_id, *, include_uploaded_at=False):
    if not store_path or not conversation_id or not _path(store_path).is_file():
        return []
    with _read(_path(store_path)) as db:
        columns = "digest,filename,uploaded_at" if include_uploaded_at else "digest,filename"
        return db.execute(f"SELECT {columns} FROM attachments WHERE cid=? ORDER BY uploaded_at DESC,filename",
                          (conversation_id,)).fetchall()


def read_original(store_path, conversation_id, digest):
    with _read(_path(store_path)) as db:
        row = db.execute("SELECT original FROM attachments WHERE cid=? AND digest=?", (conversation_id,digest)).fetchone()
    if not row or sha256(row[0]).hexdigest() != digest:
        raise ValueError("附件已無法讀取。 / The attachment is unavailable.")
    return row[0]


def index_visual_text(store_path, conversation_id, digest, page, ordinal, text):
    """Append a distinct, stable OCR passage without renumbering prior citations."""
    if not text.strip():
        return
    locator = f"第 {page} 頁 · 圖 {ordinal} · OCR" if page else "原圖 · OCR"
    with closing(sqlite3.connect(_path(store_path), timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        args = (conversation_id, digest)
        if not db.execute("SELECT 1 FROM attachments WHERE cid=? AND digest=?", args).fetchone():
            raise ValueError("找不到本次對話的附件。")
        if not db.execute("SELECT 1 FROM passages WHERE cid=? AND digest=? AND locator=?",
                          (*args, locator)).fetchone():
            db.execute("""INSERT INTO passages (cid,digest,section,locator,content)
                          SELECT ?,?,coalesce(max(section),0)+1,?,? FROM passages WHERE cid=? AND digest=?""",
                       (*args, locator, text.strip()[:50000], *args))
