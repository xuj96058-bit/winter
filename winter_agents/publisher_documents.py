"""Small, auditable samples of HKEX issuer filings. Only follow official document paths."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import monotonic

from early_winter_news.feeds import FeedFetchError
from early_winter_news.public_research import Document


HKEX_DOC = re.compile(r"https://www1\.hkexnews\.hk/listedco/listconews/sehk/"
                      r"(?P<year>\d{4})/(?P<day>\d{4})/(?P=year)(?P=day)\d{4,9}\.(pdf|htm)")
MAX_DOCUMENTS = 8
MAX_BYTES = 6 * 1024 * 1024


def _extract(raw):
    """Give the PDF parser a time limit and keep its log and environment out of Winter."""
    if not raw.startswith(b"%PDF-") or len(raw) > MAX_BYTES:
        raise FeedFetchError("Not a supported PDF")
    worker = Path(__file__).with_name("publisher_pdf_worker.py")
    result = subprocess.run([sys.executable, "-I", "-B", str(worker)], timeout=9, check=False,
                            env={k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP") if k in os.environ},
                            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or len(result.stdout) > 100_000:
        raise FeedFetchError("Issuer PDF could not be read")
    item = json.loads(result.stdout)
    if item.get("needs_ocr"):
        return _scan(raw, item["pages"])
    return item


def _scan(raw, pages):
    """Use the installed, offline document worker only for short image-only exhibits."""
    from early_winter import document_parser

    if pages > 2 or document_parser.parser_revision().split(":")[-1] != "ocr":
        raise FeedFetchError("A short document and the optional OCR environment are required")
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP", "TMP",
               "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "LANG", "LC_ALL"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false", ANONYMIZED_TELEMETRY="false")
    with tempfile.TemporaryDirectory(prefix="winter-issuer-") as directory:
        run = subprocess.run([str(document_parser.worker_python()), "-I", "-B", str(document_parser.WORKER)],
                             timeout=25, check=False, env=env, cwd=directory, input=raw, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines = []
    if not run.returncode:
        for line in run.stdout.splitlines():
            page = json.loads(line)
            if (page.get("parser", "").endswith("rapidocr") and not page.get("retryable") and
                    1 <= page["page"] <= pages and page["text"].strip()):
                lines.append(f"[p.{page['page']} OCR, verify against original] {page['text']}")
    text = "\n".join(lines)[:12000]
    if not lines or sum(c.isalpha() for c in text) < 100:
        raise FeedFetchError("OCR did not yield sufficient text")
    return {"text": text, "pages": pages, "read_pages": len(lines), "ocr": True}


def _linked_attachment(url, body):
    """An HKEX display index may have several exhibits. Follow at most the first."""
    links = []
    for node in Document(body).root.nodes("font"):
        if node.attrs.get("type") == "uploadFile":
            for a in node.nodes("a"):
                path = a.attrs.get("href") or ""
                if not re.fullmatch(r"[0-9]{5,12}/[0-9]{12,17}\.pdf", path):
                    raise FeedFetchError("Invalid HKEX exhibit link")
                links.append((url.rsplit("/", 1)[0] + "/" + path, a.text()[:180]))
    if not links:
        raise FeedFetchError("No supported HKEX exhibit")
    return *links[0], len(links)


def _hkex_item(row, get):
    url = row["url"]
    if not HKEX_DOC.fullmatch(url):
        raise FeedFetchError("Unsupported HKEX announcement path")
    attachment = url
    heading = ""
    if url.endswith(".htm"):
        attachment, label, count = _linked_attachment(url, get(url, 512 * 1024))
        heading = f"[Exhibit 1 of {count}, {label}]\n"
    raw = get(attachment, MAX_BYTES)
    result = _extract(raw)
    scope = "issuer_ocr_excerpt" if result.get("ocr") else "issuer_pdf_excerpt"
    row.update(content=heading + result["text"], content_scope=scope,
               supporting_url=attachment, supporting_sha256=sha256(raw).hexdigest(),
               extracted_pages=result["read_pages"], document_pages=result["pages"])


def hkex_excerpts(selected, get):
    """Enrich only scheduled rows. A missing file never invalidates other metadata."""
    successes = 0
    deadline = monotonic() + 45
    for row in selected[:MAX_DOCUMENTS]:
        if monotonic() >= deadline:
            break
        try:
            _hkex_item(row, get)
            successes += 1
        except (FeedFetchError, ValueError, KeyError, OSError, subprocess.SubprocessError):
            continue
    return {"pdf_excerpts": successes, "ocr_excerpts": sum(
                row.get("content_scope") == "issuer_ocr_excerpt" for row in selected),
            "metadata_only": len(selected) - successes,
            "coverage": "HKEX recent seven-day search, at most 500 hits. Selected documents only, "
                        "first exhibit per index, machine-extracted excerpts, at most 6 pages per PDF."}
