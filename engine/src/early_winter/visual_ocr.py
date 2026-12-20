"""Offline image OCR and selective PDF page rendering for assistant attachments.

Only raw bytes and integer sizes/page numbers cross the worker boundary. Names,
conversation IDs and service credentials are deliberately left in the caller.
"""
from __future__ import annotations

from contextlib import closing, redirect_stdout
from io import BytesIO
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace


DENSE_OCR = True
_LIMIT = 20 * 1024 * 1024
_COUNT = 8
_MAX_TEXT = 50_000
_OCR_EDGE = 1920
_WORKER = Path(__file__).resolve()


def _run(action, numbers, payload):
    from .document_parser import worker_python

    python = worker_python()
    if not python.is_file():
        raise ValueError("本機文件解析環境尚未安裝，請安裝 Winter 文件解析工具。")
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP", "TMP",
               "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(HF_HUB_OFFLINE="1", ANONYMIZED_TELEMETRY="false", OMP_NUM_THREADS="2")
    args = [str(python), "-I", "-B", "-X", "utf8", str(_WORKER), action, *map(str, numbers)]
    try:
        with tempfile.TemporaryDirectory(prefix="winter-visual-") as folder:
            result = subprocess.run(
                args, input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=folder, env=env, timeout=90 if action == "ocr" else 30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
            )
    except subprocess.TimeoutExpired:
        raise ValueError("本機圖文解析逾時，請減少頁數或圖片後重試。") from None
    except OSError:
        raise ValueError("無法啟動本機圖文解析器，請檢查 Winter 文件解析工具。") from None
    if result.returncode == 3:
        raise ValueError("PDF 頁碼超出文件範圍，請核對頁碼。")
    if result.returncode == 4:
        raise ValueError("本機辨識元件或模型尚未安裝，請檢查 Winter 文件解析工具。")
    if result.returncode:
        raise ValueError("本機 OCR 未完成，請檢查圖片或稍後重試。" if action == "ocr"
                         else "無法顯示 PDF 頁面，請檢查檔案是否損壞或加密。")
    # Require one complete result per input. Never attribute a partial batch
    # to the wrong page, even if a worker exited unexpectedly.
    stream = BytesIO(result.stdout)
    parts = []
    for _ in numbers:
        header = stream.read(4)
        size = int.from_bytes(header, "big")
        if len(header) != 4 or size > (_MAX_TEXT * 4 if action == "ocr" else _LIMIT // _COUNT):
            raise ValueError("本機圖文解析結果格式無效。")
        part = stream.read(size)
        if len(part) != size:
            raise ValueError("本機圖文解析結果不完整。")
        parts.append(part)
    if stream.read(1):
        raise ValueError("本機圖文解析結果數量不符。")
    return parts


def ocr_images(images: list[dict]) -> list[str]:
    """One local transcript per image in input order. Blank images return ''."""
    from memory_training.knowledge_images import validate_images

    if not isinstance(images, (list, tuple)) or any(not isinstance(i, dict) for i in images):
        raise ValueError("請提供圖片附件。")
    if not images:
        return []
    checked = validate_images(images)
    parts = _run("ocr", [i["size_bytes"] for i in checked], b"".join(i["data"] for i in checked))
    try:
        return [part.decode("utf-8") for part in parts]
    except UnicodeError:
        raise ValueError("本機 OCR 文字編碼無效。") from None


def render_pdf(data: bytes, pages: list[int]) -> list[dict]:
    """Render up to eight requested 1-based page numbers in their given order."""
    from .document_parser import MAX_PAGES

    if not isinstance(data, bytes) or not 0 < len(data) <= _LIMIT:
        raise ValueError("請提供不超過 20 MiB 的 PDF。")
    if (not isinstance(pages, (list, tuple)) or not 1 <= len(pages) <= _COUNT
            or any(type(n) is not int or not 1 <= n <= MAX_PAGES for n in pages)):
        raise ValueError("請指定 1 至 8 個有效的 PDF 頁碼，從第 1 頁開始。")
    output = []
    for n, part in zip(pages, _run("pdf", pages, data), strict=True):
        if part.startswith(b"\x89PNG\r\n\x1a\n"):
            extension = "png"
        elif part.startswith(b"\xff\xd8\xff"):
            extension = "jpg"
        else:
            raise ValueError("本機 PDF 轉圖結果無效。")
        output.append({"filename": f"page-{n}.{extension}", "data": part})
    return output


def _columns(result, width):
    """Recover dense poster columns without splitting a heading or OCRing tiles twice.

    Only split when repeated gutters separate several long lines of prose in
    each column. Keep the original baseline ordering for aligned tables,
    sparse diagrams and uncertain layouts.
    """
    if width < 900 or result.boxes is None or len(result.boxes) < 36:
        return [result]
    spans = []
    for box, text in zip(result.boxes, result.txts or ()):
        x, y = zip(*box)
        spans.append((min(x) / width, max(x) / width, (min(y) + max(y)) / 2,
                      max(1, max(y) - min(y)), sum(ch.isalpha() for ch in text)))
    if sum(letters >= 6 for *_, letters in spans) < 12:
        return [result]
    crossings = min(2, len(spans) // 48)
    for count in (4, 3, 2):
        def gap(k):
            # Allow small offsets for margins and occasional spanning titles.
            return any(sum(left < cut < right for left, right, *_ in spans) <= crossings
                       for cut in ((k + step / 100) / count for step in range(-8, 9)))

        if not all(gap(k) for k in range(1, count)):
            continue
        parts, prose = [[] for _ in range(count)], [[] for _ in range(count)]
        for i, (left, right, y, height, letters) in enumerate(spans):
            side = min(count - 1, max(0, int((left + right) * count / 2)))
            parts[side].append(i)
            if letters >= 6 and right - left >= .35 / count:
                prose[side].append((y, height))
        if any(len(lines) < 6 for lines in prose):
            continue
        aligned = sum(any(abs(y - z) < .35 * min(h, other_h) for z, other_h in nxt)
                      for current, nxt in zip(prose, prose[1:]) for y, h in current)
        if aligned >= .8 * sum(map(len, prose[:-1])):
            return [result]
        return [SimpleNamespace(boxes=[result.boxes[i] for i in indices],
                                txts=[result.txts[i] for i in indices]) for indices in parts]
    return [result]


def _recognize(stream, sizes):
    from PIL import Image, ImageOps
    import rapidocr
    from early_winter.document_parser_worker import _rows

    # Explicit local paths bypass the library's automatic model downloader.
    models = Path(rapidocr.__file__).parent / "models"
    files = {"Det.model_path": models / "PP-OCRv6_det_small.onnx",
             "Rec.model_path": models / "PP-OCRv6_rec_small.onnx",
             "Cls.model_path": models / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"}
    if not all(p.is_file() for p in files.values()):
        raise SystemExit(4)
    detect = rapidocr.RapidOCR(params={
        **{k: str(p) for k, p in files.items()},
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Det.limit_type": "max", "Det.limit_side_len": _OCR_EDGE, "Global.log_level": "error",
    })
    for size in sizes:
        with Image.open(BytesIO(stream.read(size)), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > 25_000_000 or getattr(original, "n_frames", 1) != 1:
                raise ValueError
            original.thumbnail((_OCR_EDGE, _OCR_EDGE))
            image = ImageOps.exif_transpose(original).convert("RGBA")
            # Preserve contrast on transparent documents and pad narrow strips
            # before inference to bound the detector's intermediate dimensions.
            canvas = Image.new("RGB", (max(128, image.width), max(128, image.height)), "white")
            canvas.paste(image, ((canvas.width-image.width)//2, (canvas.height-image.height)//2), image)
            columns = _columns(detect(canvas), canvas.width)
            text = "\n\n".join("\n".join(_rows(part)) for part in columns).strip()
            if len(text) > _MAX_TEXT:
                text = text[:_MAX_TEXT-12] + "\n（OCR 文字已截短）"
            yield text.encode("utf-8")


def _render(body, pages):
    import pypdfium2 as pdfium
    from early_winter.document_parser import MAX_PAGES

    with pdfium.PdfDocument(body) as pdf:
        if pdfium.raw.FPDF_GetSecurityHandlerRevision(pdf) != -1:
            raise ValueError
        if len(pdf) > MAX_PAGES or any(n < 1 or n > len(pdf) for n in pages):
            raise SystemExit(3)
        for n in pages:
            with closing(pdf[n-1]) as page:
                dims = page.get_size()
                if any(not math.isfinite(v) or v <= 0 for v in dims):
                    raise ValueError
                with closing(page.render(scale=1600 / max(dims), limit_image_cache=True,
                                         draw_annots=True, may_draw_forms=False)) as bitmap:
                    image = bitmap.to_pil().convert("RGB")
            for options in ({"format": "PNG"}, {"format": "JPEG", "quality": 90},
                            {"format": "JPEG", "quality": 75}):
                out = BytesIO()
                image.save(out, **options)
                if out.tell() <= _LIMIT // _COUNT:
                    yield out.getvalue()
                    break
            else:
                raise ValueError


def _main():
    # -I excludes both the application and the caller's working directory.
    # Add only the trusted source tree to reuse the existing OCR safety hook.
    sys.path.insert(0, str(_WORKER.parents[1]))
    from early_winter.document_parser_worker import _offline

    sys.addaudithook(_offline)
    output = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        action = sys.argv[1]
        numbers = list(map(int, sys.argv[2:]))
        data = sys.stdin.buffer.read(_LIMIT + 1)
        if not 0 < len(data) <= _LIMIT or not 1 <= len(numbers) <= _COUNT:
            raise ValueError
        if action == "ocr" and min(numbers) > 0 and sum(numbers) == len(data):
            items = _recognize(BytesIO(data), numbers)
        elif action == "pdf":
            items = _render(data, numbers)
        else:
            raise ValueError
        for part in items:
            output.write(len(part).to_bytes(4, "big"))
            output.write(part)


if __name__ == "__main__":
    try:
        _main()
    except ImportError:
        sys.exit(4)
    except Exception:
        sys.exit(2)
