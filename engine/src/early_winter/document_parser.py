"""Local, page-preserving PDF extraction for Winter's shared document library."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile


ENGINE_DIR = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("document_parser_worker.py")
PARSER_VERSION = "winter-pdf-1"
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 2000
_WORKER_TIMEOUT = 240


def worker_python() -> Path:
    env = ENGINE_DIR / ".venv-documents"
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def parser_revision() -> str:
    ready = ENGINE_DIR / ".venv-documents" / ".winter-ocr-ready"
    state = "ocr" if ready.is_file() and worker_python().is_file() else "basic"
    return f"{PARSER_VERSION}:{state}"


def _fallback_pages(reader, reason, *, existing=()):
    pages = []
    for number, page in enumerate(reader.pages, 1):
        if number in existing:
            continue
        try:
            text = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
        except Exception:
            text = ""
        warnings = [reason]
        if len(text) > 100_000:
            warnings.append("此頁文字超過索引上限；完整內容請查看原頁。")
        pages.append({"page": number, "text": text[:100_000], "kind": "text" if text.strip() else "scan",
                      "parser": "pypdf", "warnings": warnings, "retryable": worker_python().is_file()})
    return pages


def parse_pdf(body: bytes) -> list[dict]:
    from pypdf import PdfReader

    if not isinstance(body, bytes) or not body or len(body) > MAX_BYTES:
        raise ValueError("PDF must contain 1 byte to 20 MiB.")
    reader = PdfReader(io.BytesIO(body))
    if reader.is_encrypted:
        raise ValueError("Encrypted PDF needs an unlocked copy.")
    if not 0 < len(reader.pages) <= MAX_PAGES:
        raise ValueError("PDF must have between 1 and 2000 pages.")
    interpreter = worker_python()
    if not interpreter.is_file():
        return _fallback_pages(reader, "離線圖表解析環境尚未安裝，僅擷取 PDF 文字。")
    # The document worker needs OS and temp directories only. Model providers and
    # proxy settings have no role in the parsing process.
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP", "TMP",
               "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "LANG", "LC_ALL"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false", ANONYMIZED_TELEMETRY="false")
    with tempfile.TemporaryDirectory(prefix="winter-doc-") as directory:
        try:
            run = subprocess.run(
                [str(interpreter), "-I", "-B", str(WORKER)], input=body,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=directory, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=_WORKER_TIMEOUT,
                check=False,
            )
            output = run.stdout
            reason = "圖表解析未完成；已保留此頁原文，可開啟原頁核對。"
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or b""
            reason = "圖表解析逾時；已保留此頁原文，可開啟原頁核對。"
        except OSError:
            output = b""
            reason = "未能啟動本機文件解析器；已保留此頁原文。"
    pages = {}
    for line in output.splitlines():
        try:
            item = json.loads(line)
            if (isinstance(item, dict) and type(item.get("page")) is int
                    and 1 <= item["page"] <= len(reader.pages)
                    and isinstance(item.get("text"), str) and isinstance(item.get("kind"), str)):
                pages[item["page"]] = item
        except (ValueError, UnicodeError):
            continue
    if len(pages) != len(reader.pages):
        fallback = _fallback_pages(reader, reason, existing=pages)
        for page in fallback:
            pages.setdefault(page["page"], page)
    return [pages[n] for n in range(1, len(reader.pages) + 1)]
