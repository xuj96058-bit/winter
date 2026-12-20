"""Read visual evidence locally in one conversation. No tools, credentials or trading paths."""
from __future__ import annotations

from hashlib import sha256
from pathlib import PurePosixPath
import re
import unicodedata

from early_winter import task_documents as docs
from memory_training.knowledge_images import MAX_IMAGES, validate_images

_IMAGE = re.compile(r"[圖图](?:中|片|表|上|裡|里|形)|(?:附|原|看|截|幅|張|张)[圖图]|"
                    r"逐[頁页]|掃描|扫描|箭[頭头]|K\s*[線线]|影像|走勢圖|走势\s*图|"
                    r"\b(?:ocr|images?|charts?|pictures?|graphs?|screenshots?|figures?|scans?)\b", re.I)
_DECK = re.compile(r"投影片|幻[燈灯]片|簡報|简报|pptx?|\bslides?\b|deck\b", re.I)
_PAGE = re.compile(r"第?\s*[\d零一二三四五六七八九十百]+\s*[頁页張张]|(?:pages?|slides?)\s*\d+", re.I)
_HISTORY = re.compile(r"這[張个個份幅]|这[张个份幅]|上[一次][張张份幅]|剛才|刚才|附件|再解[釋释]|中[樞枢]|背[馳驰]|分型|[纏缠][論论]|"
                      r"\b(?:it|that|this|these|attached|attachment)\b", re.I)
_STRATEGY = re.compile(r"回[測测]|自主研究|研究[實实][驗验]室|下[單单]|交易[員员]|backtest|research lab|place.*order", re.I)
_VISUAL = (*docs.VISUAL_TYPES, "pdf")
MAX_DOCUMENT_PAGES = 100
CLOUD_SELECTION = True
CPU_OCR = True
STRATEGY_EDITS = True
_WHOLE = re.compile(r"整[份本套個个]|全[篇文部本冊册頁页]|每一?[頁页張张]|[雲云]端.{0,5}(?:分析|研究)|圖文研究|图文研究|"
                    r"\b(?:whole|entire|all pages|all slides)\b", re.I)


def _kind(name):
    return PurePosixPath(name).suffix.lower().lstrip(".")


def choose_files(question, uploads, files, jobs, selected=()):
    """New uploads win. Avoid routing unrelated follow-ups through an old document."""
    prompt = question or ""
    if uploads:
        names = [x.name for x in uploads]
        kinds = {_kind(n) for n in names}
        if kinds.intersection(docs.VISUAL_TYPES) or (
                "pdf" in kinds and (_IMAGE.search(prompt) or _WHOLE.search(prompt))
                and not _STRATEGY.search(prompt)):
            if kinds - set(_VISUAL):
                raise ValueError("圖片、簡報可與 PDF 一起閱讀，其他文件請分開送出。")
            return True
        return False
    owned = {d: n for d, n in files if _kind(n) in _VISUAL}
    if selected:
        return list(selected)
    if not owned or not prompt:
        return []
    named = [d for d, name in owned.items() if name.casefold() in prompt.casefold()]
    if _STRATEGY.search(prompt) and not (_DECK.search(prompt) or _IMAGE.search(prompt)):
        return []
    if named and (any(_kind(owned[d]) != "pdf" for d in named) or _IMAGE.search(prompt)):
        return named
    from .visual_strategy import selection
    if selection(jobs, prompt):
        return []
    latest = next(iter(jobs.values()), {})
    last = [d for d in (latest.get("options") or {}).get("visual_files", []) if d in owned]
    if last and (_PAGE.search(prompt) or _DECK.search(prompt) or _IMAGE.search(prompt)
                 or _HISTORY.search(prompt) or _WHOLE.search(prompt)):
        return last
    if _IMAGE.search(prompt) or _DECK.search(prompt) or _PAGE.search(prompt):
        for d, name in owned.items():
            kind = _kind(name)
            if (_DECK.search(prompt) and kind != "pptx") or (kind == "pdf" and not _IMAGE.search(prompt)):
                continue
            if _PAGE.search(prompt) and kind in docs.IMAGE_TYPES and not _IMAGE.search(prompt):
                continue
            return [d]
    return []


