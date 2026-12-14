"""Parse one size-bounded PDF from stdin without touching the workbench or model clients."""
from io import BytesIO
import json
import sys


def extract(raw):
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(raw))
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 500:
        raise ValueError("Unsupported PDF")
    parts = []
    left = 12_000
    for page_no in range(1, min(6, len(reader.pages)) + 1):
        page = reader.pages[page_no - 1].extract_text() or ""
        text = " ".join(page.replace("\x00", " ").split())
        if text:
            parts.append(f"[p.{page_no}] {text[:left]}")
            left -= len(text)
        if left <= 0:
            break
    text = "\n".join(parts)
    if sum(c.isalpha() for c in text) < 100 or text.count("\ufffd") > len(text) * .02:
        return {"needs_ocr": True, "pages": len(reader.pages)}
    return {"text": text, "pages": len(reader.pages), "read_pages": page_no}


if __name__ == "__main__":
    def offline(event, _args):
        if event in {"socket.getaddrinfo", "socket.connect", "subprocess.Popen"}:
            raise PermissionError("The PDF parser runs offline")

    sys.addaudithook(offline)
    data = sys.stdin.buffer.read(6 * 1024 * 1024 + 1)
    if not data.startswith(b"%PDF-") or len(data) > 6 * 1024 * 1024:
        raise SystemExit(2)
    sys.stdout.buffer.write(json.dumps(extract(data), ensure_ascii=False).encode())
