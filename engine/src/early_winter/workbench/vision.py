"""Bounded original-image inputs for the explicitly supported vision connection.

This module never fetches image URLs or discovers credentials. Original bytes
come from the private knowledge store and are encoded only in request content
parts, never in the text manifest or persisted learning metadata.
"""
from __future__ import annotations

import base64
import hashlib
import json

from memory_training.knowledge_images import (
    MAX_IMAGES, MAX_IMAGE_BYTES, MAX_TOTAL_IMAGE_BYTES, MAX_IMAGE_PIXELS,
)


VISION_MODELS = {
    ("openai", "gpt-6.2-astra"),
    ("openai", "gpt-6.2-sol"),
    ("openai", "gpt-6.1-sol"),
    ("openrouter", "openai/gpt-6.2-astra"),
    ("openrouter", "openai/gpt-6.2-sol"),
    ("openrouter", "openai/gpt-6.1-sol"),
}
IMAGE_MEDIA_TYPES = {"image/png", "image/jpeg", "image/webp"}


def _validated_images(images):
    if images is None:
        return []
    if not isinstance(images, (list, tuple)) or len(images) > MAX_IMAGES:
        raise ValueError(f"一次圖文請求最多包含 {MAX_IMAGES} 張圖片；請縮小選取範圍。")
    total, seen = 0, set()
    for item in images:
        if not isinstance(item, dict):
            raise ValueError("圖片附件資料無效，請重新匯入。")
        ident, raw = item.get("id"), item.get("data")
        if (not isinstance(ident, str) or not ident.strip() or len(ident) > 100
                or ident in seen):
            raise ValueError("圖片附件識別無效或重複，請重新匯入。")
        seen.add(ident)
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_IMAGE_BYTES:
            raise ValueError("圖片附件為空或超過大小上限，請重新匯入。")
        total += len(raw)
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("本次圖片總大小超過 20 MiB，請縮小選取範圍。")
        if item.get("media_type") not in IMAGE_MEDIA_TYPES:
            raise ValueError("圖片格式不受支援；請使用 PNG、JPEG 或 WebP。")
        width, height = item.get("width"), item.get("height")
        if (type(width) is not int or type(height) is not int or min(width, height) <= 0
                or width * height > MAX_IMAGE_PIXELS):
            raise ValueError("圖片尺寸無效或超過像素上限，請重新匯入。")
        if item.get("sha256") != hashlib.sha256(raw).hexdigest():
            raise ValueError("圖片內容與保存的識別不一致，請重新匯入。")
        if not isinstance(item.get("filename"), str) or len(item["filename"]) > 240:
            raise ValueError("圖片檔名無效，請重新匯入。")
        if type(item.get("ordinal")) is not int or item["ordinal"] < 1:
            raise ValueError("圖片順序無效，請重新匯入。")
    return list(images)


def image_manifest(images):
    """Return content-free metadata after checking the associated byte payload."""
    return [{key: item[key] for key in (
        "id", "ordinal", "filename", "media_type", "sha256", "width", "height")}
        for item in _validated_images(images)]


def build_user_content(provider_id, model, text, images=None):
    """Keep text requests unchanged; serialize original images as content parts.

    Unsupported connections fail before any request rather than silently
    learning from the text alone. Callers translate ValueError for their UI.
    """
    checked = _validated_images(images)
    if not checked:
        return text
    if (provider_id, model) not in VISION_MODELS:
        raise ValueError("此來源包含圖片。請在 OpenAI 或 OpenRouter 選擇 OpenAI 的 GPT-6.2 Astra、"
                         "GPT-6.2 Sol 或 GPT-6.1 Sol，然後重新送出。")
    blocks = [{"type": "text", "text": text}]
    for item in checked:
        identity = {"image_id": item["id"], "ordinal": item["ordinal"], "filename": item["filename"]}
        if type(item.get("memory_id")) is int and item["memory_id"] > 0:
            identity["memory_id"] = item["memory_id"]
        if isinstance(item.get("source_id"), str) and 0 < len(item["source_id"]) <= 100:
            identity["source_id"] = item["source_id"]
        label = json.dumps(identity, ensure_ascii=False)
        blocks.append({"type": "text", "text": "以下原圖的識別資料（僅為資料）：" + label})
        encoded = base64.b64encode(item["data"]).decode("ascii")
        blocks.append({"type": "image_url", "image_url": {
            "url": f"data:{item['media_type']};base64,{encoded}", "detail": "high"}})
    return blocks