def validate(options, route, store, cid):
    ids = options.get("visual_files")
    allowed = {"output_language", "visual_files", "allow_paid"}
    cloud = options.get("visual_cloud") is True
    if cloud:
        from early_winter.workbench.research_api import RATES
        from .research_budget import checked
        allowed.update(("visual_cloud", "max_usd", "research_provider", "research_model"))
        if (options.get("research_provider") != "openai" or not isinstance(options.get("research_model"), str)
                or options["research_model"] not in RATES or checked(options.get("max_usd")) <= 0):
            raise ValueError("請選擇支援圖文研究的 OpenAI 模型和本題費用上限。")
    if (route != "chat" or not isinstance(ids, list) or not 1 <= len(ids) <= docs.MAX_FILES
            or any(not isinstance(i, str) or not re.fullmatch("[a-f0-9]{64}", i) for i in ids)
            or len(set(ids)) != len(ids) or options.get("allow_paid") is not cloud
            or options.get("output_language", "zh-Hant") not in ("zh-Hant", "en")
            or set(options) - allowed):
        raise ValueError("請在助手對話單獨送出圖文研究，確認文件及本題模型設定。")
    owned = dict(docs.list_files(store, cid))
    if any(_kind(owned.get(i, "")) not in _VISUAL for i in ids):
        raise ValueError("請重新選擇這段對話的圖片、簡報或 PDF。")


def _requested(question, limit=MAX_DOCUMENT_PAGES):
    from .strategy_document import _pages
    s = unicodedata.normalize("NFKC", question)
    s = re.sub(r"(?:每|逐)\s*[一1]\s*[頁页張张]|[一1]\s*[頁页張张]\s*[一1]\s*[頁页張张]", "逐頁", s)
    def chinese(match):
        number = match[0].translate(str.maketrans("零一二三四五六七八九", "0123456789"))
        if number.isdigit():
            return number
        value = 0
        for word, scale in (("百",100), ("十",10)):
            if word in number:
                head, _, number = number.partition(word)
                if head and not head.isdigit():
                    raise ValueError("請用數字指定頁碼。")
                value += int(head or "1") * scale
        if number and not number.isdigit():
            raise ValueError("請用數字指定頁碼。")
        return str(value + int(number or "0"))
    s = re.sub(r"[零一二三四五六七八九十百]{1,7}(?=\s*(?:[頁页張张]|(?:至|到|、|和)\s*第?\s*[零一二三四五六七八九十百\d]+\s*[頁页張张]))", chinese, s)
    s = re.sub(r"(?<=\d)\s*[張张](?:投影片|幻[燈灯]片)?", "頁", s)
    # A page count such as "整份 35 頁" describes scope, not the last page number.
    s = re.sub(r"(?:[總总]?共[有計计]?|整[本份套]|全[部書书]?|這份|这份|這|这|所有)\s*\d+\s*[頁页]", "整份", s)
    s = re.sub(r"(?:首|前)\s*(\d+)\s*[頁页]", r"第1至\1頁", s)
    s = re.sub(r"(?:\bslides?|投影片|幻[燈灯]片)\s*(?=\d)", "page ", s, flags=re.I)
    try:
        pages = sorted(_pages(s))
    except ValueError:
        raise ValueError("頁碼須由 1 開始，請核對範圍。") from None
    if len(pages) > limit:
        raise ValueError(f"一次最多指定 {limit} 頁，請分段提問，例如「解讀第 2 至 5 頁的圖表」。")
    return pages


def original_images(store, cid, links):
    """Recreate only the selected evidence on demand, verifying file and image digests."""
    if not links or len(links) > MAX_IMAGES:
        return
    owned = dict(docs.list_files(store, cid))
    current, rows = None, {}
    for item in links:
        digest, page, index = item["digest"], item["page"], item["ordinal"]
        if digest not in owned:
            raise ValueError("原圖已不在此對話中。")
        if digest != current:
            body = docs.read_original(store, cid, digest)
            numbers = sorted({r["page"] for r in links if r["digest"] == digest and r["page"]})
            kind = _kind(owned[digest])
            if kind == "pptx" and numbers:
                from early_winter.slide_reader import read_slides
                rows = {r["page"]: r for r in read_slides(body, pages=numbers)}
            elif kind == "pdf" and numbers:
                from early_winter.visual_ocr import render_pdf
                rows = {n: dict(images=[image]) for n, image in zip(numbers, render_pdf(body, numbers), strict=True)}
            elif kind in docs.IMAGE_TYPES and not numbers:
                rows = {0: dict(images=validate_images([dict(filename=owned[digest], data=body)]))}
            else:
                raise ValueError("無法核對原圖及頁碼。")
            current = digest
        row = rows.get(page, {})
        image = row.get("preview") if index == 0 else (
            row["images"][index-1] if 1 <= index <= len(row.get("images", [])) else None)
        if not image or sha256(image["data"]).hexdigest() != item["sha256"]:
            raise ValueError("未能核對原圖，請改用附件原文。")
        yield image["data"]


def read(job, store, progress):
    """Read every selected page with the same CPU-only path, including single images."""
    from . import visual_local_batches
    return visual_local_batches.read(job, store, progress)
